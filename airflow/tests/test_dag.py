"""Структура DAG. Нужен установленный Apache Airflow (Python 3.12), без него тест пропускается."""

import tomllib
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("airflow")

ROOT = Path(__file__).resolve().parents[2]
DAGS = ROOT / "airflow" / "dags"
DEFAULTS = tomllib.loads((ROOT / "config" / "defaults.toml").read_text(encoding="utf-8"))["airflow"]


@pytest.fixture(scope="module")
def dag():
    defaults = DEFAULTS
    mp = pytest.MonkeyPatch()
    mp.setenv("REPORTS_ETL_SCHEDULE", defaults["schedule"])
    mp.setenv("REPORTS_ETL_START_DATE", defaults["start_date"])
    from airflow.models import DagBag

    bag = DagBag(dag_folder=str(DAGS), include_examples=False)
    mp.undo()
    assert bag.import_errors == {}
    return bag.get_dag(defaults["dag_id"])


def test_schedule_and_catchup(dag):
    assert dag.schedule_interval == timedelta(days=1) or dag.schedule_interval == "@daily"
    assert dag.catchup is True
    assert dag.max_active_runs == 1
    assert dag.start_date.date().isoformat() == DEFAULTS["start_date"]


def test_tasks_order(dag):
    build = dag.get_task("build_mart")
    assert build.upstream_task_ids == {"check_crm_replica", "load_telemetry"}
    assert dag.get_task("check_crm_replica").downstream_task_ids == {"build_mart"}


def test_days_processed_in_order(dag):
    for t in dag.tasks:
        assert t.depends_on_past is True
        assert t.retries == (20 if t.task_id == "check_crm_replica" else 2)
