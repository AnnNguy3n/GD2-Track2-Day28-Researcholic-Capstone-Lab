"""sandbox-runner: chạy Python lạ trong container tạm không mạng, theo docs/API-SPEC.md.

Đây là dịch vụ duy nhất cầm Docker socket, tức là điều khiển được Docker host. Vì vậy nó không publish cổng, chỉ nối sandbox-net,
và người gọi chỉ gửi được đoạn mã: image, lệnh, mount, mạng và mọi giới hạn đều cố định trong tệp này."""
import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager

import docker
import requests
from docker.errors import APIError, DockerException, NotFound
from docker.types import LogConfig, Ulimit
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from day28_common import metrics

log = logging.getLogger("uvicorn.error")
TOKEN = os.environ.get("SANDBOX_TOKEN", "")
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "")
IMAGE = os.environ.get("SANDBOX_IMAGE", "")
SCOPE = os.environ.get("SANDBOX_SCOPE", "day28")  # tên project Compose, để hai hệ trên cùng máy không dọn nhầm container của nhau
LABEL = "day28.sandbox"
TIMEOUT = 10
STDOUT_LIMIT, STDERR_LIMIT = 4000, 2000
PARALLEL = 3  # mỗi lượt được dùng tới 256 MiB trên Docker host
if len(TOKEN) < 24:
    raise SystemExit("thiếu SANDBOX_TOKEN hoặc token ngắn hơn 24 ký tự")
if "@sha256:" not in IMAGE:
    raise SystemExit("SANDBOX_IMAGE phải ghim theo digest")

RUNS = metrics.Counter("day28_sandbox_runs", "Số lượt chạy mã theo kết quả", ["outcome"], registry=metrics.REGISTRY)
for name in ("ok", "error", "timeout"):
    RUNS.labels(name)
slots = threading.BoundedSemaphore(PARALLEL)
PROBE = "import platform; print(platform.release())"


def connect():
    return docker.from_env(timeout=TIMEOUT + 10)


def options(runtime):
    """Toàn bộ giới hạn của container tạm. Không có tham số nào đến từ người gọi."""
    return {
        "runtime": runtime, "network_mode": "none", "read_only": True, "user": "65534:65534", "working_dir": "/tmp",
        "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"], "ipc_mode": "none",
        "pids_limit": 64, "mem_limit": "256m", "memswap_limit": "256m", "nano_cpus": 1_000_000_000,
        "tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=16m,mode=1777"},
        # Giới hạn giờ CPU vẫn dừng được vòng lặp vô hạn nếu chính runner bị tắt giữa chừng.
        "ulimits": [Ulimit(name="cpu", soft=TIMEOUT + 5, hard=TIMEOUT + 5), Ulimit(name="nofile", soft=128, hard=128), Ulimit(name="core", soft=0, hard=0)],
        "log_config": LogConfig(type="json-file", config={"max-size": "1m", "max-file": "1"}),
        "labels": {LABEL: SCOPE},
    }


def pick_runtime(client):
    return "runsc" if "runsc" in client.info().get("Runtimes", {}) else "runc"


def output(container):
    """stdout giữ phần đầu. stderr giữ phần cuối, vì Python ghi tên lỗi ở dòng cuối của traceback."""
    out, err = (container.logs(stdout=name == "out", stderr=name == "err").decode("utf-8", "replace") for name in ("out", "err"))
    return {"stdout": out[:STDOUT_LIMIT], "stderr": err[-STDERR_LIMIT:]}


def remove(container):
    for attempt in range(3):
        try:
            return container.remove(force=True, v=True)
        except NotFound:
            return None
        except (DockerException, requests.RequestException) as error:
            log.error("chưa xóa được container tạm, lần %s: %s", attempt + 1, type(error).__name__)
            time.sleep(0.5)


def sweep(client):
    """Dọn container sót lại nếu lần trước runner bị tắt đúng lúc đang chạy mã."""
    left = client.containers.list(all=True, filters={"label": f"{LABEL}={SCOPE}"})
    for container in left:
        remove(container)
    return len(left)


