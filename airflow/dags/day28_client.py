"""Gọi một bước của pipeline qua HTTP. Hai DAG của nhóm dùng chung tệp này.

Airflow chỉ điều phối: dữ liệu nghiệp vụ không đi qua task hay XCom. Mỗi bước chạy lại được nên thử lại là an toàn.
Quy ước mã trả về:
    2xx                       xong
    422, 409 và 4xx khác      dữ liệu hoặc điều kiện không đạt, fail ngay, không thử lại
    5xx và lỗi kết nối        lỗi tạm thời, thử lại theo retries của task
"""
import logging
import os
from datetime import timedelta

import requests
from airflow.exceptions import AirflowException, AirflowFailException

log = logging.getLogger("airflow.task")
CONNECT_SECONDS, READ_SECONDS = 5, 150

DEFAULT_ARGS = {
    "owner": "researcholic",
    "retries": 2,
    "retry_delay": timedelta(seconds=10),
    "execution_timeout": timedelta(minutes=4),
}


def call_step(step, run_id):
    """Trả JSON của bước. Airflow tự truyền run_id từ context của task. Không ghi token hay header vào log."""
    try:
        response = requests.post(f"{os.environ['PIPELINE_URL']}/steps/{step}", json={"airflow_run_id": run_id},
                                 headers={"Authorization": f"Bearer {os.environ['PIPELINE_TOKEN']}"}, timeout=(CONNECT_SECONDS, READ_SECONDS))
    except requests.RequestException as error:
        raise AirflowException(f"bước {step}: không gọi được pipeline ({type(error).__name__})") from None
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.ok:
        log.info("bước %s: %s", step, body)
        return body
    message = f"bước {step}: HTTP {response.status_code}, {body.get('message') or body.get('detail')}"
    if response.status_code >= 500:
        raise AirflowException(message)
    for failure in body.get("failed", []):
        log.error("%s / %s: %s dòng vi phạm. %s", failure["dataset"], failure["check"], failure["violations"], failure["description"])
    if body.get("report"):
        log.error("báo cáo s3://lake/%s, quarantine s3://lake/%s", body["report"], body.get("quarantine"))
    raise AirflowFailException(message)


def has_work(step, run_id):
    """Điều kiện của ShortCircuit: có dữ liệu mới, hoặc còn dữ liệu lượt trước chưa đi hết các bước."""
    body = call_step(step, run_id)
    return (body["changed"] or body["pending"]) and body.get("caught_up", True)
