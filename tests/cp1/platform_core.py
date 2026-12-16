"""Phần An: container, mạng, cổng, RAM, MinIO, Qdrant."""
import json
import re
import subprocess

from harness import SECRETS, containers, docker_exec, http, unique

GIB = 2**30
MINIO, QDRANT = "http://127.0.0.1:28103", "http://127.0.0.1:28107"
# image, RAM, cổng host -> cổng container, mạng
EXPECTED = {
    "postgres": ("pgvector/pgvector:pg16", 1 * GIB, {}, {"core-net"}),
    "minio": ("pgsty/silo:RELEASE.2026-12-07T07-00-00Z", int(0.8 * GIB), {"28103": "9000", "28104": "9001"}, {"core-net"}),
    "qdrant": ("qdrant/qdrant:v1.20.3", 1 * GIB, {"28107": "6333"}, {"core-net"}),
    "vllm-embedding": ("vllm/vllm-openai-cpu:v0.35.0", 5 * GIB, {}, {"models"}),
    "litellm": ("ghcr.io/berriai/litellm:v1.111.0", 2 * GIB, {"28108": "4000"}, {"core-net", "agents-net", "models"}),
}
ONESHOTS = {"postgres-init", "minio-init", "litellm-init"}
ANONYMOUS = re.compile(r"[0-9a-f]{64}")  # tên Docker tự đặt cho volume không khai báo
DATA_MOUNTS = {"postgres": "/var/lib/postgresql/data", "minio": "/data", "qdrant": "/qdrant/storage"}


def verify_services(t, found, expected, data_mounts):
    """So container thật với đặc tả {tên: (image, RAM, cổng, mạng)}. Test CP2 dùng lại hàm này."""
    for name, (image, memory, ports, networks) in expected.items():
        info = found.get(name)
        if not t.check(f"{name} healthy", info and info["status"] == "running" and info["health"] == "healthy",
                       info and f"{info['status']}, {info['health']}, khởi động lại {info['restarts']} lần"):
            continue
        t.check(f"{name} đúng image", info["image"] == image, info["image"])
        t.check(f"{name} mem_limit", abs(info["memory"] - memory) < 2**20, f"{info['memory'] / GIB:.2f} GiB")
        published = {b["HostPort"]: port.split("/")[0] for port, binds in (info["ports"] or {}).items() for b in binds}
        addresses = {b["HostIp"] for binds in (info["ports"] or {}).values() for b in binds}
        t.check(f"{name} cổng host", published == ports and addresses <= {"127.0.0.1"}, published or "không publish")
        attached = {name.split("_", 1)[1] for name in info["networks"]}
        t.check(f"{name} mạng", attached == networks, ", ".join(sorted(attached)))
    for name, path in data_mounts.items():
        mounts = {m["Destination"]: m for m in found[name]["mounts"]}
        volume = mounts.get(path, {}).get("Name", "")
        t.check(f"{name} dùng volume có tên", volume and not ANONYMOUS.fullmatch(volume), volume)


def verify_usage(t, found, names):
    stats = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}",
                            *(found[name]["id"] for name in names)], capture_output=True, text=True, check=True).stdout
    for line in sorted(stats.splitlines()):
        name, usage, percent = line.split("\t")
        t.check(f"RAM {name} dưới giới hạn", float(percent.rstrip("%")) < 90, f"{usage} ({percent})")


def verify_containers(t):
    found = containers()
    verify_services(t, found, EXPECTED, DATA_MOUNTS)
    volumes = {m["Name"] for info in found.values() for m in info["mounts"] if m["Type"] == "volume"}
    t.check("không sinh volume ẩn danh", volumes and not any(map(ANONYMOUS.fullmatch, volumes)), f"{len(volumes)} volume")
    model = [m for m in found["vllm-embedding"]["mounts"] if m["Destination"] == "/models/embed"]
    t.check("model mount chỉ đọc", model and model[0]["RW"] is False)
    for name in sorted(ONESHOTS):
        info = found.get(name)
        t.check(f"{name} thoát mã 0", info and info["status"] == "exited" and info["exit"] == 0,
                info and f"{info['status']}, mã {info['exit']}")

    # Chỉ xét TÊN biến môi trường, không đọc giá trị ra ngoài.
    holders = []
    for name, info in found.items():
        output = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", info["id"]],
                                capture_output=True, text=True, check=True).stdout
        if any(line.startswith("LLM_API_KEY=") for line in output.splitlines()):
            holders.append(name)
    t.check("chỉ litellm nhận LLM_API_KEY", holders == ["litellm"], holders)

    verify_usage(t, found, EXPECTED)


