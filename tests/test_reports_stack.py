"""Сервис отчетов, Airflow и ClickHouse используют значения из config/defaults.toml и согласованы между собой."""

import hashlib
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

import pytest

from conftest import ROOT

INIT = ROOT / "clickhouse" / "init"
USERS = ROOT / "clickhouse" / "users.d" / "reports-users.xml"


@pytest.fixture(scope="module")
def services(compose):
    return compose["services"]


@pytest.fixture(scope="module")
def ch_users():
    root = ET.parse(USERS).getroot()
    return {
        user.tag: {
            "hash": user.findtext("password_sha256_hex"),
            "grants": [q.text for q in user.findall("grants/query")],
        }
        for user in root.find("users")
    }


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _init_password(path, role: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    return re.search(rf"CREATE ROLE {role} LOGIN PASSWORD '([^']+)'", text).group(1)


def test_reports_api_environment(services, defaults):
    env = services["reports-api"]["environment"]
    kc, ra, ch = defaults["keycloak"], defaults["reports_api"], defaults["clickhouse"]
    expected = {
        "KEYCLOAK_PUBLIC_URL": kc["public_url"],
        "KEYCLOAK_INTERNAL_URL": kc["internal_url"],
        "KEYCLOAK_REALM": kc["realm"],
        "TOKEN_AUDIENCE": ra["audience"],
        "TOKEN_AUTHORIZED_PARTY": defaults["auth_client"]["client_id"],
        "REQUIRED_ROLE": ra["required_role"],
        "CLICKHOUSE_URL": ch["http_url"],
        "CLICKHOUSE_USER": ch["api_user"],
        "CLICKHOUSE_DATABASE": ch["database"],
        "REPORT_DEFAULT_PERIOD_DAYS": str(ra["default_period_days"]),
        "REPORT_MAX_PERIOD_DAYS": str(ra["max_period_days"]),
        "SLOW_RESPONSE_MS": str(defaults["airflow"]["slow_response_ms"]),
    }
    for key, value in expected.items():
        assert env[key] == value, key
    assert services["reports-api"]["ports"] == [f'{ra["host_port"]}:8000']
    assert ra["upstream_url"] == "http://reports-api:8000"


def test_airflow_environment(services, defaults):
    env = services["airflow"]["environment"]
    af = defaults["airflow"]
    assert env["REPORTS_ETL_SCHEDULE"] == af["schedule"]
    assert env["REPORTS_ETL_START_DATE"] == af["start_date"]
    assert env["REPORTS_ETL_BATCH_SIZE"] == str(af["etl_batch_size"])
    assert env["REPORTS_SLOW_RESPONSE_MS"] == str(af["slow_response_ms"])
    assert services["airflow"]["ports"] == [f'{af["web_port"]}:8080']
    assert env["AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION"] == "false"


def test_images(services, defaults):
    assert services["crm-db"]["image"] == defaults["crm_db"]["image"]
    assert services["telemetry-db"]["image"] == defaults["telemetry_db"]["image"]
    assert services["clickhouse"]["image"] == defaults["clickhouse"]["image"]
    dockerfile = (ROOT / "airflow" / "Dockerfile").read_text(encoding="utf-8")
    image = defaults["airflow"]["image"]
    assert f"FROM {image}\n" in dockerfile
    version, python = re.match(r"apache/airflow:([\d.]+)-python([\d.]+)$", image).groups()
    assert f"constraints-{version}/constraints-{python}.txt" in dockerfile


def test_airflow_reads_telemetry_with_readonly_role(services, defaults):
    section, service, conn = "telemetry_db", "telemetry-db", "AIRFLOW_CONN_TELEMETRY_DB"
    cfg = defaults[section]
    url = urlparse(services["airflow"]["environment"][conn])
    assert (url.hostname, url.port, url.path.lstrip("/")) == (service, 5432, cfg["database"])
    assert url.username == cfg["etl_user"]
    assert services[service]["environment"]["POSTGRES_DB"] == cfg["database"]
    init = f"{service}/init.sql"
    assert url.password == _init_password(init, cfg["etl_user"])
    text = (ROOT / init).read_text(encoding="utf-8")
    grants = re.findall(rf"GRANT (\w+) ON (?!DATABASE|SCHEMA)[^;]+ TO {cfg['etl_user']};", text)
    assert grants and set(grants) == {"SELECT"}


def test_dag_connection_ids_match_environment(services):
    dag = (ROOT / "airflow" / "dags" / "reports_mart.py").read_text(encoding="utf-8")
    env = services["airflow"]["environment"]
    for conn_id in re.findall(r'_CONN_ID = "([a-z_]+)"', dag):
        assert f"AIRFLOW_CONN_{conn_id.upper()}" in env, conn_id
    for name in re.findall(r'_env\("([A-Z_]+)"\)', dag):
        assert name in env, name


def test_dag_id(defaults):
    dag = (ROOT / "airflow" / "dags" / "reports_mart.py").read_text(encoding="utf-8")
    assert f'DAG_ID = "{defaults["airflow"]["dag_id"]}"' in dag


def test_clickhouse_users_and_passwords(services, defaults, ch_users):
    ch = defaults["clickhouse"]
    assert set(ch_users) == {ch["etl_user"], ch["api_user"]}
    api_password = services["reports-api"]["environment"]["CLICKHOUSE_PASSWORD"]
    assert ch_users[ch["api_user"]]["hash"] == _sha256(api_password)
    url = urlparse(services["airflow"]["environment"]["AIRFLOW_CONN_CLICKHOUSE_REPORTS"])
    assert url.username == ch["etl_user"]
    assert (url.hostname, url.port, url.path.lstrip("/")) == ("clickhouse", 8123, ch["database"])
    assert ch_users[ch["etl_user"]]["hash"] == _sha256(url.password)


def test_api_user_reads_only_mart(defaults, ch_users):
    ch = defaults["clickhouse"]
    assert sorted(ch_users[ch["api_user"]]["grants"]) == sorted([
        f'GRANT SELECT ON {ch["database"]}.{ch["mart_table"]}',
        f'GRANT SELECT ON {ch["database"]}.{ch["loaded_days_table"]}',
    ])
    (etl_grant,) = ch_users[ch["etl_user"]]["grants"]
    assert etl_grant.endswith(f'ON {ch["database"]}.*')
    assert "ALL" not in etl_grant and "DROP TABLE" not in etl_grant


def test_clickhouse_schema(defaults):
    ch = defaults["clickhouse"]
    sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted(INIT.glob("*.sql")))
    db = ch["database"]
    tables = (ch["mart_table"], ch["loaded_days_table"], ch["telemetry_daily_table"], ch["errors_table"],
              "crm_customers", "crm_prostheses", "telemetry_events_stage")
    for table in tables:
        assert sql.count(f"CREATE TABLE IF NOT EXISTS {db}.{table}\n") == 1, table
    mart = sql.split(f"{db}.{ch['mart_table']}\n")[1].split(";")[0]
    # Быстрый доступ к отчету пользователя: username - первый столбец ключа сортировки.
    assert "ORDER BY (username, report_date, prosthesis_serial)" in mart
    assert f"TTL event_date + INTERVAL {ch['stage_ttl_days']} DAY" in sql
    # Контакты клиента в OLAP не копируются.
    crm = sql.split(f"{db}.crm_customers\n")[1].split(";")[0]
    assert "email" not in crm and "phone" not in crm


