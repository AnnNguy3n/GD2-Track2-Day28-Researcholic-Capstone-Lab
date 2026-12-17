"""make up: sinh .env, dữ liệu mẫu, tải model, khởi động theo thứ tự phụ thuộc, chờ mọi dịch vụ và tác vụ một lần,
rồi chờ Airflow tự chạy tới khi Gold đã công bố và tài liệu đã lập chỉ mục.

Không dùng `docker compose up --wait` vì lệnh này có thể treo hoặc báo lỗi khi có tác vụ chạy một lần.
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from common import ENV_FILE, LLM_ENV_FILE, PROFILES, ROOT, compose, containers, die, http, read_env, redact
from init_env import ensure_env

sys.path.insert(0, str(ROOT / "services" / "pipeline"))
CONFIG_DIR = ROOT / "config"
SEED_DIR = ROOT / ".work" / "seed-data"
TIMEOUT = int(os.environ.get("UP_TIMEOUT", "600"))
PIPELINE_TIMEOUT = 300  # DAG nghiệp vụ chạy mỗi phút, lượt đầu trên máy trống thường xong trong hai phút
# Kiểm từ máy host, bổ sung cho healthcheck bên trong container.
HOST_PROBES = {
    "minio": "http://127.0.0.1:28103/minio/health/live",
    "qdrant": "http://127.0.0.1:28107/readyz",
    "connect": "http://127.0.0.1:28115/connectors",
    "airflow": "http://127.0.0.1:28102/health",
    "pipeline": "http://127.0.0.1:28116/health",
    "litellm": "http://127.0.0.1:28108/health/liveliness",
    "agent-api": "http://127.0.0.1:28101/health",
    "research-agent": "http://127.0.0.1:28111/health",
    "mcp-data": "http://127.0.0.1:28112/health",
    "mcp-knowledge": "http://127.0.0.1:28113/health",
    "mcp-actions": "http://127.0.0.1:28114/health",
    "prometheus": "http://127.0.0.1:28106/-/ready",
    "grafana": "http://127.0.0.1:28105/api/health",
    "langfuse-web": "http://127.0.0.1:28109/api/public/health",
}
TARGETS_TIMEOUT = 60  # Prometheus đọc mỗi 10 giây


def check_prerequisites():
    if not shutil.which("docker"):
        die("chưa cài Docker")
    info = subprocess.run(["docker", "info", "-f", "{{.MemTotal}}"], capture_output=True, text=True)
    if info.returncode:
        die("không kết nối được Docker. Mở Docker Desktop rồi chạy lại make up.")
    memory = int(info.stdout) / 2**30
    if memory < 11.5:
        print(f"CẢNH BÁO: Docker chỉ có {memory:.1f} GiB RAM, đề bài yêu cầu từ 12 GiB khi chạy đủ hệ thống.")
    if "agents" in PROFILES:
        llm = read_env(LLM_ENV_FILE)
        missing = [name for name in ("LLM_MODEL", "LLM_API_KEY") if not llm.get(name)]
        if missing:
            die(f"thiếu {', '.join(missing)} trong .llm.env. Tạo tệp này theo docs/CP1.md, "
                "hoặc chạy phần không cần LLM bằng make up PROFILES=\"core data\"")
        if LLM_ENV_FILE.stat().st_mode & 0o077:
            LLM_ENV_FILE.chmod(0o600)
            print(".llm.env: đã siết quyền về 600")


def state_of(service, info):
    """Trả (xong, hỏng, mô tả) cho một container."""
    if info is None:
        return False, False, "chưa tạo"
    if info["oneshot"]:
        done = info["status"] == "exited"
        return done and info["exit"] == 0, done and info["exit"] != 0, f"{info['status']}, mã thoát {info['exit']}"
    if info["oom"]:
        return False, True, "bị dừng vì hết RAM"
    if info["restarts"] >= 3 and info["health"] != "healthy":
        return False, True, f"khởi động lại {info['restarts']} lần"
    if info["status"] != "running" or info["health"] == "unhealthy":
        return False, info["health"] == "unhealthy" or info["status"] == "exited", f"{info['status']}, {info['health']}"
    if info["health"] not in (None, "healthy"):
        return False, False, info["health"]
    if service in HOST_PROBES and http("GET", HOST_PROBES[service], timeout=3)[0] != 200:
        return False, False, "chưa trả lời từ máy host"
    return True, False, "healthy" if info["health"] else "running"


def restart_changed(services):
    """Compose không theo dõi nội dung tệp mount, nên sửa config/ rồi make up sẽ không có tác dụng nếu thiếu bước này.

    Đổi nhánh git có thể xóa rồi tạo lại cả một thư mục như contracts/. Container đang chạy vẫn giữ thư mục cũ đã mất,
    nên cũng phải khởi động lại khi thư mục được tạo sau container."""
    for name, info in containers().items():
        if name not in services or info["oneshot"] or info["status"] != "running":
            continue
        started = datetime.fromisoformat(info["started"]).timestamp()
        sources = [Path(m["Source"]) for m in info["mounts"] if m["Type"] == "bind"]
        # Linux không cho biết thời điểm tạo, dùng st_ctime. Khi đó thêm bớt tệp cũng gây khởi động lại, không hại gì.
        created = [getattr(s, "st_birthtime", s.st_ctime) for s in (path.stat() for path in sources if path.is_dir())]
        sources = [path for path in sources if path.is_relative_to(CONFIG_DIR)]
        files = [f for source in sources for f in (source.rglob("*") if source.is_dir() else [source]) if f.is_file()]
        if any(moment > started for moment in [*created, *(f.stat().st_mtime for f in files)]):
            print(f"      {name}: cấu hình vừa đổi, khởi động lại")
            compose("restart", name, capture_output=True)


def stop_stale_connect():
    """Nếu Kafka chết trong lúc Connect vẫn chạy, Debezium giữ lại phiên đọc WAL cũ và task mới bị kẹt dù báo RUNNING.
    Dừng Connect ở đây để `compose up` mở lại nó sau khi Kafka sẵn sàng. Offset nằm trong Kafka nên không mất gì."""
    found = containers()
    kafka, connect = found.get("kafka"), found.get("connect")
    if not connect or connect["status"] != "running":
        return
    if not kafka or kafka["status"] != "running" or datetime.fromisoformat(kafka["started"]) > datetime.fromisoformat(connect["started"]):
        print("      connect: Kafka đã dừng hoặc mới khởi động lại, mở lại Connect")
        compose("stop", "connect", capture_output=True)


def ensure_dataset():
    """Sinh lại mỗi lần chạy, vì cùng seed luôn cho cùng nội dung. Bước nạp tự bỏ qua nếu database đã có dữ liệu."""
    sys.path.insert(0, str(ROOT / "data"))
    import generate
    requested = os.environ.get("DATA_SEED", "").strip()
    try:
        seed = generate.parse_seed(requested) if requested else generate.DEFAULT_SEED
    except argparse.ArgumentTypeError as error:
        die(f"DATA_SEED không hợp lệ: {error}")
    os.environ["DATA_SEED"] = str(seed) if requested else ""
    generate.write(seed, SEED_DIR)
    return f"tệp của seed {seed}{'' if requested else ' (mặc định)'}, chỉ nạp khi database còn trống"


def airflow(path, env):
    token = base64.b64encode(f"admin:{env['AIRFLOW_ADMIN_PASSWORD']}".encode()).decode()
    status, _, body = http("GET", f"http://127.0.0.1:28102/api/v1{path}", headers={"Authorization": f"Basic {token}"})
    return json.loads(body) if status == 200 else {}


def gold_state(env):
    """Trả (xong, mô tả). Chỉ cần đã công bố ít nhất một lần; dữ liệu mới lỗi contract không làm hỏng make up."""
    status, _, body = http("GET", "http://127.0.0.1:28116/publication", headers={"Authorization": f"Bearer {env['PIPELINE_TOKEN']}"})
    latest = json.loads(body) if status == 200 else {}
    return status == 200, f"gold_version {latest['gold_version']}, công bố lúc {latest['published_at']}" if latest else "chưa công bố Gold"


def index_state(env):
    from day28_pipeline.index_schema import INDEX_VERSION, revision

    expected = {}
    for path in (ROOT / "data" / "documents").glob("*.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc["id"] in expected:
            die(f"Mã tài liệu trùng trong {path.name}")
        expected[doc["id"]] = (revision(doc), INDEX_VERSION)
    body = {"limit": 256, "with_payload": ["doc_id", "revision", "index_version"], "with_vector": False}
    matched = set()
    total = 0
    while True:
        status, _, text = http("POST", "http://127.0.0.1:28107/collections/docs/points/scroll",
                               body, {"api-key": env["QDRANT_API_KEY"]})
        if status != 200:
            return False, f"Chưa đọc được collection docs (HTTP {status})"
        page = json.loads(text)["result"]
        for point in page["points"]:
            total += 1
            payload = point.get("payload") or {}
            key = payload.get("doc_id")
            if expected.get(key) == (payload.get("revision"), payload.get("index_version")):
                matched.add(key)
        if page.get("next_page_offset") is None:
            break
        body["offset"] = page["next_page_offset"]
    ready = bool(expected) and total == len(matched) == len(expected)
    return ready, f"{len(matched)}/{len(expected)} tài liệu đúng phiên bản trong collection docs"


def wait_dags():
    """Không tự chạy DAG thay scheduler: chờ đúng luồng theo lịch, để lỗi lập lịch lộ ra ngay ở make up."""
    env = read_env(ENV_FILE)
    waiting = {"business_lakehouse": gold_state} | ({"policy_documents": index_state} if "agents" in PROFILES else {})
    started = time.monotonic()
    print(f"[6/6] Chờ Airflow chạy DAG (tối đa {PIPELINE_TIMEOUT} giây)")
    while True:
        for dag, check in list(waiting.items()):
            ready, text = check(env)
            if ready:
                print(f"  ✓ {dag}: {text} ({time.monotonic() - started:.0f}s)")
                del waiting[dag]
        if not waiting:
            return
        problems = [f"{error['filename']}: {error['stack_trace'].strip().splitlines()[-1]}" for error in airflow("/importErrors", env).get("import_errors", [])]
        problems += [f"{dag} đang bị tạm dừng trên Airflow, bật lại rồi chạy make up" for dag in waiting if airflow(f"/dags/{dag}", env).get("is_paused")]
        if problems or time.monotonic() - started > PIPELINE_TIMEOUT:
            print(f"\nTHẤT BẠI: {'; '.join(problems) or f'quá {PIPELINE_TIMEOUT} giây'}")
            for dag, check in waiting.items():
                print(f"  {dag}: {check(env)[1]}")
                for run in airflow(f"/dags/{dag}/dagRuns?order_by=-start_date&limit=1", env).get("dag_runs", []):
                    tasks = airflow(f"/dags/{dag}/dagRuns/{quote(run['dag_run_id'], safe='')}/taskInstances", env).get("task_instances", [])
                    print(f"    lượt gần nhất {run['dag_run_id']}: {run['state']}, " + ", ".join(f"{task['task_id']} {task['state']}" for task in tasks))
            print("  Xem log từng task ở http://127.0.0.1:28102, tài khoản admin, mật khẩu là AIRFLOW_ADMIN_PASSWORD trong .env")
            raise SystemExit(1)
        time.sleep(3)


def wait_targets(services):
    """Container healthy chưa chắc Prometheus đã đọc được: sai token hay sai mạng chỉ lộ ra ở đây.
    Chỉ chờ target của dịch vụ đang bật, nên chạy ít profile vẫn xong."""
    started = time.monotonic()
    while True:
        status, _, body = http("GET", "http://127.0.0.1:28106/api/v1/targets?state=active")
        found = {t["labels"]["job"]: t for t in json.loads(body)["data"]["activeTargets"]} if status == 200 else {}
        waiting = {job: t for job, t in found.items() if job in services and t["health"] != "up"}
        if found and not waiting:
            up = sum(t["health"] == "up" for t in found.values())
            return print(f"  ✓ Prometheus đọc được {up}/{len(found)} target ({time.monotonic() - started:.0f}s)")
        if time.monotonic() - started > TARGETS_TIMEOUT:
            print("\nTHẤT BẠI: Prometheus chưa đọc được target")
            for job, t in waiting.items():
                print(f"  {job}: {t['health']}, {redact(t['lastError'])}")
            raise SystemExit(1)
        time.sleep(2)


def report_failure(services, states, reason):
    print(f"\nTHẤT BẠI: {reason}")
    for service in services:
        ready, _, text = states.get(service, (False, False, "chưa rõ"))
        if not ready:
            print(f"  {service}: {text}")
            logs = compose("logs", "--no-color", "--no-log-prefix", "--tail", "25", service, capture_output=True)
            print("".join(f"    | {line}\n" for line in redact(logs.stdout + logs.stderr).splitlines()), end="")
    raise SystemExit(1)


def main():
    check_prerequisites()
    created = ensure_env()
    print(f"[1/6] .env: sinh mới {len(created)} biến" if created else "[1/6] .env: đã đủ, giữ nguyên")
    if {"core", "data"} & set(PROFILES):
        print(f"[2/6] Dữ liệu mẫu: {ensure_dataset()}")
    else:
        print("[2/6] Bỏ qua dữ liệu mẫu (không bật profile core hoặc data)")
    if "agents" in PROFILES:
        from fetch_model import ensure_model
        print(f"[3/6] Model embedding: {ensure_model()}")
    else:
        print("[3/6] Bỏ qua model embedding (không bật profile agents)")

    selected = ",".join(PROFILES)
    listed = compose("config", "--services", profiles=selected, capture_output=True)
    if listed.returncode:
        die(f"cấu hình Compose không hợp lệ: {listed.stderr.strip()}")
    services = sorted(listed.stdout.split())
    if not services:
        die(f"không có dịch vụ nào thuộc profile: {selected}")

    print(f"[4/6] Khởi động {len(services)} container, profile: {' '.join(PROFILES)}")
    # Tách bước kéo image khỏi thời gian chờ vì tốc độ mạng mỗi máy khác nhau.
    # Image nhóm tự build không có tag trong danh sách này nên không cần kéo.
    images = [name for name in compose("config", "--images", profiles=selected, capture_output=True).stdout.split() if ":" in name]
    if subprocess.run(["docker", "image", "inspect", *images], capture_output=True).returncode:
        print("      Kéo image còn thiếu, lần đầu có thể mất nhiều phút")
        if compose("pull", "--policy", "missing", "--ignore-buildable", profiles=selected).returncode:
            die("không kéo được image")
    built = compose("build", "--quiet", profiles=selected, capture_output=True)
    if built.returncode:
        die(f"không build được image: {built.stderr.strip()[-1500:]}")
    restart_changed(services)
    stop_stale_connect()
    started = time.monotonic()
    try:
        result = compose("up", "-d", "--quiet-pull", profiles=selected, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        result = None
    if result is None or result.returncode:
        found = containers()
        states = {name: state_of(name, found.get(name)) for name in services}
        detail = redact(result.stderr.strip())[-1500:] if result else f"quá {TIMEOUT} giây"
        report_failure(services, states, f"docker compose up: {detail}")

    print(f"[5/6] Chờ sẵn sàng (tối đa {TIMEOUT} giây)")
    announced = set()
    while True:
        found = containers()
        states = {name: state_of(name, found.get(name)) for name in services}
        for name, (ready, _, text) in states.items():
            if ready and name not in announced:
                announced.add(name)
                print(f"  ✓ {name}: {text} ({time.monotonic() - started:.0f}s)")
        if all(ready for ready, _, _ in states.values()):
            break
        if any(failed for _, failed, _ in states.values()):
            report_failure(services, states, "có container hỏng")
        if time.monotonic() - started > TIMEOUT:
            report_failure(services, states, f"quá {TIMEOUT} giây")
        time.sleep(2)
    if "data" in PROFILES:
        wait_dags()
    if "observability" in PROFILES:
        wait_targets(services)
    print(f"SẴN SÀNG: {len(services)} container sau {time.monotonic() - started:.0f} giây")


if __name__ == "__main__":
    main()
