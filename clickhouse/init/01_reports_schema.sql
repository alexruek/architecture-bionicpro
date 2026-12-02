-- OLAP-хранилище отчетов. Телеметрию загружает DAG reports_mart в Airflow,
-- данные CRM приходят из Kafka (02_crm_cdc.sql), витрину заполняет MaterializedView (03_report_mart.sql).
-- reports-api читает только витрину и список обработанных дней.

CREATE DATABASE IF NOT EXISTS reports;

-- Сырые события телеметрии за обрабатываемые сутки. Партиция - сутки,
-- повторная загрузка дня заменяет партицию целиком. Старые сутки удаляет TTL.
CREATE TABLE IF NOT EXISTS reports.telemetry_events_stage
(
    event_id          UInt64,
    prosthesis_serial String,
    event_time        DateTime64(3, 'UTC'),
    event_date        Date,
    movement_type     LowCardinality(String),
    response_ms       UInt16,
    myo_amplitude_uv  Float32,
    battery_level     UInt8,
    error_code        LowCardinality(String)
)
ENGINE = MergeTree
PARTITION BY event_date
ORDER BY (prosthesis_serial, event_time)
TTL event_date + INTERVAL 90 DAY DELETE;

-- Агрегаты телеметрии по протезу за сутки. DAG записывает сутки одним INSERT ... SELECT с GROUP BY,
-- поэтому каждая строка содержит полные сутки протеза. Вставка запускает MaterializedView витрины.
-- Повторная сборка дня записывает строки с новым built_at, дубликаты схлопывает ReplacingMergeTree.
CREATE TABLE IF NOT EXISTS reports.telemetry_daily
(
    prosthesis_serial    String,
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
ORDER BY (prosthesis_serial, report_date);

-- Сутки, для которых витрина собрана. По ним reports-api определяет, за какой период отчет уже готов.
CREATE TABLE IF NOT EXISTS reports.mart_loaded_days
(
    report_date Date,
    rows_count  UInt32,
    loaded_at   DateTime
)
ENGINE = ReplacingMergeTree(loaded_at)
ORDER BY report_date;
