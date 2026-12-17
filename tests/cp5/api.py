"""Kiểm chỉ đọc phần hội thoại của agent-api chính. Không gọi mô hình và không tạo hội thoại nào."""
import json

from base import Person, agent_sql, containers, cp4, docker_exec, runner, SECRETS


def endpoints(t):
    analyst, viewer = Person("analyst", "cp5-verify"), Person("viewer", "cp5-verify")
    body = {"thread_id": "khong-co", "approve": True}
    for label, got, wanted in (
            ("/chat không có token", cp4.api("POST", "/chat", {"message": "x"})[0], 401), ("/chat/resume không có token", cp4.api("POST", "/chat/resume", body)[0], 401), ("/threads không có token", cp4.api("GET", "/threads/x")[0], 401),
            ("/chat thiếu message", analyst.call("POST", "/chat", {})[0], 422), ("/chat thread_id chứa dấu hai chấm", analyst.chat("x", "a:b")[0], 422), ("/chat bằng vai trò research", Person("research", "cp5-verify").chat("x")[0], 403),
            ("/chat/resume bằng viewer", viewer.resume("khong-co")[0], 403), ("/chat/resume hội thoại không tồn tại", analyst.resume("khong-co")[0], 404), ("/chat/resume gửi kèm số tiền", analyst.resume("khong-co", requested_vnd=1)[0], 422),
            ("/threads hội thoại không tồn tại", analyst.thread("khong-co")[0], 404)):
        t.check(f"{label}: HTTP {wanted}", got == wanted, f"HTTP {got}")


def memory(t):
    tables = agent_sql("SELECT string_agg(tablename || ' ' || tableowner, ', ' ORDER BY tablename) FROM pg_tables WHERE schemaname = 'public'")
    t.check("bảng checkpoint nằm trong database agent, thuộc agent_state", all(f"{name} agent_state" in tables for name in ("checkpoints", "checkpoint_blobs", "checkpoint_writes")), tables)
    script = "import psycopg\ntry: psycopg.connect(dbname='capstone', connect_timeout=5); print('vào được')\nexcept psycopg.OperationalError as e: print('permission denied' in str(e))"
    t.check("tài khoản của agent-api không vào được database capstone", docker_exec("agent-api", "python", "-c", script).stdout.strip() == "True")
    result = docker_exec("agent-api", "python", "-m", "pip", "check")
    t.check("pip check trong image sạch", result.returncode == 0, result.stdout.strip())


def metrics(t):
    page = cp4.scrape(28101)
    names = ['day28_agent_chats_total{outcome="done"}', 'day28_agent_chats_total{outcome="error"}', "day28_agent_chat_seconds_count", 'day28_agent_chat_seconds_bucket{le="20.0"}', 'day28_agent_tool_denied_total{role="viewer",tool="create_credit_request"}']
    t.check("agent-api có đủ metric chat, thời gian, từ chối", all(name in page for name in names), [name for name in names if name not in page])
    status, text = runner("GET", "/metrics", token=SECRETS["METRICS_TOKEN"])
    t.check("sandbox-runner có day28_sandbox_runs_total đủ ba kết quả", status == 200 and all(f'day28_sandbox_runs_total{{outcome="{name}"}}' in cp4.samples(text) for name in ("ok", "error", "timeout")))
    t.check("sandbox-runner /metrics cần token", runner("GET", "/metrics")[0] == 401)
    t.check("agent-api không khởi động lại ngoài ý muốn", containers()["agent-api"]["restarts"] == 0, json.dumps(containers()["agent-api"]["restarts"]))
