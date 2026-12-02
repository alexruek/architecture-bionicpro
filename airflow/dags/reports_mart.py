"""DAG reports_mart: витрина отчетов о работе протезов.

Раз в сутки загружает в ClickHouse события телеметрии за прошедшие сутки,
агрегирует их по протезам и тем самым запускает MaterializedView витрины
reports.user_report_daily, который присоединяет данные CRM. CRM DAG не читает:
ее изменения приходят в ClickHouse через CDC (Debezium, Kafka, KafkaEngine).
Сутки считаются обработанными после записи в reports.mart_loaded_days,
reports-api отдает отчеты только за такие сутки.

Параметры приходят из переменных окружения контейнера Airflow, подключения -
из переменных AIRFLOW_CONN_*.
"""

import os
from datetime import date, datetime, timedelta, timezone

import clickhouse_connect
import pendulum
from airflow import DAG
from airflow.decorators import task
from airflow.hooks.base import BaseHook
from airflow.providers.postgres.hooks.postgres import PostgresHook

from reports_etl import steps

DAG_ID = "reports_mart"
TELEMETRY_CONN_ID = "telemetry_db"
CLICKHOUSE_CONN_ID = "clickhouse_reports"
CRM_REPLICA_RETRIES = 20


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"environment variable {name} is not set")
    return value


def clickhouse_client():
    conn = BaseHook.get_connection(CLICKHOUSE_CONN_ID)
    return clickhouse_connect.get_client(
        host=conn.host, port=conn.port, username=conn.login, password=conn.password,
        database=conn.schema,
    )


def processed_day(data_interval_start) -> date:
    # Запуск за интервал [D 00:00, D+1 00:00) UTC обрабатывает сутки D.
    day = data_interval_start.in_timezone("UTC")
    return date(day.year, day.month, day.day)


def utc_now() -> datetime:
    # Время с явной зоной UTC: clickhouse-connect не сдвигает его на часовой пояс контейнера.
    return datetime.now(timezone.utc)


with DAG(
    dag_id=DAG_ID,
    description="Телеметрия и реплика CRM в витрину отчетов ClickHouse",
    schedule=_env("REPORTS_ETL_SCHEDULE"),
    start_date=pendulum.parse(_env("REPORTS_ETL_START_DATE"), tz="UTC"),
    catchup=True,
    max_active_runs=1,
    is_paused_upon_creation=False,
    default_args={
        "owner": "data",
        # Сутки обрабатываются по порядку: без пропусков в mart_loaded_days.
        "depends_on_past": True,
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
    },
    tags=["reports", "clickhouse"],
) as dag:

    # После запуска стенда начальный снимок CRM доходит до ClickHouse не сразу:
    # проверка повторяется дольше остальных задач, чтобы первый запуск DAG не падал.
    @task(retries=CRM_REPLICA_RETRIES, retry_delay=timedelta(seconds=30))
    def check_crm_replica() -> dict:
        return steps.check_crm_replica(clickhouse_client())

    @task
    def load_telemetry(data_interval_start=None) -> int:
        telemetry = PostgresHook(postgres_conn_id=TELEMETRY_CONN_ID).get_conn()
        try:
            return steps.load_telemetry_day(
                telemetry, clickhouse_client(), processed_day(data_interval_start),
                batch_size=int(_env("REPORTS_ETL_BATCH_SIZE")),
            )
        finally:
            telemetry.close()

    @task
    def build_mart(data_interval_start=None) -> dict:
        return steps.build_mart_day(
            clickhouse_client(), processed_day(data_interval_start),
            slow_ms=int(_env("REPORTS_SLOW_RESPONSE_MS")),
            built_at=utc_now(),
        )

    [check_crm_replica(), load_telemetry()] >> build_mart()
