from datetime import date, datetime, timezone

import pytest

from fakes import FakeClickHouse, FakeConnection
from reports_etl import sql, steps

NOW = datetime(2026, 11, 30, 1, 0, 0)
DAY = date(2026, 11, 29)


def event(i: int, serial: str = "BP-0001"):
    ts = datetime(2026, 11, 29, 0, i % 60, tzinfo=timezone.utc)
    return (i, serial, ts, "grip", 80, 120.5, 90, "")


def test_crm_snapshot_replaces_tables():
    crm = FakeConnection({
        sql.CRM_CUSTOMERS: [(1, "prothetic1", "Prothetic One", "RU")],
        sql.CRM_PROSTHESES: [("BP-0001", 1, "BionicHand X2", "right", date(2025, 3, 14))],
    })
    ch = FakeClickHouse()
    ch.tables["reports.crm_customers"] = [["stale"]]

    result = steps.load_crm_snapshot(crm, ch, NOW)

    assert result == {"customers": 1, "prostheses": 1}
    assert ch.tables["reports.crm_customers"] == [[1, "prothetic1", "Prothetic One", "RU", NOW]]
    assert ch.tables["reports.crm_prostheses"][0][-1] == NOW
    commands = [c[1] for c in ch.calls if c[0] == "command"]
    assert commands == ["TRUNCATE TABLE reports.crm_customers", "TRUNCATE TABLE reports.crm_prostheses"]


def test_crm_snapshot_does_not_copy_contacts():
    # В OLAP попадают только поля, нужные отчету: без email и телефона.
    assert "email" not in sql.CRM_CUSTOMERS and "phone" not in sql.CRM_CUSTOMERS
    assert "email" not in sql.CUSTOMER_COLUMNS and "phone" not in sql.CUSTOMER_COLUMNS


def test_telemetry_day_is_loaded_in_batches_for_utc_day():
    rows = [event(i) for i in range(5)]
    tel = FakeConnection({sql.TELEMETRY_EVENTS: rows})
    ch = FakeClickHouse()

    loaded = steps.load_telemetry_day(tel, ch, DAY, batch_size=2)

    assert loaded == 5
    name, _, params = tel.executed[0]
    assert name is not None, "server-side cursor expected"
    assert params == {
        "start": datetime(2026, 11, 29, tzinfo=timezone.utc),
        "end": datetime(2026, 11, 30, tzinfo=timezone.utc),
    }
    inserts = [c for c in ch.calls if c[0] == "insert"]
    assert [c[2] for c in inserts] == [2, 2, 1]
    assert all(r[-1] == DAY for r in ch.tables["reports.telemetry_events_stage"])


def test_telemetry_reload_is_idempotent():
    tel = FakeConnection({sql.TELEMETRY_EVENTS: [event(i) for i in range(3)]})
    ch = FakeClickHouse()

    steps.load_telemetry_day(tel, ch, DAY, batch_size=10)
    steps.load_telemetry_day(tel, ch, DAY, batch_size=10)

    assert len(ch.tables["reports.telemetry_events_stage"]) == 3
    drops = [c for c in ch.calls if c[1] == sql.DROP_STAGE_DAY]
    assert len(drops) == 2 and drops[0][2] == {"day": DAY}


def test_telemetry_count_mismatch_fails_task():
    tel = FakeConnection({sql.TELEMETRY_EVENTS: [event(i) for i in range(3)]})
    ch = FakeClickHouse()
    ch.stage_count_override = 2

    with pytest.raises(steps.DataCheckError):
        steps.load_telemetry_day(tel, ch, DAY, batch_size=10)


def test_mart_day_marked_as_loaded_after_build():
    ch = FakeClickHouse()
    ch.mart_rows = 5

    rows = steps.build_mart_day(ch, DAY, slow_ms=100, built_at=NOW)

    assert rows == 5
    kinds = [c[0] for c in ch.calls]
    assert kinds == ["command", "query", "insert"], "day is marked only after the mart is built"
    assert ch.calls[0][2] == {"day": DAY, "slow_ms": 100, "built_at": NOW}
    assert ch.tables["reports.mart_loaded_days"] == [[DAY, 5, NOW]]


def test_mart_query_joins_crm_and_filters_day():
    q = sql.BUILD_MART
    assert "INSERT INTO reports.user_prosthesis_daily" in q
    assert "JOIN reports.crm_prostheses" in q and "JOIN reports.crm_customers" in q
    assert "WHERE t.event_date = {day:Date}" in q
    assert "{slow_ms:UInt16}" in q
