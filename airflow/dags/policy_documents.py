"""DAG tài liệu, chạy mỗi 10 phút: docs_bronze -> docs_silver -> docs_contract -> docs_embed.

Bước embed cần LiteLLM và vLLM của profile agents. Khi hệ chạy không có profile này, scripts/common.py đặt
DAY28_DOCS_ENABLED=false và DAG không có lịch. Bật lại đủ profile thì lịch tự trở lại, không cần thao tác trên giao diện.
"""
import os
from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator, ShortCircuitOperator

from day28_client import DEFAULT_ARGS, call_step, has_work

with DAG(
    dag_id="policy_documents",
    description="Tài liệu chính sách từ data/documents tới collection docs trong Qdrant",
    schedule=timedelta(minutes=10) if os.environ.get("DAY28_DOCS_ENABLED") == "true" else None,
    start_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(minutes=20),
    default_args=DEFAULT_ARGS,
    tags=["day28", "cp3"],
) as dag:
    previous = ShortCircuitOperator(task_id="docs_bronze", python_callable=has_work, op_args=["docs_bronze"])
    for step in ("docs_silver", "docs_contract", "docs_embed"):
        task = PythonOperator(task_id=step, python_callable=call_step, op_args=[step], do_xcom_push=False)
        previous >> task
        previous = task
