"""Чтение готовой витрины отчетов из ClickHouse.

Сервис не агрегирует сырые события: витрину заранее собирает DAG reports_mart,
запрос отчета читает строки одного пользователя по префиксу первичного ключа.
"""

import threading
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

import clickhouse_connect

PROCESSED_PERIOD = "SELECT minOrNull(report_date), maxOrNull(report_date) FROM mart_loaded_days FINAL"

USER_DAILY_ROWS = """
SELECT
    prosthesis_serial, prosthesis_model, customer_name, report_date,
    events_count, movement_counts, avg_response_ms, p95_response_ms, max_response_ms,
    slow_events_count, errors_count, avg_myo_amplitude_uv, min_battery_level, avg_battery_level
FROM user_prosthesis_daily FINAL
WHERE username = {username:String}
  AND report_date BETWEEN {date_from:Date} AND {date_to:Date}
ORDER BY prosthesis_serial, report_date
"""

DAILY_COLUMNS = (
    "prosthesis_serial", "prosthesis_model", "customer_name", "report_date",
    "events_count", "movement_counts", "avg_response_ms", "p95_response_ms", "max_response_ms",
    "slow_events_count", "errors_count", "avg_myo_amplitude_uv", "min_battery_level", "avg_battery_level",
)


class StorageUnavailable(Exception):
    """ClickHouse недоступен: ответ 503."""


@dataclass(frozen=True)
class ProcessedPeriod:
    first_day: date | None
    last_day: date | None


class ClickHouseReports:
    def __init__(self, url: str, user: str, password: str, database: str):
        parsed = urlparse(url)
        self._params = {
            "host": parsed.hostname,
            "port": parsed.port or 8123,
            "secure": parsed.scheme == "https",
            "username": user,
            "password": password,
            "database": database,
            # Без сессии один клиент безопасно обслуживает параллельные запросы.
            "autogenerate_session_id": False,
        }
        self._client = None
        self._lock = threading.Lock()

    def _get(self):
        # Клиент создается при первом запросе: сервис стартует, даже если ClickHouse еще не готов.
        with self._lock:
            if self._client is None:
                try:
                    self._client = clickhouse_connect.get_client(**self._params)
                except Exception as exc:
                    raise StorageUnavailable(str(exc)) from exc
            return self._client

    def _query(self, query: str, parameters: dict | None = None):
        try:
            return self._get().query(query, parameters=parameters).result_rows
        except StorageUnavailable:
            raise
        except Exception as exc:
            raise StorageUnavailable(str(exc)) from exc

    def processed_period(self) -> ProcessedPeriod:
        first_day, last_day = self._query(PROCESSED_PERIOD)[0]
        return ProcessedPeriod(first_day, last_day)

    def daily_rows(self, username: str, date_from: date, date_to: date) -> list[dict]:
        rows = self._query(USER_DAILY_ROWS, {"username": username, "date_from": date_from, "date_to": date_to})
        return [dict(zip(DAILY_COLUMNS, row)) for row in rows]
