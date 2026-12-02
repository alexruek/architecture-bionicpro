"""CDC CRM (задание 4): PostgreSQL, Debezium, Kafka и ClickHouse используют значения из config/defaults.toml
и согласованы между собой."""

import json
import re
from urllib.parse import urlparse

import pytest

from conftest import ROOT

CRM_INIT = ROOT / "crm-db" / "init.sql"
CONNECTOR = ROOT / "debezium" / "crm-connector.json"
REGISTER = ROOT / "debezium" / "register.sh"
CDC_SQL = ROOT / "clickhouse" / "init" / "02_crm_cdc.sql"
MART_SQL = ROOT / "clickhouse" / "init" / "03_report_mart.sql"
# Служебные поля, которые добавляет ExtractNewRecordState (add.fields и признак удаления).
CDC_FIELDS = {"__op", "__lsn", "__source_ts_ms", "__deleted"}


@pytest.fixture(scope="module")
def services(compose):
    return compose["services"]


@pytest.fixture(scope="module")
def connector():
    return json.loads(CONNECTOR.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def crm_sql():
    return CRM_INIT.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def cdc_sql():
    return CDC_SQL.read_text(encoding="utf-8")


def _source_columns(crm_sql: str, table: str) -> list[str]:
    body = re.search(rf"CREATE TABLE {table} \((.*?)\n\);", crm_sql, re.S).group(1)
    return [line.split()[0] for line in body.strip().splitlines() if line.strip()]


def _ch_table(sql: str, name: str) -> str:
    return re.search(rf"CREATE TABLE IF NOT EXISTS {re.escape(name)}\n\((.*?)\n\)(.*?);", sql, re.S).group(0)


def _ch_columns(table_sql: str) -> list[str]:
    body = table_sql.split("\n(", 1)[1].split("\n)", 1)[0]
    lines = [line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("--")]
    return [line.split()[0].strip("`") for line in lines]


def _excluded(connector) -> dict[str, set]:
    result: dict[str, set] = {}
    for item in connector["column.exclude.list"].split(","):
        schema, table, column = item.split(".")
        result.setdefault(f"{schema}.{table}", set()).add(column)
    return result


def test_crm_db_logical_replication(services, defaults):
    command = services["crm-db"]["command"]
    assert command[0] == "postgres"
    settings = dict(arg.split("=", 1) for arg in command[2::2])
    assert command[1::2] == ["-c"] * len(settings)
    assert settings["wal_level"] == "logical"
    assert settings["max_slot_wal_keep_size"] == defaults["crm_db"]["max_slot_wal_keep_size"]
    assert int(settings["max_replication_slots"]) >= 1 and int(settings["max_wal_senders"]) >= 1


def test_airflow_does_not_read_crm(services, crm_sql):
    # Массовых выгрузок из CRM нет: у Airflow нет подключения к crm-db, а в CRM нет роли ETL.
    env = services["airflow"]["environment"]
    assert not any("crm-db" in str(v) for v in env.values())
    assert "crm-db" not in services["airflow"]["depends_on"]
    assert "etl_reader" not in crm_sql
    dag = (ROOT / "airflow" / "dags" / "reports_mart.py").read_text(encoding="utf-8")
    assert "crm_db" not in dag.lower()


def test_debezium_role_has_replication_and_read_only_access(crm_sql, connector, defaults):
    cfg = defaults["crm_db"]
    user = cfg["cdc_user"]
    password = re.search(rf"CREATE ROLE {user} LOGIN REPLICATION PASSWORD '([^']+)'", crm_sql).group(1)
    assert (connector["database.user"], connector["database.password"]) == (user, password)
    grants = re.findall(rf"GRANT (\w+) ON (?!DATABASE|SCHEMA)([^;]+) TO {user};", crm_sql)
    assert grants and {g for g, _ in grants} == {"SELECT"}
    tables = {t.strip() for _, names in grants for t in names.split(",")}
    assert {f"public.{t}" for t in tables} == set(cfg["cdc_tables"])


def test_publication_and_replica_identity(crm_sql, connector, defaults):
    cfg = defaults["crm_db"]
    tables = re.search(rf"CREATE PUBLICATION {cfg['publication']} FOR TABLE ([^;]+);", crm_sql).group(1)
    assert {f"public.{t.strip()}" for t in tables.split(",")} == set(cfg["cdc_tables"])
    for table in cfg["cdc_tables"]:
        assert f"ALTER TABLE {table.split('.')[1]} REPLICA IDENTITY FULL;" in crm_sql
    # Публикацию создает администратор CRM, коннектор ее не создает.
    assert connector["publication.name"] == cfg["publication"]
    assert connector["publication.autocreate.mode"] == "disabled"


def test_connector_config(connector, services, defaults):
    cfg, kc = defaults["crm_db"], defaults["kafka_connect"]
    env = services["crm-db"]["environment"]
    assert connector["name"] == kc["connector_name"]
    assert connector["connector.class"] == "io.debezium.connector.postgresql.PostgresConnector"
    assert (connector["database.hostname"], connector["database.port"]) == ("crm-db", "5432")
    assert connector["database.dbname"] == cfg["database"] == env["POSTGRES_DB"]
    assert connector["plugin.name"] == "pgoutput"
    assert connector["slot.name"] == cfg["replication_slot"]
    assert connector["topic.prefix"] == kc["topic_prefix"]
    assert connector["table.include.list"].split(",") == cfg["cdc_tables"]
    assert connector["snapshot.mode"] == "initial"


def test_connector_does_not_publish_contacts(connector):
    # Email и телефон клиента не покидают CRM: их нет ни в Kafka, ни в OLAP.
    assert {"email", "phone"} <= _excluded(connector)["public.customers"]


def test_connector_message_format(connector):
    # Плоский JSON без схемы: строка таблицы и служебные поля, удаление - строка с признаком удаления.
    for side in ("key", "value"):
        assert connector[f"{side}.converter"] == "org.apache.kafka.connect.json.JsonConverter"
        assert connector[f"{side}.converter.schemas.enable"] == "false"
    assert connector["transforms"] == "unwrap"
    assert connector["transforms.unwrap.type"] == "io.debezium.transforms.ExtractNewRecordState"
    assert connector["transforms.unwrap.add.fields"] == "op,lsn,source.ts_ms"
    assert connector["transforms.unwrap.delete.tombstone.handling.mode"] == "rewrite"
    # Сжатые топики хранят последнюю версию каждой строки: реплику можно пересобрать из Kafka.
    assert connector["topic.creation.default.cleanup.policy"] == "compact"
    assert connector["topic.creation.default.replication.factor"] == "1"


def test_kafka_services(services, defaults):
    kafka, kc = defaults["kafka"], defaults["kafka_connect"]
    assert services["kafka"]["image"] == kafka["image"]
    env = services["kafka"]["environment"]
    assert env["KAFKA_ADVERTISED_LISTENERS"] == f"PLAINTEXT://{kafka['bootstrap_servers']}"
    assert env["KAFKA_AUTO_CREATE_TOPICS_ENABLE"] == "false"
    # Брокер доступен только во внутренней сети стенда.
    assert "ports" not in services["kafka"]
    connect = services["kafka-connect"]
    assert connect["image"] == kc["image"]
    assert connect["environment"]["BOOTSTRAP_SERVERS"] == kafka["bootstrap_servers"]
    assert connect["environment"]["GROUP_ID"] == kc["group_id"]
    assert connect["ports"] == [f'{kc["host_port"]}:8083']
    assert urlparse(kc["url"]).port == 8083
    assert connect["depends_on"]["kafka"]["condition"] == "service_healthy"
    assert connect["depends_on"]["crm-db"]["condition"] == "service_healthy"


def test_connector_registration(services, connector, defaults):
    kc = defaults["kafka_connect"]
    init = services["debezium-init"]
    assert init["image"] == kc["init_image"]
    assert init["environment"] == {"CONNECT_URL": kc["url"], "CONNECTOR_NAME": connector["name"]}
    assert init["volumes"] == ["./debezium:/debezium:ro"]
    script = REGISTER.read_text(encoding="utf-8")
    assert f"CONFIG=/debezium/{CONNECTOR.name}" in script
    # PUT создает коннектор или обновляет его конфигурацию: повторный запуск стенда безопасен.
    assert "-X PUT" in script and '"$CONNECT_URL/connectors/$CONNECTOR_NAME/config"' in script


@pytest.mark.parametrize("source, queue, replica", [
    ("customers", "crm_customers_queue", "crm_customers"),
    ("prostheses", "crm_prostheses_queue", "crm_prostheses"),
])
def test_kafka_engine_reads_connector_topic(cdc_sql, crm_sql, connector, defaults, source, queue, replica):
    db = defaults["clickhouse"]["database"]
    table = _ch_table(cdc_sql, f"{db}.{queue}")
    settings = dict(re.findall(r"(\w+) = '?([^',\n]+)'?", table.split("SETTINGS", 1)[1]))
    assert settings["kafka_broker_list"] == defaults["kafka"]["bootstrap_servers"]
    assert settings["kafka_topic_list"] == f"{connector['topic.prefix']}.public.{source}"
    assert settings["kafka_group_name"] == f"clickhouse-crm-{source}"
    assert settings["kafka_format"] == "JSONEachRow"
    assert settings["kafka_handle_error_mode"] == "stream"
    # Столбцы очереди - это поля сообщения: столбцы таблицы CRM без исключенных и служебные поля CDC.
    expected = [c for c in _source_columns(crm_sql, source) if c not in _excluded(connector).get(f"public.{source}", set())]
    assert _ch_columns(table) == expected + sorted(CDC_FIELDS, key=["__op", "__lsn", "__source_ts_ms", "__deleted"].index)
    # Реплика хранит последнюю версию строки по позиции в WAL, удаленные строки скрываются в FINAL.
    assert "ENGINE = ReplacingMergeTree(version, is_deleted)" in _ch_table(cdc_sql, f"{db}.{replica}")
    consumer = re.search(rf"TO {db}.{replica} AS(.*?);", cdc_sql, re.S).group(1)
    assert f"FROM {db}.{queue}" in consumer and "WHERE length(_error) = 0" in consumer
    errors = re.search(rf"TO {db}.{defaults['clickhouse']['errors_table']} AS(.*?FROM {db}.{queue}.*?);", cdc_sql, re.S)
    assert errors and "WHERE length(_error) > 0" in errors.group(1)


def test_mart_is_built_by_materialized_view(defaults):
    ch = defaults["clickhouse"]
    db = ch["database"]
    sql = MART_SQL.read_text(encoding="utf-8")
    view = re.search(rf"CREATE MATERIALIZED VIEW IF NOT EXISTS {db}.(\w+) TO {db}.(\w+) AS(.*?);", sql, re.S)
    assert view.group(2) == ch["mart_table"]
    body = view.group(3)
    # Срабатывает на вставку суточных агрегатов телеметрии и присоединяет актуальную реплику CRM.
    assert f"FROM {db}.{ch['telemetry_daily_table']} AS t" in body
    assert f"FROM {db}.crm_prostheses FINAL" in body and f"FROM {db}.crm_customers FINAL" in body
    assert body.count("WHERE is_deleted = 0") == 2
    # Столбцы витрины совпадают со столбцами SELECT представления.
    mart_columns = _ch_columns(_ch_table(sql, f"{db}.{ch['mart_table']}"))
    assert re.findall(r" AS (\w+),?\n", body.split("FROM")[0]) == mart_columns


def test_reports_api_reads_new_mart(defaults):
    repo = (ROOT / "reports-api" / "app" / "repository.py").read_text(encoding="utf-8")
    assert f'FROM {defaults["clickhouse"]["mart_table"]} FINAL' in repo
    users = (ROOT / "clickhouse" / "users.d" / "reports-users.xml").read_text(encoding="utf-8")
    assert f'GRANT SELECT ON {defaults["clickhouse"]["database"]}.{defaults["clickhouse"]["mart_table"]}<' in users
