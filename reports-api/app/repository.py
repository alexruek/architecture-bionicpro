"""Чтение готовой витрины отчетов из ClickHouse.

Сервис не агрегирует сырые события: витрину user_report_daily заполняет MaterializedView
ClickHouse из суточных агрегатов телеметрии (DAG reports_mart) и реплики CRM (CDC),
запрос отчета читает строки одного пользователя по префиксу первичного ключа.
"""

import hashlib
import threading
import time
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

import clickhouse_connect

# Состояние витрины по маленькой таблице отметок суток: обработанный период и время последней сборки.
# Повторная сборка любых суток меняет max(loaded_at), загрузка новых суток - еще и последний день.
MART_STATE = """
SELECT minOrNull(report_date), maxOrNull(report_date), max(loaded_at), count()
FROM mart_loaded_days FINAL
"""

USER_DAILY_ROWS = """
SELECT
    prosthesis_serial, prosthesis_model, customer_name, report_date,
    events_count, movement_counts, avg_response_ms, p95_response_ms, max_response_ms,
    slow_events_count, errors_count, avg_myo_amplitude_uv, min_battery_level, avg_battery_level
FROM user_report_daily FINAL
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


@dataclass(frozen=True)
class MartState:
    """Обработанный период и версия данных витрины.

    Версия меняется при каждой сборке или пересборке суток DAG. Она входит
    в ключ отчета в S3, поэтому после обновления витрины отчеты строятся заново.
    """

    processed: ProcessedPeriod
    version: str


def mart_version(first_day, last_day, last_loaded_at, days_count) -> str:
    raw = f"{first_day}|{last_day}|{last_loaded_at}|{days_count}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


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

    def mart_state(self) -> MartState:
        first_day, last_day, last_loaded_at, days_count = self._query(MART_STATE)[0]
        return MartState(ProcessedPeriod(first_day, last_day),
                         mart_version(first_day, last_day, last_loaded_at, days_count))

    def daily_rows(self, username: str, date_from: date, date_to: date) -> list[dict]:
        rows = self._query(USER_DAILY_ROWS, {"username": username, "date_from": date_from, "date_to": date_to})
        return [dict(zip(DAILY_COLUMNS, row)) for row in rows]


class CachedMartState:
    """Хранит состояние витрины в памяти процесса не дольше ttl секунд.

    Витрина меняется раз в сутки, поэтому повторные запросы отчетов
    в пределах ttl не обращаются к ClickHouse совсем.
    """

    def __init__(self, repository, ttl_seconds: int, clock=time.monotonic):
        self._repository = repository
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._state: MartState | None = None
        self._loaded_at = 0.0

    def get(self) -> MartState:
        with self._lock:
            now = self._clock()
            if self._state is None or now - self._loaded_at >= self._ttl:
                self._state = self._repository.mart_state()
                self._loaded_at = now
            return self._state
