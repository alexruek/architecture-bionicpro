from datetime import date, datetime, timezone

import pytest

from fakes import FakeClickHouse, FakeConnection
from reports_etl import sql, steps

NOW = datetime(2026, 11, 30, 1, 0, 0)
DAY = date(2026, 11, 29)


def event(i: int, serial: str = "BP-0001"):
    ts = datetime(2026, 11, 29, 0, i % 60, tzinfo=timezone.utc)
    return (i, serial, ts, "grip", 80, 120.5, 90, "")


def test_crm_replica_check_passes_when_cdc_delivered_data():
    ch = FakeClickHouse()

    assert steps.check_crm_replica(ch) == {"customers": 5, "prostheses": 6, "last_change": "2026-11-29 10:00:00.000"}


@pytest.mark.parametrize("replica", [(0, 0, None), (5, 0, None)])
def test_empty_crm_replica_fails_task(replica):
    # Пока начальный снимок CRM не дошел через CDC, витрина не собирается и сутки не отмечаются.
    ch = FakeClickHouse()
    ch.replica = replica

    with pytest.raises(steps.DataCheckError):
        steps.check_crm_replica(ch)


def test_dag_does_not_read_crm_database():
    # Массовых выгрузок из CRM нет: в SQL ETL нет таблиц CRM-источника, только реплика в ClickHouse.
    queries = [v for k, v in vars(sql).items() if k.isupper() and isinstance(v, str)]
    assert not any("FROM customers" in q or "FROM prostheses" in q for q in queries)
    assert "CRM_CUSTOMERS" not in vars(sql) and "CRM_PROSTHESES" not in vars(sql)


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

    result = steps.build_mart_day(ch, DAY, slow_ms=100, built_at=NOW)

    assert result == {"rows": 5, "unmatched_serials": []}
    kinds = [c[0] for c in ch.calls]
    assert kinds == ["command", "query", "query", "insert"], "day is marked only after the mart is built"
    assert ch.calls[0][1] == sql.BUILD_TELEMETRY_DAILY
    assert ch.calls[0][2] == {"day": DAY, "slow_ms": 100, "built_at": NOW}
    assert ch.tables["reports.mart_loaded_days"] == [[DAY, 5, NOW]]


def test_prostheses_missing_in_crm_are_reported(caplog):
    ch = FakeClickHouse()
    ch.mart_rows = 4
    ch.unmatched = ["BP-9999"]

    result = steps.build_mart_day(ch, DAY, slow_ms=100, built_at=NOW)

    assert result == {"rows": 4, "unmatched_serials": ["BP-9999"]}
    assert "BP-9999" in caplog.text


def test_telemetry_daily_query_aggregates_one_day_per_prosthesis():
    # Витрину пишет MaterializedView: DAG вставляет только агрегаты телеметрии и CRM не присоединяет.
    q = sql.BUILD_TELEMETRY_DAILY
    assert "INSERT INTO reports.telemetry_daily" in q
    assert "JOIN" not in q and "crm_" not in q
    assert "WHERE event_date = {day:Date}" in q
    assert "GROUP BY prosthesis_serial, event_date" in q
    assert "{slow_ms:UInt16}" in q
    assert "FROM reports.user_report_daily FINAL" in sql.COUNT_MART_DAY
