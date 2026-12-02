"""Шаги ETL витрины отчетов.

Функции не зависят от Airflow: соединение с PostgreSQL (DB-API) и клиент
ClickHouse (clickhouse-connect) передаются параметрами. Каждый шаг идемпотентен:
повторный запуск за те же сутки дает тот же результат.
"""

import logging
from datetime import date, datetime, timedelta, timezone

from . import sql

log = logging.getLogger(__name__)


class DataCheckError(RuntimeError):
    """Загруженные данные не совпадают с источником."""


def check_crm_replica(ch) -> dict:
    """Проверяет, что реплика CRM в ClickHouse заполнена через CDC.

    Пока начальный снимок CRM не дошел до ClickHouse (стенд только запущен, коннектор
    Debezium еще не зарегистрирован), задача падает и повторяется, а не собирает пустую витрину.
    """
    customers, prostheses, last_change = ch.query(sql.CRM_REPLICA_STATE).result_rows[0]
    if not customers or not prostheses:
        raise DataCheckError(f"CRM replica is empty: {customers} customers, {prostheses} prostheses")
    return {"customers": customers, "prostheses": prostheses, "last_change": str(last_change)}


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def load_telemetry_day(telemetry_conn, ch, day: date, batch_size: int) -> int:
    """Перезагружает события телеметрии за сутки (UTC) в партицию stage-таблицы."""
    start, end = day_bounds(day)
    ch.command(sql.DROP_STAGE_DAY, parameters={"day": day})
    total = 0
    # Именованный курсор psycopg2 читает данные порциями на стороне сервера,
    # сутки телеметрии не загружаются в память целиком.
    with telemetry_conn.cursor(name=f"telemetry_{day.isoformat()}") as cur:
        cur.itersize = batch_size
        cur.execute(sql.TELEMETRY_EVENTS, {"start": start, "end": end})
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            ch.insert(
                f"{sql.DATABASE}.telemetry_events_stage",
                [list(row) + [day] for row in rows],
                column_names=sql.EVENT_COLUMNS,
            )
            total += len(rows)
    loaded = ch.query(sql.COUNT_STAGE_DAY, parameters={"day": day}).result_rows[0][0]
    if loaded != total:
        raise DataCheckError(f"stage has {loaded} events for {day}, source returned {total}")
    return total


def build_mart_day(ch, day: date, slow_ms: int, built_at: datetime) -> dict:
    """Собирает витрину за сутки и отмечает сутки как обработанные.

    Вставка суточных агрегатов телеметрии запускает MaterializedView, который присоединяет
    данные CRM и пишет строки витрины в той же операции INSERT.
    """
    ch.command(sql.BUILD_TELEMETRY_DAILY, parameters={"day": day, "slow_ms": slow_ms, "built_at": built_at})
    rows = ch.query(sql.COUNT_MART_DAY, parameters={"day": day}).result_rows[0][0]
    unmatched = list(ch.query(sql.UNMATCHED_SERIALS, parameters={"day": day}).result_rows[0][0])
    if unmatched:
        log.warning("telemetry of prostheses missing in CRM replica for %s: %s", day, ", ".join(unmatched))
    # Отметка ставится последней: reports-api отдает отчет только за отмеченные сутки.
    ch.insert(
        f"{sql.DATABASE}.mart_loaded_days",
        [[day, rows, built_at]],
        column_names=sql.LOADED_DAY_COLUMNS,
    )
    return {"rows": rows, "unmatched_serials": unmatched}
