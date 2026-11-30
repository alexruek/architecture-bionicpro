"""Версия витрины, кеш ее состояния и разбор ответов S3."""

from datetime import date, datetime

import pytest
from minio.error import S3Error

from app.repository import CachedMartState, MartState, ProcessedPeriod, mart_version
from app.storage import ObjectStorageUnavailable, S3Reports
from conftest import FakeClock


def test_mart_version_changes_on_rebuild_and_new_day():
    base = mart_version(date(2026, 11, 20), date(2026, 11, 29), datetime(2026, 11, 30, 0, 5), 10)
    assert base == mart_version(date(2026, 11, 20), date(2026, 11, 29), datetime(2026, 11, 30, 0, 5), 10)
    assert base != mart_version(date(2026, 11, 20), date(2026, 11, 29), datetime(2026, 11, 30, 9, 0), 10)
    assert base != mart_version(date(2026, 11, 20), date(2026, 11, 30), datetime(2026, 12, 1, 0, 5), 11)
    assert len(base) == 16


class CountingRepository:
    def __init__(self):
        self.calls = 0

    def mart_state(self):
        self.calls += 1
        return MartState(ProcessedPeriod(None, None), f"v{self.calls}")


def test_cached_mart_state_respects_ttl():
    repo, clock = CountingRepository(), FakeClock(0)
    cache = CachedMartState(repo, 60, clock)
    assert cache.get().version == "v1"
    clock.now = 59
    assert cache.get().version == "v1"
    clock.now = 60
    assert cache.get().version == "v2"
    assert repo.calls == 2


def test_zero_ttl_reads_state_on_every_request():
    repo = CountingRepository()
    cache = CachedMartState(repo, 0, FakeClock(0))
    cache.get()
    cache.get()
    assert repo.calls == 2


class FakeMinio:
    def __init__(self, error=None):
        self.error = error
        self.put = None

    def stat_object(self, bucket, key):
        if self.error:
            raise self.error
        return object()

    def put_object(self, bucket, key, data, length, content_type):
        if self.error:
            raise self.error
        self.put = (bucket, key, data.read(), length, content_type)


def _s3_error(code: str) -> S3Error:
    return S3Error(None, code, code, "/bionicpro-reports/k", "req", "host")


@pytest.fixture
def s3():
    return S3Reports("http://minio:9000", "reports_api", "secret", "bionicpro-reports")


def test_existing_object(s3):
    s3._client = FakeMinio()
    assert s3.exists("k") is True


@pytest.mark.parametrize("code", ["NoSuchKey", "NoSuchObject", "ResourceNotFound"])
def test_missing_object(s3, code):
    s3._client = FakeMinio(_s3_error(code))
    assert s3.exists("k") is False


@pytest.mark.parametrize("error", [_s3_error("AccessDenied"), _s3_error("NoSuchBucket"), ConnectionError("refused")])
def test_storage_errors_are_reported(s3, error):
    s3._client = FakeMinio(error)
    with pytest.raises(ObjectStorageUnavailable):
        s3.exists("k")
    with pytest.raises(ObjectStorageUnavailable):
        s3.put("k", b"{}")


def test_put_writes_json_object(s3):
    client = FakeMinio()
    s3._client = client
    s3.put("a/b/c.json", b'{"x":1}')
    assert client.put == ("bionicpro-reports", "a/b/c.json", b'{"x":1}', 7, "application/json; charset=utf-8")
