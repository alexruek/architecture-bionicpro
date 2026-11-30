"""Шаги ETL витрины отчетов.

Функции не зависят от Airflow: соединение с PostgreSQL (DB-API) и клиент
ClickHouse (clickhouse-connect) передаются параметрами. Каждый шаг идемпотентен:
повторный запуск за те же сутки дает тот же результат.
"""

from datetime import date, datetime, timedelta, timezone

from . import sql


class DataCheckError(RuntimeError):
    """Загруженные данные не совпадают с источником."""


def load_crm_snapshot(crm_conn, ch, loaded_at: datetime) -> dict:
    """Полностью перезаписывает срез клиентов и протезов из CRM."""
    with crm_conn.cursor() as cur:
        cur.execute(sql.CRM_CUSTOMERS)
        customers = [list(row) + [loaded_at] for row in cur.fetchall()]
        cur.execute(sql.CRM_PROSTHESES)
        prostheses = [list(row) + [loaded_at] for row in cur.fetchall()]
    # Витрину читает только reports-api, а сборка витрины идет после этого шага,
    # поэтому короткий промежуток между TRUNCATE и INSERT ни на кого не влияет.
    ch.command(f"TRUNCATE TABLE {sql.DATABASE}.crm_customers")
    ch.command(f"TRUNCATE TABLE {sql.DATABASE}.crm_prostheses")
    if customers:
        ch.insert(f"{sql.DATABASE}.crm_customers", customers, column_names=sql.CUSTOMER_COLUMNS)
    if prostheses:
        ch.insert(f"{sql.DATABASE}.crm_prostheses", prostheses, column_names=sql.PROSTHESIS_COLUMNS)
    return {"customers": len(customers), "prostheses": len(prostheses)}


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


def build_mart_day(ch, day: date, slow_ms: int, built_at: datetime) -> int:
    """Собирает витрину за сутки и отмечает сутки как обработанные."""
    ch.command(sql.BUILD_MART, parameters={"day": day, "slow_ms": slow_ms, "built_at": built_at})
    rows = ch.query(sql.COUNT_MART_DAY, parameters={"day": day}).result_rows[0][0]
    # Отметка ставится последней: reports-api отдает отчет только за отмеченные сутки.
    ch.insert(
        f"{sql.DATABASE}.mart_loaded_days",
        [[day, rows, built_at]],
        column_names=sql.LOADED_DAY_COLUMNS,
    )
    return rows
