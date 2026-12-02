-- Реплика CRM в OLAP через CDC: Debezium публикует изменения таблиц CRM в Kafka,
-- таблицы с движком Kafka читают топики, MaterializedView раскладывают сообщения в реплику.
--
-- Сообщение Debezium после ExtractNewRecordState - JSON со строкой таблицы и служебными полями:
-- операция (__op), позиция в WAL (__lsn), время изменения в CRM (__source_ts_ms),
-- признак удаления (__deleted, 'true' или 'false'). Email и телефон Debezium не передает.

-- Сообщения, которые не удалось разобрать. Они не теряются и не останавливают чтение топика.
CREATE TABLE IF NOT EXISTS reports.crm_cdc_errors
(
    received_at DateTime,
    topic       LowCardinality(String),
    partition   UInt64,
    offset      UInt64,
    raw_message String,
    error       String
)
ENGINE = MergeTree
ORDER BY (topic, received_at)
TTL received_at + INTERVAL 30 DAY DELETE;

-- Клиенты CRM.

CREATE TABLE IF NOT EXISTS reports.crm_customers_queue
(
    id               UInt32,
    username         String,
    full_name        String,
    country          String,
    `__op`           String,
    `__lsn`          UInt64,
    `__source_ts_ms` UInt64,
    `__deleted`      String
)
ENGINE = Kafka
SETTINGS
    kafka_broker_list = 'kafka:9092',
    kafka_topic_list = 'crm.public.customers',
    kafka_group_name = 'clickhouse-crm-customers',
    kafka_format = 'JSONEachRow',
    kafka_num_consumers = 1,
    kafka_handle_error_mode = 'stream',
    input_format_skip_unknown_fields = 1;

-- Последняя версия строки определяется позицией изменения в WAL, удаленная строка
-- помечается is_deleted = 1: запросы с FINAL ее не возвращают.
CREATE TABLE IF NOT EXISTS reports.crm_customers
(
    customer_id UInt32,
    username    String,
    full_name   String,
    country     LowCardinality(String),
    is_deleted  UInt8,
    version     UInt64,
    changed_at  DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(version, is_deleted)
ORDER BY customer_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS reports.crm_customers_consumer TO reports.crm_customers AS
SELECT
    id AS customer_id,
    username,
    full_name,
    country,
    toUInt8(`__deleted` = 'true') AS is_deleted,
    `__lsn` AS version,
    fromUnixTimestamp64Milli(toInt64(`__source_ts_ms`), 'UTC') AS changed_at
FROM reports.crm_customers_queue
WHERE length(_error) = 0;

CREATE MATERIALIZED VIEW IF NOT EXISTS reports.crm_customers_errors_consumer TO reports.crm_cdc_errors AS
SELECT now() AS received_at, _topic AS topic, _partition AS partition, _offset AS offset,
       _raw_message AS raw_message, _error AS error
FROM reports.crm_customers_queue
WHERE length(_error) > 0;

-- Протезы CRM.

CREATE TABLE IF NOT EXISTS reports.crm_prostheses_queue
(
    id               UInt32,
    serial_number    String,
    customer_id      UInt32,
    model            String,
    limb_side        String,
    -- Debezium передает тип date числом дней от 1970-01-01.
    installed_at     Int32,
    `__op`           String,
    `__lsn`          UInt64,
    `__source_ts_ms` UInt64,
    `__deleted`      String
)
ENGINE = Kafka
SETTINGS
    kafka_broker_list = 'kafka:9092',
    kafka_topic_list = 'crm.public.prostheses',
    kafka_group_name = 'clickhouse-crm-prostheses',
    kafka_format = 'JSONEachRow',
    kafka_num_consumers = 1,
    kafka_handle_error_mode = 'stream',
    input_format_skip_unknown_fields = 1;

-- Ключ - идентификатор строки CRM: смена серийного номера или владельца заменяет строку, а не добавляет новую.
CREATE TABLE IF NOT EXISTS reports.crm_prostheses
(
    prosthesis_id UInt32,
    serial_number String,
    customer_id   UInt32,
    model         LowCardinality(String),
    limb_side     LowCardinality(String),
    installed_at  Date,
    is_deleted    UInt8,
    version       UInt64,
    changed_at    DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(version, is_deleted)
ORDER BY prosthesis_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS reports.crm_prostheses_consumer TO reports.crm_prostheses AS
SELECT
    id AS prosthesis_id,
    serial_number,
    customer_id,
    model,
    limb_side,
    addDays(toDate('1970-01-01'), installed_at) AS installed_at,
    toUInt8(`__deleted` = 'true') AS is_deleted,
    `__lsn` AS version,
    fromUnixTimestamp64Milli(toInt64(`__source_ts_ms`), 'UTC') AS changed_at
FROM reports.crm_prostheses_queue
WHERE length(_error) = 0;

CREATE MATERIALIZED VIEW IF NOT EXISTS reports.crm_prostheses_errors_consumer TO reports.crm_cdc_errors AS
SELECT now() AS received_at, _topic AS topic, _partition AS partition, _offset AS offset,
       _raw_message AS raw_message, _error AS error
FROM reports.crm_prostheses_queue
WHERE length(_error) > 0;
