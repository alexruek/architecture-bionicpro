"""Отчеты сохраняются в S3 и раздаются по подписанной ссылке CDN, витрина читается один раз на версию данных."""

import base64
import hashlib
import json
import re
from datetime import date
from urllib.parse import urlparse

from app.cdn import LinkSigner, secure_link_hash
from app.storage import report_key, user_token
from conftest import CDN_SECRET, bearer, daily_row, link_params, object_key

KEY_PATTERN = re.compile(r"^[0-9a-f]{32}/[0-9a-z]+/\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}\.json$")


def test_first_request_generates_report_and_saves_it(client, make_token, repo, storage):
    resp = client.get("/reports", headers=bearer(make_token()))
    assert resp.status_code == 200
    body = resp.json()
    assert body["cached"] is False
    assert body["data_version"] == "v1"
    assert len(repo.requests) == 1
    assert storage.puts == [object_key(resp)]
    assert resp.headers["Cache-Control"] == "no-store"


def test_repeated_request_is_served_from_storage_without_olap_queries(client, make_token, repo, storage):
    first = client.get("/reports", headers=bearer(make_token()))
    second = client.get("/reports", headers=bearer(make_token()))
    assert second.json()["cached"] is True
    assert object_key(second) == object_key(first)
    # Витрина прочитана один раз, состояние витрины взято из памяти процесса.
    assert len(repo.requests) == 1
    assert repo.state_requests == 1
    assert len(storage.puts) == 1


def test_default_and_explicit_period_share_one_object(client, make_token, repo):
    first = client.get("/reports", headers=bearer(make_token()))
    second = client.get("/reports?from=2026-10-31&to=2026-11-29", headers=bearer(make_token()))
    assert object_key(second) == object_key(first)
    assert second.json()["cached"] is True
    assert len(repo.requests) == 1


def test_new_mart_version_produces_new_object(client, make_token, repo, storage, clock, settings):
    first = client.get("/reports", headers=bearer(make_token()))
    repo.version = "v2"
    # В пределах ttl сервис еще не знает о новой версии.
    assert client.get("/reports", headers=bearer(make_token())).json()["cached"] is True
    clock.now += settings.mart_state_ttl_seconds
    after = client.get("/reports", headers=bearer(make_token()))
    assert after.json()["cached"] is False
    assert after.json()["data_version"] == "v2"
    assert object_key(after) != object_key(first)
    # Старый объект не перезаписывается: ссылки на него и кеш CDN остаются согласованными.
    assert object_key(first) in storage.objects
    assert len(repo.requests) == 2


def test_mart_state_is_refreshed_after_ttl_without_regeneration(client, make_token, repo, clock, settings):
    client.get("/reports", headers=bearer(make_token()))
    clock.now += settings.mart_state_ttl_seconds
    resp = client.get("/reports", headers=bearer(make_token()))
    assert repo.state_requests == 2
    assert resp.json()["cached"] is True
    assert len(repo.requests) == 1


def test_new_processed_day_moves_default_period(client, make_token, repo, clock, settings):
    client.get("/reports", headers=bearer(make_token()))
    repo.processed = repo.processed.__class__(date(2026, 11, 20), date(2026, 11, 30))
    repo.version = "v2"
    clock.now += settings.mart_state_ttl_seconds
    body = client.get("/reports", headers=bearer(make_token())).json()
    assert body["period"] == {"from": "2026-11-20", "to": "2026-11-30"}
    assert body["cached"] is False


def test_object_key_hides_username_and_separates_users(client, make_token, repo):
    repo.rows["prothetic2"] = [daily_row("BP-0003", date(2026, 11, 29))]
    own = object_key(client.get("/reports", headers=bearer(make_token("prothetic1"))))
    other = object_key(client.get("/reports", headers=bearer(make_token("prothetic2"))))
    for key in (own, other):
        assert KEY_PATTERN.match(key), key
        assert "prothetic" not in key
    assert own.split("/")[0] == user_token(CDN_SECRET, "prothetic1")
    assert own.split("/")[0] != other.split("/")[0]


def test_report_key_layout():
    key = report_key("s", "prothetic1", "abc123", date(2026, 11, 1), date(2026, 11, 30))
    token = user_token("s", "prothetic1")
    assert key == f"{token}/abc123/2026-11-01_2026-11-30.json"
    assert user_token("other-secret", "prothetic1") != token


def test_link_points_to_cdn_and_is_signed_for_nginx(client, make_token, clock, settings):
    resp = client.get("/reports", headers=bearer(make_token()))
    url = urlparse(resp.json()["url"])
    assert f"{url.scheme}://{url.netloc}" == "http://localhost:8090"
    assert url.path == f"/reports/{object_key(resp)}"
    params = link_params(resp)
    expires = int(clock.now) + settings.cdn_link_ttl_seconds
    assert params["expires"] == str(expires)
    # Та же формула, что в secure_link_md5 конфигурации Nginx: "$secure_link_expires$uri <секрет>".
    raw = hashlib.md5(f"{expires}{url.path} {CDN_SECRET}".encode()).digest()
    assert params["md5"] == base64.urlsafe_b64encode(raw).decode().rstrip("=")
    assert resp.json()["expires_at"].startswith("2027-01-15T")


def test_each_request_gets_fresh_link_to_same_object(client, make_token, clock):
    first = client.get("/reports", headers=bearer(make_token()))
    clock.now += 10
    second = client.get("/reports", headers=bearer(make_token()))
    assert object_key(first) == object_key(second)
    assert link_params(first)["expires"] != link_params(second)["expires"]


def test_secure_link_hash_has_no_padding():
    token = secure_link_hash("/reports/a.json", 1, "s")
    assert len(token) == 22 and "=" not in token and "+" not in token and "/" not in token


def test_signer_keeps_public_path_prefix():
    link = LinkSigner("https://cdn.example.org/reports/", "s", 60, clock=lambda: 100).sign("k/v/p.json")
    assert link.url.startswith("https://cdn.example.org/reports/k/v/p.json?md5=")
    assert link.expires == 160


def test_stored_report_is_utf8_json(fetch_report, repo):
    repo.rows["prothetic1"] = [daily_row("BP-0001", date(2026, 11, 29), customer_name="Иван Петров")]
    assert fetch_report("from=2026-11-29&to=2026-11-29")["customer_name"] == "Иван Петров"


def test_stored_object_is_readable_report(client, make_token, storage):
    resp = client.get("/reports?from=2026-11-28&to=2026-11-29", headers=bearer(make_token()))
    raw = storage.objects[object_key(resp)]
    report = json.loads(raw.decode("utf-8"))
    assert report["period"] == resp.json()["period"]
    assert [d["date"] for d in report["prostheses"][0]["days"]] == ["2026-11-28", "2026-11-29"]


def test_object_storage_unavailable_returns_503_without_olap_read(client, make_token, repo, storage):
    storage.unavailable = True
    resp = client.get("/reports", headers=bearer(make_token()))
    assert resp.status_code == 503
    assert resp.json()["detail"] == "object storage is unavailable"
    assert repo.requests == []


def test_rejected_requests_do_not_touch_storage(client, make_token, repo, storage):
    assert client.get("/reports").status_code == 401
    assert client.get("/reports", headers=bearer(make_token("user1", roles=("user",)))).status_code == 403
    assert client.get("/reports?username=prothetic2", headers=bearer(make_token())).status_code == 403
    assert client.get("/reports?from=2026-12-01", headers=bearer(make_token())).status_code == 409
    assert storage.objects == {}
    assert repo.requests == []
