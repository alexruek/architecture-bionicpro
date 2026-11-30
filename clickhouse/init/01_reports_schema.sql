-- OLAP-хранилище отчетов. Таблицы заполняет DAG reports_mart в Airflow,
-- reports-api читает только витрину и список обработанных дней.

CREATE DATABASE IF NOT EXISTS reports;

-- Срез CRM: только поля, нужные отчету. Email и телефон в OLAP не копируются.
CREATE TABLE IF NOT EXISTS reports.crm_customers
(
    customer_id UInt32,
    username    String,
    full_name   String,
    country     LowCardinality(String),
    loaded_at   DateTime
)
ENGINE = MergeTree
ORDER BY customer_id;

CREATE TABLE IF NOT EXISTS reports.crm_prostheses
(
    serial_number String,
    customer_id   UInt32,
    model         LowCardinality(String),
    limb_side     LowCardinality(String),
    installed_at  Date,
    loaded_at     DateTime
)
ENGINE = MergeTree
ORDER BY serial_number;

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

-- Витрина отчетов: агрегаты телеметрии по протезу за сутки вместе с данными клиента из CRM.
-- Ключ сортировки начинается с username: отчет пользователя читается по префиксу первичного ключа.
-- Повторная сборка дня записывает строки с новым built_at, дубликаты схлопывает ReplacingMergeTree.
CREATE TABLE IF NOT EXISTS reports.user_prosthesis_daily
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

-- Сутки, для которых витрина собрана. По ним reports-api определяет, за какой период отчет уже готов.
CREATE TABLE IF NOT EXISTS reports.mart_loaded_days
(
    report_date Date,
    rows_count  UInt32,
    loaded_at   DateTime
)
ENGINE = ReplacingMergeTree(loaded_at)
ORDER BY report_date;
