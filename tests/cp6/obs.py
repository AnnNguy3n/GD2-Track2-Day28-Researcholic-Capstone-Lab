"""Phần dùng chung của CP6: đọc Prometheus, Grafana, Langfuse và gửi câu hỏi có kịch bản khi hệ đang chạy với mô hình mô phỏng."""
import base64
import datetime
import json
import math
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "cp5"))
import base as cp5  # noqa: E402, thêm đường dẫn tới cp1 đến cp4
from base import Person, agent_sql, forget, rows, value  # noqa: E402,F401
from harness import SECRETS, containers, docker_exec, http, unique, wait_for  # noqa: E402,F401

PROMETHEUS, GRAFANA, LANGFUSE = "http://127.0.0.1:28106", "http://127.0.0.1:28105", "http://127.0.0.1:28109"
TARGETS = {"agent-api", "litellm", "mcp-data", "mcp-actions", "mcp-knowledge", "pipeline", "research-agent", "sandbox-runner", "qdrant", "prometheus"}
ALERTS = {"AvailabilityLow", "LatencyHigh", "PipelineStalled", "PipelineErrors", "ScrapeDown"}
RECORDS = {"day28:chats_1h", "day28:availability_1h", "day28:latency_p95_5m"}
SIMULATED = "openai/mo-phong"  # đặt ở tests/cp6/compose.simulated.yaml
LOCAL_TZ = datetime.datetime.now().astimezone().tzinfo


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


GRAFANA_ADMIN = basic("admin", SECRETS.get("GRAFANA_ADMIN_PASSWORD", ""))
LANGFUSE_KEYS = basic(SECRETS.get("LANGFUSE_PUBLIC_KEY", ""), SECRETS.get("LANGFUSE_SECRET_KEY", ""))


def prometheus(path, **query):
    status, _, text = http("GET", f"{PROMETHEUS}/api/v1/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else ""))
    if status != 200:
        raise RuntimeError(f"Prometheus /{path}: HTTP {status}, {text[:200]}")
    return json.loads(text)["data"]


def query(expression, **options):
    """[(nhãn, giá trị)] tại thời điểm hiện tại."""
    return [(item["metric"], float(item["value"][1])) for item in prometheus("query", query=expression, **options)["result"]]


def scalar(expression):
    found = query(expression)
    return found[0][1] if found else None


def langfuse(path, **parameters):
    status, _, text = http("GET", f"{LANGFUSE}/api/public/{path}" + (f"?{urllib.parse.urlencode(parameters)}" if parameters else ""), headers=LANGFUSE_KEYS, timeout=30)
    if status != 200:
        raise RuntimeError(f"Langfuse /{path}: HTTP {status}")
    return json.loads(text)


def traces(session):
    """Các trace của một hội thoại, kèm quan sát bên trong, theo thứ tự thời gian."""
    listed = langfuse("traces", sessionId=session, limit=100)["data"]
    full = [langfuse(f"traces/{item['id']}") for item in listed]
    for item in full:
        item["observations"].sort(key=lambda o: o["startTime"])
    return sorted(full, key=lambda item: item["timestamp"])


def clickhouse(sql):
    result = docker_exec("clickhouse", "sh", "-c", 'clickhouse-client --user langfuse --password "$CLICKHOUSE_PASSWORD" --query "$0"', sql)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:200])
    return result.stdout.strip()


def simulated():
    """Hệ đang chạy có dùng mô hình mô phỏng không. Chỉ đọc tên mô hình, không đọc khóa."""
    result = docker_exec("litellm", "printenv", "LLM_MODEL")
    return result.stdout.strip() == SIMULATED


def script(message, *steps):
    """Nạp quyết định của "mô hình" cho một câu hỏi rồi trả lại chính câu đó. Chỉ chạy được khi có llm-stub."""
    code = "import sys, urllib.request as u; u.urlopen(u.Request('http://llm-stub:9000/script', sys.stdin.buffer.read(), method='POST'), timeout=10)"
    docker_exec("agent-api", "python", "-c", code, stdin=json.dumps({message: list(steps)}, ensure_ascii=False)).check_returncode()
    return message


def use(*calls):
    return {"tools": [list(call) for call in calls]}


def panels():
    status, _, text = http("GET", f"{GRAFANA}/api/dashboards/uid/day28-overview", headers=GRAFANA_ADMIN)
    if status != 200:
        raise RuntimeError(f"dashboard day28-overview: HTTP {status}")
    return [panel for panel in json.loads(text)["dashboard"]["panels"] if panel["type"] != "row"]


def panel_values(panel, minutes=60):
    """Chạy mọi truy vấn của panel qua datasource của Grafana, đúng đường mà giao diện dùng. Trả ({tên chuỗi: các giá trị}, [lỗi])."""
    queries = [{"refId": t["refId"], "expr": t["expr"], "datasource": t["datasource"], "instant": t["instant"], "range": t["range"], "legendFormat": t["legendFormat"],
                "intervalMs": 15000, "maxDataPoints": 400} for t in panel["targets"]]
    status, _, text = http("POST", f"{GRAFANA}/api/ds/query", {"queries": queries, "from": f"now-{minutes}m", "to": "now"}, GRAFANA_ADMIN, 30)
    found, errors = {}, [] if status in (200, 207) else [f"HTTP {status}"]
    if status not in (200, 207):
        return found, errors
    results = json.loads(text).get("results", {})
    for ref in {q["refId"] for q in queries} - results.keys():
        errors.append(f"{ref}: thiếu phản hồi")
    for ref, answer in results.items():
        if answer.get("status", 200) != 200:
            errors.append(f"{ref}: HTTP {answer['status']}")
        if answer.get("error"):
            errors.append(f"{ref}: {answer['error']}")
        for frame in answer.get("frames", []):
            for field, column in zip(frame["schema"]["fields"], frame["data"]["values"]):
                if field["type"] == "number":
                    name = (field.get("config") or {}).get("displayNameFromDS") or frame["schema"].get("name") or ref
                    found.setdefault(name, []).extend(v for v in column if v is not None)
    return found, errors


def finite(values):
    return [v for v in values if type(v) in (int, float) and math.isfinite(v)]


def local(moment=None):
    moment = time.time() if moment is None else moment
    return datetime.datetime.fromtimestamp(moment, LOCAL_TZ).strftime("%H:%M:%S")


def logs(service, since="30m"):
    result = subprocess.run(["docker", "logs", "--since", since, containers()[service]["id"]], capture_output=True, text=True)
    return result.stdout + result.stderr
