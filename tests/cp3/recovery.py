"""Diễn tập lỗi giữa chừng. Có dừng dịch vụ và tạm thu quyền, nên tách khỏi make test: make test-recovery."""
import json
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from common import PROFILES, compose
from harness import containers, docker_exec, wait_for
from postgres import admin_sql

import documents
from cases import STEP_UNIT, Restored, bronze_state, call_step, choose_customer, describe, fact, started_at, wait_fact
from lakehouse import DAG, check_consistent, dag_runs, lake_json, serving, task_states, wait_settled
from orchestrator import airflow


def docker(command, service):
    subprocess.run(["docker", command, containers()[service]["id"]], check=True, capture_output=True)


def wait_healthy(service):
    if not wait_for(lambda: containers()[service]["health"] == "healthy", 120, 2)[0]:
        raise RuntimeError(f"{service} chưa healthy sau 120 giây")


def pause_dag(paused):
    status, _ = airflow("PATCH", f"/dags/{DAG}", {"is_paused": paused})
    if status != 200:
        raise RuntimeError(f"Airflow trả HTTP {status} khi đổi trạng thái tạm dừng")


def stopped_between_steps(t):
    """Bronze xong thì container pipeline bị tắt đột ngột, chưa có bước nào sau đó chạy."""
    before = wait_settled()
    key, _, old = choose_customer()
    pause_dag(True)
    try:
        with Restored("crm.accounts", key, "credit_vnd") as row:
            sent = row.set(old + STEP_UNIT)
            answer, _ = wait_for(lambda: (lambda a: a if a[1]["rows"] else None)(call_step("bronze", "dien-tap")), 60, 2)
            t.check("Bronze nhận sự kiện, các bước sau chưa chạy", answer and answer[1]["pending"] and fact(key)["credit_vnd"] == old, answer and answer[1])
            docker("kill", "pipeline")
            docker("start", "pipeline")
            wait_healthy("pipeline")
            rows = bronze_state()
            again = call_step("bronze", "dien-tap")[1]
            t.check("sau khi mở lại: không đọc trùng, vẫn biết còn việc dở", (again["changed"], again["pending"]) == (False, True) and bronze_state() == rows, again)
            pause_dag(False)
            wait_fact(key, lambda r: r["credit_vnd"] == old + STEP_UNIT, sent, 240)
            after = wait_settled()
            t.check("DAG theo lịch làm nốt phần còn lại", after["gold_version"] > before["gold_version"] and rows["rows"] == rows["keys"], describe(after))
            check_consistent(t, after)
    finally:
        pause_dag(False)
    wait_settled()


def concurrent_update(t):
    """Một kết nối khác sửa dòng giữa lúc test đang chờ. Không đụng bảng CRM thật."""
    table = "public.cp3_version_" + uuid.uuid4().hex
    admin_sql("capstone", f"CREATE TABLE {table} (id text PRIMARY KEY, credit_vnd bigint, updated_at timestamptz DEFAULT now())").check_returncode()
    try:
        admin_sql("capstone", f"INSERT INTO {table} (id, credit_vnd) VALUES ('C-1', 100)").check_returncode()
        try:
            with Restored(table, "C-1", "credit_vnd") as row:
                row.set(200)
                admin_sql("capstone", f"UPDATE {table} SET credit_vnd = 300 WHERE id = 'C-1'").check_returncode()
        except RuntimeError as error:
            if "Dòng đã thay đổi" not in str(error):
                raise
        else:
            raise AssertionError("Phải từ chối hoàn nguyên khi xmin đã đổi")
        credit = admin_sql("capstone", f"SELECT credit_vnd FROM {table} WHERE id = 'C-1'").stdout.strip()
        t.check("giữ nguyên thay đổi của kết nối khác khi hoàn nguyên", credit == "300", credit)
    finally:
        admin_sql("capstone", f"DROP TABLE {table}").check_returncode()


def commit_gap(t):
    """Dùng PostgreSQL thật nhưng tách database, Kafka giả lập và Delta tạm trong container."""
    db = "cp3_gap_" + uuid.uuid4().hex
    root = Path(__file__).resolve().parents[2]
    ddl = (root / "config/postgres/sql/60-serving.sql").read_text(encoding="utf-8")
    script = Path(__file__).with_name("commit_gap.py").read_text(encoding="utf-8")
    admin_sql("postgres", f"CREATE DATABASE {db}").check_returncode()
    try:
        admin_sql(db, "CREATE SCHEMA serving; GRANT USAGE ON SCHEMA serving TO ingest;\n" + ddl +
                  "\nGRANT SELECT, INSERT, UPDATE, DELETE ON serving.account_features TO ingest;").check_returncode()
        result = docker_exec("pipeline", "python", "-", env={"PGDATABASE": db}, stdin=script)
        t.check("công bố lại đúng phiên bản sau khi PostgreSQL đã commit nhưng manifest chưa ghi",
                result.returncode == 0, result.stdout.strip() if not result.returncode else result.stderr[-500:])
    finally:
        admin_sql("postgres", f"DROP DATABASE {db}").check_returncode()


