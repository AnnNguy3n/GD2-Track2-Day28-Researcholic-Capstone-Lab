"""Các kiểm tra chỉ đọc của CP6."""
import json
import re
import subprocess

from obs import (ALERTS, GRAFANA, GRAFANA_ADMIN, LANGFUSE, PROMETHEUS, RECORDS, SECRETS, TARGETS, basic, clickhouse, containers, docker_exec, finite, http, langfuse,
                  panel_values, panels, prometheus, query, scalar, wait_for)
from platform_core import GIB, verify_services, verify_usage

MIB = 2**20
OBS, CORE = "obs-net", "core-net"
# image, RAM, cổng host -> cổng container, mạng
EXPECTED = {
    "prometheus": ("prom/prometheus:v3.5.0", 512 * MIB, {"28106": "9090"}, {OBS, CORE, "agents-net", "sandbox-net"}),
    "grafana": ("grafana/grafana:12.1.1", 512 * MIB, {"28105": "3000"}, {OBS}),
    "clickhouse": ("clickhouse/clickhouse-server:25.8.33.6-alpine", 3 * GIB, {}, {OBS}),
    "redis": ("redis:7.2.11-alpine", 256 * MIB, {}, {OBS}),
    "langfuse-web": ("langfuse/langfuse:3.227.1", 3 * GIB, {"28109": "3000"}, {OBS, CORE}),
    "langfuse-worker": ("langfuse/langfuse-worker:3.227.1", int(1.5 * GIB), {}, {OBS, CORE}),
}
VOLUMES = {"prometheus": "/prometheus", "grafana": "/var/lib/grafana", "clickhouse": "/var/lib/clickhouse", "redis": "/data"}
LANGFUSE_BOTH = {"LANGFUSE_SALT", "LANGFUSE_ENCRYPTION_KEY", "CLICKHOUSE_PASSWORD", "REDIS_PASSWORD", "LANGFUSE_S3_SECRET_KEY"}
# Bí mật mỗi dịch vụ được giữ, theo tên trong .env. Thừa một tên cũng là lỗi. Prometheus đọc METRICS_TOKEN từ tệp.
HOLDS = {
    "prometheus": set(), "grafana": {"GRAFANA_ADMIN_PASSWORD"}, "clickhouse": {"CLICKHOUSE_PASSWORD"}, "redis": {"REDIS_PASSWORD"},
    "langfuse-web": LANGFUSE_BOTH | {"LANGFUSE_NEXTAUTH_SECRET", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_ADMIN_PASSWORD"}, "langfuse-worker": LANGFUSE_BOTH,
}
# Một metric riêng của mỗi dịch vụ. up chỉ cho biết trang đã tải được, không cho biết nội dung có đúng hay không.
SAMPLES = {
    "agent-api": "day28_agent_chats_total", "litellm": "litellm_accounting_pending", "mcp-data": "day28_mcp_tool_calls_total", "mcp-actions": "day28_mcp_tool_calls_total",
    "mcp-knowledge": "day28_mcp_tool_calls_total", "pipeline": "day28_pipeline_steps_total", "research-agent": "day28_a2a_tasks_total", "sandbox-runner": "day28_sandbox_runs_total",
    "qdrant": "collections_total", "prometheus": "prometheus_build_info",
}


def held(info):
    """TÊN trong .env của các bí mật nằm trong môi trường container, không trả giá trị."""
    lines = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .Config.Env}}", info["id"]], capture_output=True, text=True, check=True).stdout)
    values = {line.split("=", 1)[1] for line in lines}
    return {name for name, secret in SECRETS.items() if len(secret) >= 16 and secret in values}


def services(t):
    found = containers()
    verify_services(t, found, EXPECTED, VOLUMES)
    verify_usage(t, found, EXPECTED)
    for name, wanted in HOLDS.items():
        names = held(found[name])
        t.check(f"{name} chỉ giữ đúng bí mật nó cần", names == wanted, ", ".join(sorted(names)) or "không có biến nào")
    sockets = [name for name, info in found.items() if any(m["Destination"] == "/var/run/docker.sock" for m in info["mounts"])]
    t.check("không dịch vụ quan sát nào nhận Docker socket", not set(sockets) & set(EXPECTED), ", ".join(sockets))


