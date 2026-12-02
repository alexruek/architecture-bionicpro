"""SQL-запросы ETL витрины отчетов.

Данные CRM DAG не выгружает: они приходят в ClickHouse через CDC, витрину заполняет
MaterializedView при вставке суточных агрегатов телеметрии.

Запросы к PostgreSQL используют параметры psycopg2, запросы к ClickHouse -
серверную подстановку параметров {name:Type}.
"""

DATABASE = "reports"

TELEMETRY_EVENTS = """
SELECT id, prosthesis_serial, event_time, movement_type, response_ms,
       myo_amplitude_uv, battery_level, coalesce(error_code, '')
FROM prosthesis_events
WHERE event_time >= %(start)s AND event_time < %(end)s
"""

EVENT_COLUMNS = [
    "event_id", "prosthesis_serial", "event_time", "movement_type", "response_ms",
    "myo_amplitude_uv", "battery_level", "error_code", "event_date",
]

DROP_STAGE_DAY = f"ALTER TABLE {DATABASE}.telemetry_events_stage DROP PARTITION {{day:Date}}"

COUNT_STAGE_DAY = f"SELECT count() FROM {DATABASE}.telemetry_events_stage WHERE event_date = {{day:Date}}"

# Реплика CRM, которую наполняет CDC (Debezium, Kafka, KafkaEngine). Пустая реплика означает,
# что начальный снимок CRM еще не дошел до ClickHouse: витрина без нее получилась бы пустой.
CRM_REPLICA_STATE = f"""
SELECT
    (SELECT count() FROM {DATABASE}.crm_customers FINAL WHERE is_deleted = 0),
    (SELECT count() FROM {DATABASE}.crm_prostheses FINAL WHERE is_deleted = 0),
    (SELECT max(changed_at) FROM {DATABASE}.crm_prostheses)
"""

# Агрегация телеметрии по протезу за сутки одним INSERT ... SELECT. Вставка в telemetry_daily
# запускает MaterializedView user_report_daily_mv, который присоединяет данные CRM и пишет витрину.
BUILD_TELEMETRY_DAILY = f"""
INSERT INTO {DATABASE}.telemetry_daily
SELECT
    prosthesis_serial,
    event_date,
    toUInt32(count()),
    sumMap(map(toString(movement_type), toUInt32(1))),
    avg(response_ms),
    quantile(0.95)(response_ms),
    max(response_ms),
    toUInt32(countIf(response_ms > {{slow_ms:UInt16}})),
    toUInt32(countIf(error_code != '')),
    avg(myo_amplitude_uv),
    min(battery_level),
    avg(battery_level),
    {{built_at:DateTime}}
FROM {DATABASE}.telemetry_events_stage
WHERE event_date = {{day:Date}}
GROUP BY prosthesis_serial, event_date
"""

COUNT_MART_DAY = (
    f"SELECT count() FROM {DATABASE}.user_report_daily FINAL WHERE report_date = {{day:Date}}"
)

# Протезы с телеметрией за сутки, которых нет в реплике CRM: в витрину они не попали.
UNMATCHED_SERIALS = f"""
SELECT groupArray(prosthesis_serial)
FROM {DATABASE}.telemetry_daily FINAL
WHERE report_date = {{day:Date}}
  AND prosthesis_serial NOT IN (
      SELECT serial_number FROM {DATABASE}.crm_prostheses FINAL WHERE is_deleted = 0
  )
"""

LOADED_DAY_COLUMNS = ["report_date", "rows_count", "loaded_at"]
