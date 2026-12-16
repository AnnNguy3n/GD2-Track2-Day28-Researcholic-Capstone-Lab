"""DAG nghiệp vụ, chạy mỗi phút: cdc_to_bronze -> bronze_to_silver -> contract_check -> silver_to_gold -> publish."""
from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator, ShortCircuitOperator

from day28_client import DEFAULT_ARGS, call_step, has_work

with DAG(
    dag_id="business_lakehouse",
    description="CRM/ERP từ Kafka tới Gold và serving.account_features",
    schedule=timedelta(minutes=1),
    start_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(minutes=20),
    default_args=DEFAULT_ARGS,
    tags=["day28", "cp3"],
) as dag:
    previous = ShortCircuitOperator(task_id="cdc_to_bronze", python_callable=has_work, op_args=["bronze"])
    for task_id, step in (("bronze_to_silver", "silver"), ("contract_check", "contract"), ("silver_to_gold", "gold"), ("publish", "publish")):
        task = PythonOperator(task_id=task_id, python_callable=call_step, op_args=[step], do_xcom_push=False)
        previous >> task
        previous = task
