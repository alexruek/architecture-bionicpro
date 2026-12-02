-- Витрина отчетов: агрегаты телеметрии по протезу за сутки вместе с данными клиента из реплики CRM.
-- Ключ сортировки начинается с username: отчет пользователя читается по префиксу первичного ключа.
-- Повторная сборка дня записывает строки с новым built_at, дубликаты схлопывает ReplacingMergeTree.
CREATE TABLE IF NOT EXISTS reports.user_report_daily
(
    username             String,
    customer_id          UInt32,
    customer_name        String,
    prosthesis_serial    String,
    prosthesis_model     LowCardinality(String),
    report_date          Date,
    events_count         UInt32,
    movement_counts      Map(LowCardinality(String), UInt32),
    avg_response_ms      Float32,
    p95_response_ms      Float32,
    max_response_ms      UInt16,
    slow_events_count    UInt32,
    errors_count         UInt32,
    avg_myo_amplitude_uv Float32,
    min_battery_level    UInt8,
    avg_battery_level    Float32,
    built_at             DateTime
)
ENGINE = ReplacingMergeTree(built_at)
PARTITION BY toYYYYMM(report_date)
ORDER BY (username, report_date, prosthesis_serial);

-- Объединение данных в момент вставки суточных агрегатов телеметрии: MaterializedView срабатывает
-- на вставку в telemetry_daily и присоединяет актуальные строки реплики CRM (FINAL, без удаленных).
-- Протезы, которых нет в CRM, в витрину не попадают, их число DAG выводит в журнал задачи.
CREATE MATERIALIZED VIEW IF NOT EXISTS reports.user_report_daily_mv TO reports.user_report_daily AS
SELECT
    c.username AS username,
    c.customer_id AS customer_id,
    c.full_name AS customer_name,
    t.prosthesis_serial AS prosthesis_serial,
    p.model AS prosthesis_model,
    t.report_date AS report_date,
    t.events_count AS events_count,
    t.movement_counts AS movement_counts,
    t.avg_response_ms AS avg_response_ms,
    t.p95_response_ms AS p95_response_ms,
    t.max_response_ms AS max_response_ms,
    t.slow_events_count AS slow_events_count,
    t.errors_count AS errors_count,
    t.avg_myo_amplitude_uv AS avg_myo_amplitude_uv,
    t.min_battery_level AS min_battery_level,
    t.avg_battery_level AS avg_battery_level,
    t.built_at AS built_at
FROM reports.telemetry_daily AS t
INNER JOIN
(
    SELECT serial_number, customer_id, model
    FROM reports.crm_prostheses FINAL
    WHERE is_deleted = 0
) AS p ON p.serial_number = t.prosthesis_serial
INNER JOIN
(
    SELECT customer_id, username, full_name
    FROM reports.crm_customers FINAL
    WHERE is_deleted = 0
) AS c ON c.customer_id = p.customer_id;
