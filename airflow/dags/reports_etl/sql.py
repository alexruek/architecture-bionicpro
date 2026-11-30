"""SQL-запросы ETL витрины отчетов.

Запросы к PostgreSQL используют параметры psycopg2, запросы к ClickHouse -
серверную подстановку параметров {name:Type}.
"""

DATABASE = "reports"

CRM_CUSTOMERS = """
SELECT id, username, full_name, country
FROM customers
ORDER BY id
"""

CRM_PROSTHESES = """
SELECT serial_number, customer_id, model, limb_side, installed_at
FROM prostheses
ORDER BY serial_number
"""

TELEMETRY_EVENTS = """
SELECT id, prosthesis_serial, event_time, movement_type, response_ms,
       myo_amplitude_uv, battery_level, coalesce(error_code, '')
FROM prosthesis_events
WHERE event_time >= %(start)s AND event_time < %(end)s
"""

CUSTOMER_COLUMNS = ["customer_id", "username", "full_name", "country", "loaded_at"]
PROSTHESIS_COLUMNS = ["serial_number", "customer_id", "model", "limb_side", "installed_at", "loaded_at"]
EVENT_COLUMNS = [
    "event_id", "prosthesis_serial", "event_time", "movement_type", "response_ms",
    "myo_amplitude_uv", "battery_level", "error_code", "event_date",
]

DROP_STAGE_DAY = f"ALTER TABLE {DATABASE}.telemetry_events_stage DROP PARTITION {{day:Date}}"

COUNT_STAGE_DAY = f"SELECT count() FROM {DATABASE}.telemetry_events_stage WHERE event_date = {{day:Date}}"

# Объединение телеметрии с CRM и агрегация по протезу за сутки.
# События протезов, которых нет в CRM, в витрину не попадают.
BUILD_MART = f"""
INSERT INTO {DATABASE}.user_prosthesis_daily
SELECT
    c.username,
    c.customer_id,
    c.full_name,
    p.serial_number,
    p.model,
    t.event_date,
    toUInt32(count()),
    sumMap(map(toString(t.movement_type), toUInt32(1))),
    avg(t.response_ms),
    quantile(0.95)(t.response_ms),
    max(t.response_ms),
    toUInt32(countIf(t.response_ms > {{slow_ms:UInt16}})),
    toUInt32(countIf(t.error_code != '')),
    avg(t.myo_amplitude_uv),
    min(t.battery_level),
    avg(t.battery_level),
    {{built_at:DateTime}}
FROM {DATABASE}.telemetry_events_stage AS t
INNER JOIN {DATABASE}.crm_prostheses AS p ON p.serial_number = t.prosthesis_serial
INNER JOIN {DATABASE}.crm_customers AS c ON c.customer_id = p.customer_id
WHERE t.event_date = {{day:Date}}
GROUP BY c.username, c.customer_id, c.full_name, p.serial_number, p.model, t.event_date
"""

COUNT_MART_DAY = (
    f"SELECT count() FROM {DATABASE}.user_prosthesis_daily FINAL WHERE report_date = {{day:Date}}"
)

LOADED_DAY_COLUMNS = ["report_date", "rows_count", "loaded_at"]