def targets(t):
    found = prometheus("targets", state="active")["activeTargets"]
    names = [item["labels"]["job"] for item in found]
    t.check("đúng 10 target, đúng tên, không trùng", len(names) == 10 and set(names) == TARGETS and len({item["scrapeUrl"] for item in found}) == 10, ", ".join(sorted(names)))
    running = {name for name, info in containers().items() if info["status"] == "running"}
    for item in sorted(found, key=lambda i: i["labels"]["job"]):
        job = item["labels"]["job"]
        if job not in running:
            t.skip(f"target {job}", "dịch vụ không nằm trong profile đang bật")
            continue
        metric = SAMPLES[job]
        count = scalar(f'count({metric}{{job="{job}"}})')
        t.check(f"target {job} up và có metric của chính nó", item["health"] == "up" and count, f"{item['scrapeUrl']}, {metric}: {count or 0:.0f} chuỗi, đọc mất {item['lastScrapeDuration'] * 1000:.0f} ms {item['lastError']}")
    interval = {item["scrapeInterval"] for item in found}
    t.check("đọc mỗi 10 giây", interval == {"10s"}, interval)
    text = json.dumps(prometheus("status/config")) + json.dumps(found)
    t.check("cấu hình Prometheus trả qua API không có giá trị bí mật", not any(v in text for v in SECRETS.values() if len(v) >= 16))
    token = {"Authorization": f"Bearer {SECRETS['METRICS_TOKEN']}"}
    status = http("POST", "http://127.0.0.1:28116/steps/bronze", {}, token)[0]
    t.check("METRICS_TOKEN không gọi được bước của pipeline", status == 401, f"HTTP {status}")
    codes = [http("GET", "http://127.0.0.1:28116/metrics", headers=h)[0] for h in ({}, {"Authorization": "Bearer sai"}, token)]
    t.check("pipeline /metrics: thiếu token và sai token 401, đúng token 200", codes == [401, 401, 200], codes)
    if "agent-api" in running:
        codes = [http(method, "http://127.0.0.1:28101" + path, body, token)[0] for method, path, body in (("POST", "/chat", {"message": "x"}), ("POST", "/tools/call", {"tool": "read_crm"}), ("GET", "/metrics", None))]
        t.check("METRICS_TOKEN chỉ mở được /metrics của agent-api", codes == [401, 401, 200], codes)
    status = http("POST", f"{PROMETHEUS}/api/v1/admin/tsdb/delete_series?match[]=up")[0]
    t.check("API quản trị của Prometheus đang tắt", status != 204, f"HTTP {status}")


def rules(t):
    found = [rule for group in prometheus("rules")["groups"] for rule in group["rules"]]
    for kind, wanted in (("alerting", ALERTS), ("recording", RECORDS)):
        names = [rule["name"] for rule in found if rule["type"] == kind]
        t.check(f"nạp đủ luật {kind}", sorted(names) == sorted(wanted), ", ".join(names))
    broken = [f"{rule['name']}: {rule.get('lastError')}" for rule in found if rule["health"] != "ok"]
    t.check("mọi luật được tính và không lỗi", found and not broken, "; ".join(broken) or f"lần tính gần nhất {max(rule['lastEvaluation'] for rule in found)[:19]}")
    stalled = next(rule for rule in found if rule["name"] == "PipelineStalled")
    t.check("PipelineStalled không chờ thêm ngoài cửa sổ 15 phút", stalled["duration"] == 0 and "[15m]" in stalled["query"])
    firing = sorted(f"{rule['name']} {rule['state']}" for rule in found if rule["type"] == "alerting" and rule["state"] != "inactive")
    print(f"  (cảnh báo đang bật: {', '.join(firing) or 'không có'})")
    for name in ("availability_1h", "latency_p95_5m"):
        value = scalar(f"day28:{name}")
        print(f"  (day28:{name} = {'chưa có lượt chat trong cửa sổ' if value is None else round(value, 4)})")


def grafana(t):
    t.check("Grafana đòi đăng nhập", http("GET", f"{GRAFANA}/api/search")[0] == 401 and http("GET", f"{GRAFANA}/api/search", headers=basic("admin", "admin"))[0] == 401)
    source = json.loads(http("GET", f"{GRAFANA}/api/datasources/uid/day28-prometheus", headers=GRAFANA_ADMIN)[2])
    health = http("GET", f"{GRAFANA}/api/datasources/uid/day28-prometheus/health", headers=GRAFANA_ADMIN)
    t.check("datasource nạp từ tệp, UID cố định, gọi được Prometheus", source.get("readOnly") and source.get("isDefault") and health[0] == 200, source.get("url"))
    board = json.loads(http("GET", f"{GRAFANA}/api/dashboards/uid/day28-overview", headers=GRAFANA_ADMIN)[2])
    t.check("dashboard nạp từ tệp, UID cố định", board["meta"]["provisioned"] and board["dashboard"]["uid"] == "day28-overview", board["dashboard"]["title"])
    found = panels()
    t.check("ít nhất 12 panel, panel nào cũng có đơn vị và chú thích", len(found) >= 12 and all(p.get("description") and p["fieldConfig"]["defaults"].get("unit") for p in found), f"{len(found)} panel")
    filled, broken = [], []
    for panel in found:
        values, errors = panel_values(panel)
        broken += [f"{panel['title']}: {error}" for error in errors]
        if any(finite(v) for v in values.values()):
            filled.append(panel["title"])
    t.check("mọi truy vấn của dashboard chạy được qua datasource", not broken, "; ".join(broken)[:400])
    empty = [p["title"] for p in found if p["title"] not in filled]
    print(f"  (panel có dữ liệu lúc này: {len(filled)}/{len(found)}{'; chưa có: ' + ', '.join(empty) if empty else ''})")


