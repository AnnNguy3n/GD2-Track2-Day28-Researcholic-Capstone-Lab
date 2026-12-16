"""Ghi dấu vào ba kho dữ liệu, dừng và dựng lại hệ thống, rồi so sánh trước và sau."""
import hashlib
import json
import os
import subprocess

from harness import SECRETS, containers, http, unique
from common import ENV_FILE, PROFILES, ROOT
from fetch_model import MODEL_DIR
from platform_core import QDRANT, mc
from postgres import admin_sql


def snapshot():
    """Những thứ không được đổi khi chạy lại make up. Bí mật chỉ so bằng mã băm trong bộ nhớ."""
    return {
        ".env": hashlib.sha256(ENV_FILE.read_bytes()).hexdigest(),
        "virtual key": admin_sql("litellm", 'SELECT key_alias, token, created_at, max_budget FROM "LiteLLM_VerificationToken" ORDER BY 1').stdout,
        "bucket": sorted((b["key"], b["lastModified"]) for b in map(json.loads, mc("mc --json ls local").stdout.splitlines())),
        "tệp model": sorted((str(p), p.stat().st_mtime_ns, p.stat().st_ino) for p in MODEL_DIR.rglob("*") if p.is_file()),
        "volume": sorted(m["Name"] for c in containers().values() for m in c["mounts"] if m["Type"] == "volume"),
        "role và database": admin_sql("postgres", "SELECT oid, rolname FROM pg_roles WHERE oid > 16383 UNION ALL "
                                                  "SELECT oid, datname FROM pg_database ORDER BY 1").stdout,
    }


def make(target):
    return subprocess.run(["make", target], cwd=ROOT, env={**os.environ, "PROFILES": " ".join(PROFILES)},
                          capture_output=True, text=True)


def run(t, more=dict):
    """more: hàm trả thêm các trạng thái không được đổi, để chặng sau dùng lại cùng một lần dừng và dựng lại."""
    state = lambda: snapshot() | more()  # noqa: E731
    name, headers = unique("cp1_restart").replace("-", "_"), {"api-key": SECRETS["QDRANT_API_KEY"]}
    collection = f"{QDRANT}/collections/{name}"
    try:
        marked = [
            admin_sql("capstone", f"CREATE TABLE public.{name} AS SELECT 'còn nguyên' AS v").returncode == 0,
            mc(f"mc --quiet pipe local/lake/{name}", stdin="còn nguyên").returncode == 0,
            http("PUT", collection, {"vectors": {"size": 4, "distance": "Dot"}}, headers)[0] == 200,
            http("PUT", f"{collection}/points?wait=true", {"points": [{"id": 7, "vector": [1, 2, 3, 4]}]}, headers)[0] == 200,
        ]
        t.check("ghi dữ liệu đánh dấu vào Postgres, MinIO, Qdrant", all(marked), marked)
        before = state()
        t.check("có đủ dữ liệu để so sánh", all(before.values()), {k: len(v) for k, v in before.items()})

        repeated = make("up")
        t.check("make up khi hệ đang chạy", repeated.returncode == 0, repeated.stdout.strip().splitlines()[-1])
        after = state()
        for key in before:
            t.check(f"up lần hai không đổi {key}", before[key] == after[key])

        t.check("make stop", make("stop").returncode == 0)
        running = [n for n, c in containers().items() if c["status"] == "running"]
        t.check("không còn container nào chạy", not running, running)
        again = make("up")
        t.check("make up sau stop", again.returncode == 0, again.stdout.strip().splitlines()[-1])
        after = state()
        for key in before:
            t.check(f"stop rồi up không đổi {key}", before[key] == after[key])

        value = admin_sql("capstone", f"SELECT v FROM public.{name}").stdout.strip()
        t.check("Postgres đọc lại được", value == "còn nguyên", value)
        value = mc(f"mc cat local/lake/{name}").stdout
        t.check("MinIO đọc lại được", value == "còn nguyên", value)
        status, _, body = http("GET", f"{collection}/points/7", headers=headers)
        t.check("Qdrant đọc lại được", status == 200 and json.loads(body)["result"]["id"] == 7, f"HTTP {status}")
    finally:
        admin_sql("capstone", f"DROP TABLE IF EXISTS public.{name}")
        mc(f"mc --quiet rm local/lake/{name}")
        http("DELETE", collection, headers=headers)