def test_api_reads_tables_from_defaults(defaults):
    repo = (ROOT / "reports-api" / "app" / "repository.py").read_text(encoding="utf-8")
    assert f'FROM {defaults["clickhouse"]["mart_table"]} FINAL' in repo
    assert f'FROM {defaults["clickhouse"]["loaded_days_table"]} FINAL' in repo


def test_access_token_audience_for_reports_api(auth_client, realm, defaults):
    ra = defaults["reports_api"]
    mapper = next(m for m in auth_client["protocolMappers"] if m["protocolMapper"] == "oidc-audience-mapper")
    assert mapper["config"]["included.client.audience"] == ra["audience"]
    assert mapper["config"]["access.token.claim"] == "true"
    api_client = next(c for c in realm["clients"] if c["clientId"] == ra["audience"])
    assert api_client["bearerOnly"] is True
    assert ra["required_role"] in {r["name"] for r in realm["roles"]["realm"]}


def test_reports_api_reachable_only_through_auth_service():
    conf = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "reports-api" not in conf
    api = (ROOT / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    # Фронтенд не передает логин: пользователя определяет сервер по сессии.
    assert "username" not in re.search(r"export async function fetchReport.*", api, re.S).group(0)


def test_crm_customers_match_keycloak_users(realm):
    # Клиенты CRM связаны с учетными записями по логину: каждый логин есть в realm или в LDAP.
    sql = (ROOT / "crm-db" / "init.sql").read_text(encoding="utf-8")
    block = sql.split("INSERT INTO customers")[1].split(";")[0]
    crm_logins = set(re.findall(r"\('([a-z0-9.]+)', '", block))
    ldif = (ROOT / "ldap" / "config.ldif").read_text(encoding="utf-8")
    known = {u["username"] for u in realm["users"]} | set(re.findall(r"^uid: (\S+)$", ldif, re.M))
    assert crm_logins and crm_logins <= known
