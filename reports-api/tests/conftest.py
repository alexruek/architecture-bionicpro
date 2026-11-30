import json
import time
from datetime import date
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.auth import TokenVerifier
from app.cdn import LinkSigner
from app.config import Settings
from app.main import create_app
from app.repository import CachedMartState, MartState, ProcessedPeriod
from app.storage import ObjectStorageUnavailable

CDN_SECRET = "test-cdn-secret"


@pytest.fixture(scope="session")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def settings():
    return Settings(
        keycloak_public_url="http://localhost:8080",
        keycloak_internal_url="http://keycloak:8080",
        keycloak_realm="reports-realm",
        token_audience="reports-api",
        authorized_party="bionicpro-auth",
        required_role="prothetic_user",
        clickhouse_url="http://clickhouse:8123",
        clickhouse_user="reports_api",
        clickhouse_password="unused",
        clickhouse_database="reports",
        default_period_days=30,
        max_period_days=366,
        slow_response_ms=100,
        mart_state_ttl_seconds=60,
        s3_endpoint_url="http://minio:9000",
        s3_access_key="reports_api",
        s3_secret_key="unused",
        s3_bucket="bionicpro-reports",
        cdn_public_url="http://localhost:8090/reports",
        cdn_link_secret=CDN_SECRET,
        cdn_link_ttl_seconds=300,
    )


class FakeJwks:
    """Заменяет PyJWKClient: отдает открытый ключ тестовой пары."""

    def __init__(self, key):
        self.key = key
        self.fail = False

    def get_signing_key_from_jwt(self, token):
        if self.fail:
            raise jwt.PyJWKClientConnectionError("keycloak is down")
        return jwt.PyJWK.from_dict(
            {**jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True), "kid": "k1"}
        )


def daily_row(serial: str, day: date, events: int = 288, avg: float = 75.0, slow: int = 60, **overrides) -> dict:
    row = {
        "prosthesis_serial": serial,
        "prosthesis_model": "BionicHand X2",
        "customer_name": "Prothetic One",
        "report_date": day,
        "events_count": events,
        "movement_counts": {"grip": events // 2, "pinch": events - events // 2},
        "avg_response_ms": avg,
        "p95_response_ms": 139.0,
        "max_response_ms": 149,
        "slow_events_count": slow,
        "errors_count": 2,
        "avg_myo_amplitude_uv": 125.04,
        "min_battery_level": 21,
        "avg_battery_level": 60.4,
    }
    row.update(overrides)
    return row


class FakeRepository:
    """Витрина в памяти: строки по пользователям, обработанный период и версия данных."""

    def __init__(self):
        self.processed = ProcessedPeriod(date(2026, 11, 20), date(2026, 11, 29))
        self.version = "v1"
        self.rows: dict[str, list[dict]] = {}
        self.requests: list[tuple] = []
        self.state_requests = 0
        self.unavailable = False

    def mart_state(self):
        from app.repository import StorageUnavailable

        self.state_requests += 1
        if self.unavailable:
            raise StorageUnavailable("down")
        return MartState(self.processed, self.version)

    def daily_rows(self, username, date_from, date_to):
        self.requests.append((username, date_from, date_to))
        return [r for r in self.rows.get(username, []) if date_from <= r["report_date"] <= date_to]


class FakeStorage:
    """Бакет S3 в памяти."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.unavailable = False

    def exists(self, key):
        if self.unavailable:
            raise ObjectStorageUnavailable("down")
        return key in self.objects

    def put(self, key, body):
        if self.unavailable:
            raise ObjectStorageUnavailable("down")
        self.puts.append(key)
        self.objects[key] = body


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def jwks(rsa_key):
    return FakeJwks(rsa_key)


@pytest.fixture
def repo():
    r = FakeRepository()
    r.rows["prothetic1"] = [daily_row("BP-0001", date(2026, 11, d)) for d in range(20, 30)]
    r.rows["prothetic2"] = [daily_row("BP-0003", date(2026, 11, 29), customer_name="Prothetic Two")]
    return r


@pytest.fixture
def storage():
    return FakeStorage()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(settings, jwks, repo, storage, clock):
    app = create_app(
        settings, verifier=TokenVerifier(settings, jwks_client=jwks), repository=repo, storage=storage,
        signer=LinkSigner(settings.cdn_public_url, settings.cdn_link_secret, settings.cdn_link_ttl_seconds, clock),
        mart_state=CachedMartState(repo, settings.mart_state_ttl_seconds, clock),
    )
    return TestClient(app)


@pytest.fixture
def make_token(rsa_key, settings):
    def factory(username="prothetic1", roles=("prothetic_user",), key=None, **overrides):
        now = int(time.time())
        claims = {
            "iss": settings.issuer,
            "aud": [settings.token_audience, "account"],
            "azp": settings.authorized_party,
            "sub": f"sub-{username}",
            "preferred_username": username,
            "realm_access": {"roles": list(roles)},
            "iat": now,
            "exp": now + 120,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key or rsa_key, algorithm="RS256", headers={"kid": "k1"})

    return factory


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def object_key(resp) -> str:
    """Ключ объекта S3 из ссылки CDN в ответе /reports."""
    return urlparse(resp.json()["url"]).path.removeprefix("/reports/")


def link_params(resp) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(resp.json()["url"]).query).items()}


@pytest.fixture
def fetch_report(client, storage, make_token):
    """Запрос /reports и чтение отчета из хранилища по выданной ссылке, как это делает CDN."""

    def factory(query: str = "", username: str = "prothetic1") -> dict:
        resp = client.get(f"/reports{'?' + query if query else ''}", headers=bearer(make_token(username)))
        assert resp.status_code == 200, resp.text
        return json.loads(storage.objects[object_key(resp)])

    return factory
