import time
from datetime import date

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.repository import ProcessedPeriod
from conftest import bearer


# --- Аутентификация ---

def test_request_without_token_is_rejected(client, repo):
    resp = client.get("/reports")
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"].startswith("Bearer")
    assert repo.requests == []


def test_token_signed_by_other_key_is_rejected(client, make_token):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert client.get("/reports", headers=bearer(make_token(key=other))).status_code == 401


@pytest.mark.parametrize("override", [
    {"exp": int(time.time()) - 60},
    {"iss": "http://evil/realms/reports-realm"},
    {"aud": "account"},
    {"azp": "other-client"},
    {"preferred_username": None},
])
def test_invalid_claims_are_rejected(client, make_token, override):
    assert client.get("/reports", headers=bearer(make_token(**override))).status_code == 401


def test_unauthenticated_request_gets_401_before_parameter_checks(client):
    assert client.get("/reports?from=bad&username=prothetic2").status_code == 401


def test_keycloak_unavailable_returns_503(client, jwks, make_token):
    jwks.fail = True
    assert client.get("/reports", headers=bearer(make_token())).status_code == 503


# --- Авторизация: только свой отчет ---

def test_user_without_prosthesis_role_is_forbidden(client, make_token, repo):
    resp = client.get("/reports", headers=bearer(make_token("user1", roles=("user",))))
    assert resp.status_code == 403
    assert repo.requests == []


def test_report_is_built_for_token_owner(client, make_token, repo):
    resp = client.get("/reports", headers=bearer(make_token("prothetic1")))
    assert resp.status_code == 200
    body = resp.json()
    assert body["username"] == "prothetic1"
    assert [p["serial_number"] for p in body["prostheses"]] == ["BP-0001"]
    assert {u for u, _, _ in repo.requests} == {"prothetic1"}
    assert resp.headers["Cache-Control"] == "no-store"


def test_other_user_report_is_forbidden(client, make_token, repo):
    resp = client.get("/reports?username=prothetic2", headers=bearer(make_token("prothetic1")))
    assert resp.status_code == 403
    assert repo.requests == []


def test_explicit_own_username_is_allowed(client, make_token):
    resp = client.get("/reports?username=prothetic2", headers=bearer(make_token("prothetic2")))
    assert resp.status_code == 200
    assert resp.json()["customer_name"] == "Prothetic Two"


def test_administrator_role_does_not_grant_access_to_others(client, make_token):
    token = make_token("admin1", roles=("administrator", "prothetic_user"))
    assert client.get("/reports?username=prothetic1", headers=bearer(token)).status_code == 403


# --- Период: только обработанные Airflow сутки ---

def test_default_period_ends_at_last_processed_day(client, make_token, repo):
    body = client.get("/reports", headers=bearer(make_token())).json()
    assert body["period"] == {"from": "2026-11-20", "to": "2026-11-29"}
    assert body["requested_period"] == {"from": "2026-10-31", "to": "2026-11-29"}
    assert body["processed_period"] == {"from": "2026-11-20", "to": "2026-11-29"}
    assert body["complete"] is False
    assert repo.requests == [("prothetic1", date(2026, 11, 20), date(2026, 11, 29))]


def test_future_days_are_cut_to_processed_period(client, make_token, repo):
    body = client.get("/reports?from=2026-11-25&to=2026-12-05", headers=bearer(make_token())).json()
    assert body["period"] == {"from": "2026-11-25", "to": "2026-11-29"}
    assert body["complete"] is False
    assert repo.requests[-1][2] == date(2026, 11, 29)
    assert [d["date"] for d in body["prostheses"][0]["days"]][-1] == "2026-11-29"


def test_period_inside_processed_range_is_complete(client, make_token):
    body = client.get("/reports?from=2026-11-21&to=2026-11-22", headers=bearer(make_token())).json()
    assert body["complete"] is True
    assert len(body["prostheses"][0]["days"]) == 2


def test_not_processed_period_returns_409(client, make_token, repo):
    resp = client.get("/reports?from=2026-11-30&to=2026-12-01", headers=bearer(make_token()))
    assert resp.status_code == 409
    assert resp.json()["processed_period"] == {"from": "2026-11-20", "to": "2026-11-29"}
    assert repo.requests == []


def test_only_future_start_returns_409(client, make_token):
    assert client.get("/reports?from=2026-12-01", headers=bearer(make_token())).status_code == 409


def test_nothing_processed_yet_returns_409(client, make_token, repo):
    repo.processed = ProcessedPeriod(None, None)
    resp = client.get("/reports", headers=bearer(make_token()))
    assert resp.status_code == 409
    assert resp.json()["detail"] == "reports are not prepared yet"


@pytest.mark.parametrize("query", ["from=2026-11-29&to=2026-11-20", "from=2025-01-01&to=2026-11-29", "to=29.11.2026"])
def test_invalid_period_returns_422(client, make_token, query):
    assert client.get(f"/reports?{query}", headers=bearer(make_token())).status_code == 422


def test_storage_unavailable_returns_503(client, make_token, repo):
    repo.unavailable = True
    assert client.get("/reports", headers=bearer(make_token())).status_code == 503


# --- Содержимое отчета ---

def test_summary_is_aggregated_from_daily_rows(client, make_token, repo):
    from conftest import daily_row

    repo.rows["prothetic1"] = [
        daily_row("BP-0001", date(2026, 11, 28), events=100, avg=70.0, slow=10, min_battery_level=30),
        daily_row("BP-0001", date(2026, 11, 29), events=300, avg=90.0, slow=30, max_response_ms=200),
        daily_row("BP-0002", date(2026, 11, 29), events=10, prosthesis_model="BionicHand S1"),
    ]
    body = client.get("/reports?from=2026-11-28&to=2026-11-29", headers=bearer(make_token())).json()
    first, second = body["prostheses"]
    assert first["summary"]["events_count"] == 400
    assert first["summary"]["avg_response_ms"] == 85.0
    assert first["summary"]["slow_events_count"] == 40
    assert first["summary"]["slow_events_share"] == 0.1
    assert first["summary"]["max_response_ms"] == 200
    assert first["summary"]["min_battery_level"] == 21
    assert first["summary"]["movement_counts"] == {"grip": 200, "pinch": 200}
    assert second["model"] == "BionicHand S1"
    assert body["slow_response_threshold_ms"] == 100
    assert body["prostheses"][0]["days"][0]["avg_myo_amplitude_uv"] == 125.0


def test_user_without_data_gets_empty_report(client, make_token):
    body = client.get("/reports", headers=bearer(make_token("prothetic3"))).json()
    assert body["prostheses"] == []
    assert body["customer_name"] is None


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
