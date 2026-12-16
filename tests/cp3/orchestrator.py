"""Phần An: Airflow và tài khoản MinIO của pipeline. Chạy riêng được: python tests/cp3/orchestrator.py (cần profile core và data)."""
import base64
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cp1"))
from harness import SECRETS, Suite, containers, docker_exec, http  # noqa: E402
from platform_core import GIB, verify_services, verify_usage  # noqa: E402
from postgres import admin_sql  # noqa: E402

AIRFLOW = "http://127.0.0.1:28102"
IMAGE = "apache/airflow:2.11.1-python3.11"
LOGS = "/opt/airflow/logs"
EXPECTED = {
    "airflow": (IMAGE, int(1.8 * GIB), {"28102": "8080"}, {"core-net"}),
    "scheduler": (IMAGE, int(1.8 * GIB), {}, {"core-net"}),
}


def airflow(method, path, body=None, password=None):
    """Gọi REST API của Airflow bằng tài khoản admin. Trả (mã HTTP, JSON hoặc chuỗi)."""
    token = base64.b64encode(f"admin:{password or SECRETS['AIRFLOW_ADMIN_PASSWORD']}".encode()).decode()
    status, _, text = http(method, f"{AIRFLOW}/api/v1{path}", body, {"Authorization": f"Basic {token}"}, timeout=30)
    try:
        return status, json.loads(text) if text else {}
    except ValueError:
        return status, text


def environment_names(service):
    """Chỉ lấy TÊN biến môi trường của container."""
    output = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", containers()[service]["id"]],
                            capture_output=True, text=True, check=True).stdout
    return {line.split("=", 1)[0] for line in output.splitlines() if line}


def verify(t):
    found = containers()
    verify_services(t, found, EXPECTED, {"airflow": LOGS, "scheduler": LOGS})
    verify_usage(t, found, EXPECTED)
    for name in ("airflow-init", "minio-init"):
        info = found.get(name)
        t.check(f"{name} thoát mã 0", info and info["status"] == "exited" and info["exit"] == 0, info and f"{info['status']}, mã {info['exit']}")

    status, _, body = http("GET", f"{AIRFLOW}/health")
    health = json.loads(body) if status == 200 else {}
    t.check("Airflow nối được metadata", health.get("metadatabase", {}).get("status") == "healthy", f"HTTP {status}")
    beat = health.get("scheduler", {}).get("latest_scheduler_heartbeat")
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(beat)).total_seconds() if beat else None
    t.check("scheduler còn gửi heartbeat", health.get("scheduler", {}).get("status") == "healthy" and age < 60, beat and f"{age:.0f} giây trước")

    for label, password, accepted in (("mật khẩu sai", "sai-mat-khau", False), ("mật khẩu trong .env", None, True)):
        status, _ = airflow("GET", "/dags", password=password)
        t.check(f"REST API, {label}", status == 200 if accepted else status in (401, 403), f"HTTP {status}")
    status = http("GET", f"{AIRFLOW}/api/v1/dags")[0]
    t.check("REST API từ chối khi không đăng nhập", status in (401, 403), f"HTTP {status}")
    status, body = airflow("GET", "/importErrors")
    t.check("không có lỗi import DAG", status == 200 and body["total_entries"] == 0, f"HTTP {status}, {body}"[:300])

    row = admin_sql("airflow", "SELECT count(*), count(*) FILTER (WHERE tableowner = 'airflow') FROM pg_tables WHERE schemaname = 'public'").stdout.strip()
    total, owned = row.split("|")
    t.check("metadata nằm trong Postgres, bảng thuộc role airflow", int(total) > 30 and total == owned, f"{total} bảng")
    users = admin_sql("airflow", "SELECT username || ':' || r.name FROM ab_user u JOIN ab_user_role ur ON ur.user_id = u.id JOIN ab_role r ON r.id = ur.role_id").stdout.split()
    t.check("đúng một tài khoản, có role Admin", users == ["admin:Admin"], " ".join(users))
    settings = docker_exec("scheduler", "bash", "-c", 'echo "$AIRFLOW__CORE__EXECUTOR $AIRFLOW__CORE__PARALLELISM"').stdout.strip()
    t.check("scheduler chạy LocalExecutor, 4 tiến trình", settings == "LocalExecutor 4", settings)
    t.check("chỉ scheduler giữ PIPELINE_TOKEN", "PIPELINE_TOKEN" in environment_names("scheduler") and "PIPELINE_TOKEN" not in environment_names("airflow"))
    verify_lake_account(t)


def verify_lake_account(t):
    """Tài khoản day28-pipeline đọc ghi được lake và không vào được hai bucket còn lại. Tệp thử được xóa ngay."""
    script = 'export MC_HOST_me="http://day28-pipeline:$LAKE@127.0.0.1:9000"; '
    run = lambda command: docker_exec("minio", "sh", "-c", script + command, env={"LAKE": SECRETS["LAKE_SECRET_KEY"]}, stdin="thử")  # noqa: E731
    wrote = run("mc --quiet pipe me/lake/cp3-probe && mc cat me/lake/cp3-probe && mc --quiet rm me/lake/cp3-probe")
    t.check("day28-pipeline đọc ghi được bucket lake", wrote.returncode == 0 and "thử" in wrote.stdout, wrote.stderr.strip()[:120])
    for bucket in ("artifacts", "langfuse"):
        denied = run(f"mc --quiet pipe me/{bucket}/cp3-probe")
        t.check(f"day28-pipeline không ghi được bucket {bucket}", denied.returncode != 0 and "Insufficient permissions" in denied.stderr, denied.stderr.strip()[-100:])
    denied = run("mc admin info me")
    t.check("day28-pipeline không có quyền quản trị MinIO", denied.returncode != 0)


if __name__ == "__main__":
    suite = Suite()
    suite.run("Airflow và tài khoản lake", verify)
    suite.finish()