def publish_refused(t):
    """Gold đã ghi Delta nhưng PostgreSQL từ chối bước publish."""
    before, served = wait_settled(), serving()
    key, _, old = choose_customer()
    acl = lambda: admin_sql("capstone", "SELECT relacl FROM pg_class WHERE oid = 'serving.account_features'::regclass").stdout  # noqa: E731
    granted = acl()
    with Restored("crm.accounts", key, "credit_vnd") as row:
        admin_sql("capstone", "REVOKE INSERT ON serving.account_features FROM ingest")
        try:
            since = datetime.now(timezone.utc)
            sent = row.set(old + STEP_UNIT)
            red, _ = wait_for(lambda: next((r for r in dag_runs(limit=5) if r["state"] == "failed" and started_at(r) > since), None), 240, 3)
            state = task_states(red["dag_run_id"])["publish"] if red else None
            t.check("publish thử lại đủ ba lần rồi failed", state == ("failed", 3), red and f"{red['dag_run_id']}, {state}")
            t.check("người đọc vẫn thấy trọn bản cũ", lake_json("manifests/latest.json") == before and serving() == served and fact(key)["credit_vnd"] == old, describe(before))
        finally:
            admin_sql("capstone", "GRANT INSERT ON serving.account_features TO ingest")
        t.check("quyền trở lại như trước", acl() == granted)
        wait_fact(key, lambda r: r["credit_vnd"] == old + STEP_UNIT, sent, 240)
        after = wait_settled()
        t.check("lượt sau công bố nốt", after["gold_version"] > before["gold_version"], describe(after))
        check_consistent(t, after)
    wait_settled()


def scheduler_killed(t):
    """Scheduler bị tắt đột ngột khi một task đang chạy. Task mồ côi không được chặn các lượt sau."""
    wait_settled()
    key, _, old = choose_customer()
    with Restored("crm.accounts", key, "credit_vnd") as row:
        docker("pause", "pipeline")  # giữ task đầu tiên ở trạng thái running
        try:
            running, _ = wait_for(lambda: next((r for r in dag_runs(limit=3) if r["state"] == "running" and ("running", 1) in task_states(r["dag_run_id"]).values()), None), 90, 1)
            t.check("có task đang chạy khi tắt scheduler", running, running and running["dag_run_id"])
            docker("kill", "scheduler")
        finally:
            docker("unpause", "pipeline")
        sent = row.set(old + STEP_UNIT)
        docker("start", "scheduler")
        wait_healthy("scheduler")
        _, seconds = wait_fact(key, lambda r: r["credit_vnd"] == old + STEP_UNIT, sent, 480)
        t.check("DAG tự chạy tiếp trong 4 phút, không cần thao tác tay", seconds <= 240, f"thay đổi tới API sau {seconds:.0f} giây")
        latest = wait_settled()
        state = next(r["state"] for r in dag_runs(limit=25) if r["dag_run_id"] == running["dag_run_id"])
        t.check("lượt bị ngắt đã kết thúc, không kẹt ở running", state in ("success", "failed"), f"{running['dag_run_id']} {state}")
        check_consistent(t, latest)
    wait_settled()


def embedding_down(t):
    """LiteLLM ngừng trong lúc có tài liệu mới."""
    if "agents" not in PROFILES:
        t.skip("LiteLLM ngừng khi lập chỉ mục", "không bật profile agents")
        return
    if documents.TEMPORARY.exists():
        raise RuntimeError(f"{documents.TEMPORARY.name} đã có sẵn, không ghi đè")
    documents.run_dag()
    before = documents.points()
    try:
        documents.TEMPORARY.write_text(json.dumps({"id": "DOC-OPS-99", "title": "Tài liệu thử phục hồi", "category": "ops", "min_role": "viewer", "content": "Nội dung thử."}, ensure_ascii=False), encoding="utf-8")
        compose("stop", "litellm", capture_output=True)
        try:
            run_id, state, tasks = documents.run_dag()
            tries = task_states(run_id, documents.DAG)["docs_embed"]
            t.check("docs_embed thử lại rồi failed, chỉ mục cũ giữ nguyên", state == "failed" and tries == ("failed", 3) and documents.points() == before, f"{run_id}, {tries}")
        finally:
            docker("start", "litellm")
            wait_healthy("litellm")
        run_id, state, _ = documents.run_dag()
        t.check("LiteLLM chạy lại: lượt sau nhúng nốt tài liệu còn thiếu", state == "success" and len(documents.points()) == len(before) + 1, run_id)
    finally:
        documents.TEMPORARY.unlink(missing_ok=True)
        documents.run_dag()
    t.check("xóa tài liệu thử, chỉ mục như ban đầu", documents.points() == before, f"{len(before)} điểm")


GROUPS = [
    ("Pipeline bị tắt giữa Bronze và Silver", stopped_between_steps),
    ("Dòng nguồn bị sửa đồng thời", concurrent_update),
    ("Dừng sau commit của PostgreSQL", commit_gap),
    ("PostgreSQL từ chối bước publish", publish_refused),
    ("Scheduler bị tắt khi task đang chạy", scheduler_killed),
    ("LiteLLM ngừng khi lập chỉ mục", embedding_down),
]