def execute(client, code):
    container, started = None, time.monotonic()
    try:
        container = client.containers.create(IMAGE, ["python", "-I", "-c", code], name=f"day28-sandbox-{secrets.token_hex(6)}", **options(pick_runtime(client)))
        started, timed_out = time.monotonic(), False
        container.start()
        try:
            container.wait(timeout=TIMEOUT)
        except (requests.ReadTimeout, requests.ConnectionError):
            container.reload()
            if container.status == "running":
                timed_out = True
                try:
                    container.kill()
                except APIError:  # vừa tự kết thúc ngay trước khi bị dừng
                    pass
                container.wait(timeout=TIMEOUT)
        seconds = time.monotonic() - started
        container.reload()  # đọc trạng thái trước khi xóa, xóa rồi thì không còn biết có phải hết RAM hay không
        state = container.attrs["State"]
        return {"exit_code": 137 if timed_out else state["ExitCode"], "timed_out": timed_out,
                **output(container),
                "oom_killed": bool(state["OOMKilled"]), "runtime": container.attrs["HostConfig"]["Runtime"], "seconds": round(seconds, 2)}
    finally:
        if container is not None:
            remove(container)


def run(code):
    """Trả kết quả của một lượt chạy. Docker lỗi thì báo 503, không trả kết quả giả."""
    if not slots.acquire(timeout=TIMEOUT):
        raise HTTPException(503, {"code": "busy", "message": "sandbox đang bận, thử lại sau"})
    outcome = "error"
    try:
        client = connect()
        try:
            result = execute(client, code)
        finally:
            client.close()
        outcome = "timeout" if result["timed_out"] else "ok" if result["exit_code"] == 0 else "error"
        return result
    except (DockerException, requests.RequestException) as error:
        log.error("Docker lỗi: %s", type(error).__name__)
        raise HTTPException(503, {"code": "unavailable", "message": "sandbox tạm thời không chạy được"}) from None
    finally:
        slots.release()
        RUNS.labels(outcome).inc()


@asynccontextmanager
async def lifespan(app):
    client = connect()
    try:
        client.images.get(IMAGE)  # thiếu image thì dừng ngay, không đợi tới lượt chạy đầu tiên
        log.info("sandbox: runtime=%s, dọn %s container sót", pick_runtime(client), sweep(client))
    finally:
        client.close()
    yield


app = FastAPI(title="day28-sandbox-runner", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def same(header, token):
    return bool(token) and secrets.compare_digest((header or "").encode(), f"Bearer {token}".encode())


def caller(authorization: str | None = Header(None)):
    if not same(authorization, TOKEN):
        metrics.AUTH_FAILURES.labels("invalid" if authorization else "missing").inc()
        raise HTTPException(401, {"code": "unauthorized", "message": "thiếu hoặc sai token"}, {"WWW-Authenticate": "Bearer"})


class Code(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)  # gửi kèm image, mount hay network thì bị từ chối
    code: str = Field(min_length=1, max_length=8000)

    @field_validator("code")
    @classmethod
    def no_null(cls, value):
        if "\x00" in value:  # tham số dòng lệnh không chứa được ký tự này
            raise ValueError("mã chứa ký tự NUL")
        return value


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/run", dependencies=[Depends(caller)])
def run_code(body: Code):
    return run(body.code)


@app.get("/probe", dependencies=[Depends(caller)])
def probe():
    """Kernel đọc từ bên trong container tạm, runtime đọc từ Docker. Với gVisor hai giá trị này khác hẳn runc."""
    result = run(PROBE)
    if result["exit_code"]:
        raise HTTPException(503, {"code": "unavailable", "message": "sandbox không chạy được lệnh thử"})
    return {"kernel": result["stdout"].strip(), "runtime": result["runtime"]}


@app.get("/metrics")
def prometheus(authorization: str | None = Header(None)):
    if not same(authorization, METRICS_TOKEN):
        caller(authorization)
    return Response(metrics.render(), headers={"Content-Type": metrics.CONTENT_TYPE})
