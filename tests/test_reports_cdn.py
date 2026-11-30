"""MinIO, CDN и reports-api используют значения из config/defaults.toml и согласованы между собой."""

import json
import re
from urllib.parse import urlparse

import pytest

from conftest import ROOT

NGINX = ROOT / "nginx" / "nginx.conf"
MINIO = ROOT / "minio"


@pytest.fixture(scope="module")
def services(compose):
    return compose["services"]


@pytest.fixture(scope="module")
def nginx_conf() -> str:
    return NGINX.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def api_env(services):
    return services["reports-api"]["environment"]


def _json(name: str) -> dict:
    return json.loads((MINIO / name).read_text(encoding="utf-8"))


def _location(conf: str, prefix: str) -> str:
    start = conf.index(f"location {prefix} {{")
    depth, pos = 0, conf.index("{", start)
    for i in range(pos, len(conf)):
        depth += {"{": 1, "}": -1}.get(conf[i], 0)
        if depth == 0:
            return conf[pos:i]
    raise AssertionError(prefix)


# --- docker-compose ---

def test_images(services, defaults):
    assert services["minio"]["image"] == defaults["minio"]["image"]
    assert services["minio-init"]["image"] == defaults["minio"]["mc_image"]
    assert services["cdn"]["image"] == defaults["cdn"]["image"]


def test_minio_s3_api_is_not_published(services, defaults):
    # Наружу только консоль, S3 API доступен CDN и reports-api во внутренней сети.
    assert services["minio"]["ports"] == [f'{defaults["minio"]["console_port"]}:9001']
    assert urlparse(defaults["minio"]["endpoint_url"]).port == 9000


def test_cdn_service(services, defaults):
    cdn = defaults["cdn"]
    assert services["cdn"]["ports"] == [f'{cdn["host_port"]}:80']
    assert "./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro" in services["cdn"]["volumes"]
    assert urlparse(cdn["public_url"]).port == cdn["host_port"]


def test_reports_api_environment(api_env, defaults):
    ra, mn, cdn = defaults["reports_api"], defaults["minio"], defaults["cdn"]
    expected = {
        "MART_STATE_TTL_SECONDS": str(ra["mart_state_ttl_seconds"]),
        "S3_ENDPOINT_URL": mn["endpoint_url"],
        "S3_ACCESS_KEY": mn["api_user"],
        "S3_BUCKET": mn["bucket"],
        "CDN_PUBLIC_URL": cdn["public_url"],
        "CDN_LINK_TTL_SECONDS": str(cdn["link_ttl_seconds"]),
    }
    for key, value in expected.items():
        assert api_env[key] == value, key


def test_reports_api_starts_after_minio_init(services):
    assert services["reports-api"]["depends_on"]["minio-init"]["condition"] == "service_completed_successfully"
    assert services["minio-init"]["depends_on"]["minio"]["condition"] == "service_healthy"


def test_minio_init_environment(services, api_env, defaults):
    env, minio_env = services["minio-init"]["environment"], services["minio"]["environment"]
    assert env["MINIO_URL"] == defaults["minio"]["endpoint_url"]
    assert env["REPORTS_BUCKET"] == defaults["minio"]["bucket"]
    assert env["MINIO_ROOT_USER"] == minio_env["MINIO_ROOT_USER"]
    assert env["MINIO_ROOT_PASSWORD"] == minio_env["MINIO_ROOT_PASSWORD"]
    # reports-api входит в MinIO своей учетной записью, а не root.
    assert env["REPORTS_API_ACCESS_KEY"] == api_env["S3_ACCESS_KEY"]
    assert env["REPORTS_API_SECRET_KEY"] == api_env["S3_SECRET_KEY"]
    assert api_env["S3_ACCESS_KEY"] != minio_env["MINIO_ROOT_USER"]
    assert len(api_env["S3_SECRET_KEY"]) >= 8


# --- MinIO ---