def mc(script, stdin=None):
    """Chạy mc trong container minio bằng tài khoản quản trị."""
    prefix = 'export MC_HOST_local="http://day28-admin:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"; '
    return docker_exec("minio", "sh", "-c", prefix + script, stdin=stdin)


def verify_storage(t):
    t.check("MinIO API live từ host", http("GET", f"{MINIO}/minio/health/live")[0] == 200)
    t.check("MinIO console từ host", http("GET", "http://127.0.0.1:28104/")[0] == 200)
    listing = mc("mc --json ls local")
    buckets = {json.loads(line)["key"].strip("/") for line in listing.stdout.splitlines()}
    t.check("đủ ba bucket", {"lake", "artifacts", "langfuse"} <= buckets, ", ".join(sorted(buckets)))
    for bucket in ("lake", "artifacts", "langfuse"):
        status = http("GET", f"{MINIO}/{bucket}/")[0]
        t.check(f"truy cập ẩn danh {bucket} bị chặn", status == 403, f"HTTP {status}")

    t.check("Qdrant readyz từ host", http("GET", f"{QDRANT}/readyz")[0] == 200)
    for label, headers, accepted in (("không có api-key", {}, False), ("api-key sai", {"api-key": "sai"}, False),
                                     ("api-key đúng", {"api-key": SECRETS["QDRANT_API_KEY"]}, True)):
        status = http("GET", f"{QDRANT}/collections", headers=headers)[0]
        t.check(f"Qdrant /collections, {label}", status == 200 if accepted else status in (401, 403), f"HTTP {status}")


def test_minio(t):
    name, body = unique("cp1-probe"), "Xin chào MinIO"
    try:
        t.check("ghi object", mc(f"mc --quiet pipe local/artifacts/{name}", stdin=body).returncode == 0)
        t.check("đọc lại đúng nội dung", mc(f"mc cat local/artifacts/{name}").stdout == body)
        status = http("GET", f"{MINIO}/artifacts/{name}")[0]
        t.check("đọc object ẩn danh bị chặn", status == 403, f"HTTP {status}")
        wrong = docker_exec("minio", "sh", "-c", "MC_HOST_bad=http://day28-admin:saimatkhau@127.0.0.1:9000 mc ls bad/artifacts")
        t.check("mật khẩu sai bị từ chối", wrong.returncode != 0)
    finally:
        mc(f"mc --quiet rm local/artifacts/{name}")


def test_qdrant(t):
    name, headers = unique("cp1-probe"), {"api-key": SECRETS["QDRANT_API_KEY"]}
    url = f"{QDRANT}/collections/{name}"
    vectors = [[1.0 if i == hot else 0.0 for i in range(384)] for hot in (0, 1)]
    try:
        created = http("PUT", url, {"vectors": {"size": 384, "distance": "Cosine"}}, headers)
        t.check("tạo collection 384 chiều", created[0] == 200, f"HTTP {created[0]}")
        points = [{"id": i + 1, "vector": v, "payload": {"n": i + 1}} for i, v in enumerate(vectors)]
        t.check("ghi điểm", http("PUT", f"{url}/points?wait=true", {"points": points}, headers)[0] == 200)
        status, _, body = http("POST", f"{url}/points/query", {"query": vectors[1], "limit": 1}, headers)
        hits = json.loads(body)["result"]["points"] if status == 200 else []
        t.check("truy vấn trả đúng điểm gần nhất", [h["id"] for h in hits] == [2], f"HTTP {status}")
        status = http("PUT", f"{url}/points", {"points": points})[0]
        t.check("ghi không có api-key bị từ chối", status in (401, 403), f"HTTP {status}")
    finally:
        http("DELETE", url, headers=headers)


def test_isolation(t):
    blocked = docker_exec("postgres", "timeout", "5", "bash", "-c", "</dev/tcp/vllm-embedding/8000")
    t.check("postgres không tới được vllm-embedding", blocked.returncode != 0)
    # Đối chứng: cùng một lệnh phải thành công với host có thể tới được, nếu không phép thử trên vô nghĩa.
    reachable = docker_exec("postgres", "timeout", "5", "bash", "-c", "</dev/tcp/qdrant/6333")
    t.check("đối chứng: postgres tới được qdrant", reachable.returncode == 0)
    outside = docker_exec("vllm-embedding", "curl", "-sS", "-m", "8", "-o", "/dev/null", "https://huggingface.co")
    t.check("vllm-embedding không ra được Internet", outside.returncode != 0, outside.stderr.strip()[:90])
    internal = docker_exec("litellm", "python3", "-c",
                           "import urllib.request as u; print(u.urlopen('http://vllm-embedding:8000/health', timeout=5).status)")
    t.check("litellm tới được vllm-embedding", internal.stdout.strip() == "200")