def langfuse_stack(t):
    status, _, text = http("GET", f"{LANGFUSE}/api/public/health?failIfDatabaseUnavailable=true")
    t.check("Langfuse web sẵn sàng và nối được Postgres", status == 200, json.loads(text).get("version") if status == 200 else f"HTTP {status}")
    t.check("project và cặp khóa được tạo tự động", [p["name"] for p in langfuse("projects")["data"]] == ["vin-day28"])
    codes = [http("GET", f"{LANGFUSE}/api/public/traces", headers=h)[0] for h in ({}, basic("pk-lf-sai", "sk-lf-sai"))]
    t.check("API Langfuse đòi khóa", codes == [401, 401], codes)
    worker = docker_exec("langfuse-worker", "wget", "-q", "-O", "-", "http://127.0.0.1:3030/api/health")
    t.check("worker trả lời health", worker.returncode == 0, worker.stdout.strip())
    tables = set(clickhouse("SHOW TABLES").split())
    t.check("ClickHouse đã có bảng của Langfuse", {"traces", "observations", "scores", "event_log"} & tables >= {"traces", "observations", "scores"}, f"{len(tables)} bảng")
    redis = docker_exec("redis", "sh", "-c", "REDISCLI_AUTH= redis-cli ping; redis-cli ping")
    t.check("Redis từ chối khi thiếu mật khẩu", "NOAUTH" in redis.stdout and "PONG" in redis.stdout, redis.stdout.split("\n")[0])
    # Gọi từ container khác, vì clickhouse-client trong chính container ClickHouse tự đọc mật khẩu từ biến môi trường.
    refused = [docker_exec("langfuse-worker", "wget", "-q", "-O", "-", f"http://clickhouse:8123/?user={user}&query=SELECT%201") for user in ("langfuse", "default")]
    t.check("ClickHouse từ chối khi thiếu mật khẩu", all(r.returncode and re.search("40[13]", r.stderr) for r in refused), "; ".join(r.stderr.strip()[-30:] for r in refused))
    # Tài khoản MinIO của Langfuse chỉ vào được bucket langfuse.
    listing = docker_exec("minio", "sh", "-c", 'export MC_HOST_lf="http://day28-langfuse:$KEY@127.0.0.1:9000"; mc ls lf/langfuse >/dev/null && echo vao; mc ls lf/lake >/dev/null 2>&1 || echo chan',
                          env={"KEY": SECRETS["LANGFUSE_S3_SECRET_KEY"]})
    t.check("tài khoản MinIO của Langfuse vào được bucket langfuse, không vào được lake", listing.stdout.split() == ["vao", "chan"], listing.stdout.split())
    pending = wait_for(lambda: docker_exec("redis", "sh", "-c", "redis-cli --scan --pattern 'bull:*:wait' | while read k; do redis-cli llen $k; done").stdout.split() in ([], ["0"]) or None, 20, 2)[0]
    t.check("hàng đợi Langfuse không bị dồn", pending)


def secrets(t):
    """Bí mật không có trong nhãn metric, dashboard và log của hệ quan sát."""
    private = [v for v in SECRETS.values() if len(v) >= 16]
    texts = {f"nhãn {name}": json.dumps(prometheus(f"label/{name}/values")) for name in prometheus("labels")}
    texts["dashboard"] = json.dumps(panels())
    for name in EXPECTED:
        output = subprocess.run(["docker", "logs", containers()[name]["id"]], capture_output=True, text=True)
        texts[f"log {name}"] = output.stdout + output.stderr
    dirty = [name for name, text in texts.items() if "eyJ" in text or any(v in text for v in private)]
    t.check("nhãn Prometheus, dashboard và log không chứa bí mật", not dirty, ", ".join(dirty) or f"{len(texts)} nguồn")
    series = query('count({__name__=~"day28_.*"})')
    t.check("số chuỗi metric của nhóm có giới hạn", series and series[0][1] < 1000, f"{series[0][1]:.0f} chuỗi")