def test_reports_api_policy_is_limited_to_bucket(defaults):
    bucket = defaults["minio"]["bucket"]
    actions = {
        (a, r)
        for st in _json("reports-api-policy.json")["Statement"]
        for a in st["Action"] for r in st["Resource"]
        if st["Effect"] == "Allow"
    }
    assert actions == {
        ("s3:ListBucket", f"arn:aws:s3:::{bucket}"),
        ("s3:GetObject", f"arn:aws:s3:::{bucket}/*"),
        ("s3:PutObject", f"arn:aws:s3:::{bucket}/*"),
    }


def test_anonymous_access_is_read_only_without_listing(defaults):
    (statement,) = _json("cdn-read-policy.json")["Statement"]
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == ["s3:GetObject"]
    assert statement["Resource"] == [f'arn:aws:s3:::{defaults["minio"]["bucket"]}/*']


def test_lifecycle_expiration(defaults):
    (rule,) = _json("lifecycle.json")["Rules"]
    assert rule["Status"] == "Enabled"
    assert rule["Expiration"] == {"Days": defaults["minio"]["object_expiration_days"]}


def test_init_script_applies_all_files(services):
    script = (MINIO / "init.sh").read_text(encoding="utf-8")
    for name in ("cdn-read-policy.json", "reports-api-policy.json", "lifecycle.json"):
        assert f"/init/{name}" in script, name
    assert "./minio:/init:ro" in services["minio-init"]["volumes"]
    for var in re.findall(r"\$\{?([A-Z_]+)", script):
        assert var in services["minio-init"]["environment"], var


# --- CDN (Nginx) ---

def test_nginx_proxies_bucket_of_reports(nginx_conf, defaults):
    loc = _location(nginx_conf, urlparse(defaults["cdn"]["public_url"]).path.rstrip("/") + "/")
    endpoint = urlparse(defaults["minio"]["endpoint_url"])
    assert f"server {endpoint.netloc};" in nginx_conf
    assert f"rewrite ^/reports/(.*)$ /{defaults['minio']['bucket']}/$1? break;" in loc
    assert "proxy_pass http://minio_s3;" in loc
    assert "limit_except GET" in loc


def test_nginx_checks_link_signature_with_shared_secret(nginx_conf, api_env):
    loc = _location(nginx_conf, "/reports/")
    assert "secure_link $arg_md5,$arg_expires;" in loc
    assert f'secure_link_md5 "$secure_link_expires$uri {api_env["CDN_LINK_SECRET"]}";' in loc
    # Проверка подписи выполняется в фазе rewrite до перевода пути в ключ бакета,
    # а значит до чтения из кеша и обращения к хранилищу.
    assert loc.index('if ($secure_link = "")') < loc.index('if ($secure_link = "0")') < loc.index("rewrite ")
    code = (ROOT / "reports-api" / "app" / "cdn.py").read_text(encoding="utf-8")
    assert 'f"{expires}{path} {secret}"' in code


def test_nginx_cache_settings(nginx_conf, defaults):
    cdn = defaults["cdn"]
    loc = _location(nginx_conf, "/reports/")
    assert f"max_size={cdn['cache_max_size']}" in nginx_conf
    assert "keys_zone=reports_cache:" in nginx_conf
    assert "proxy_cache reports_cache;" in loc
    # Параметры подписи не входят в ключ кеша: разные ссылки на один отчет - одна запись кеша.
    assert "proxy_cache_key $uri;" in loc
    assert f"proxy_cache_valid 200 {cdn['cache_valid_minutes']}m;" in loc
    assert "proxy_cache_lock on;" in loc
    assert f'add_header Cache-Control "private, max-age={cdn["link_ttl_seconds"]}" always;' in loc


def test_nginx_allows_only_frontend_origin(nginx_conf, defaults):
    origins = re.findall(r'Access-Control-Allow-Origin "([^"]+)"', nginx_conf)
    assert origins and set(origins) == {defaults["auth_client"]["frontend_url"]}


def test_frontend_downloads_report_without_cookies():
    api = (ROOT / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    body = re.search(r"export async function fetchReport.*", api, re.S).group(0)
    assert "fetch(link.url, { credentials: 'omit' })" in body
