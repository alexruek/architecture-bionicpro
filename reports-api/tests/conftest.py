import time
from datetime import date

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.auth import TokenVerifier
from app.config import Settings
from app.main import create_app
from app.repository import ProcessedPeriod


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
    """Витрина в памяти: строки по пользователям и обработанный период."""

    def __init__(self):
        self.processed = ProcessedPeriod(date(2026, 11, 20), date(2026, 11, 29))
        self.rows: dict[str, list[dict]] = {}
        self.requests: list[tuple] = []
        self.unavailable = False

    def processed_period(self):
        from app.repository import StorageUnavailable

        if self.unavailable:
            raise StorageUnavailable("down")
        return self.processed

    def daily_rows(self, username, date_from, date_to):
        self.requests.append((username, date_from, date_to))
        return [r for r in self.rows.get(username, []) if date_from <= r["report_date"] <= date_to]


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
def client(settings, jwks, repo):
    app = create_app(settings, verifier=TokenVerifier(settings, jwks_client=jwks), repository=repo)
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
