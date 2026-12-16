"""Đăng ký và chạy các bước. Một bước mới chỉ cần nằm trong thư mục steps/ và dùng decorator:

    @step("docs_embed", group="documents")
    def docs_embed(run):
        ...
        return {"changed": True}

Không phải sửa tệp nào khác: main.py nạp mọi module trong steps/, route /steps/{tên} tra theo tên đã đăng ký.
"""
import importlib
import logging
import pkgutil
import threading
import uuid
from dataclasses import dataclass, field

from . import lineage, metrics
from .lake import Lake

log = logging.getLogger("uvicorn.error")
STEPS = {}
# Mỗi nhóm chỉ chạy một bước tại một thời điểm, kể cả khi có người gọi tay API trong lúc DAG đang chạy.
LOCKS = {"business": threading.Lock(), "documents": threading.Lock()}
LOCK_SECONDS = 60


class Rejected(Exception):
    """Dữ liệu vi phạm contract. API trả 422 và Airflow không thử lại."""

    def __init__(self, body):
        super().__init__(body["message"])
        self.body = body


class NotReady(Exception):
    """Bước trước chưa xong hoặc chưa đạt. API trả 409 và Airflow không thử lại."""


class Busy(Exception):
    """Bước khác cùng nhóm đang chạy. API trả 503 để Airflow thử lại."""


@dataclass
class Run:
    """Ngữ cảnh của một lần chạy bước. Các bước gọi read() và wrote() để lineage có đúng đầu vào, đầu ra."""
    lake: Lake
    step: str
    group: str
    airflow_run_id: str
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    inputs: list = field(default_factory=list)
    outputs: list = field(default_factory=list)

    def read(self, name, version=None, columns=None):
        version = self.lake.version(name) if version is None else version
        if version is None:
            raise NotReady(f"bảng {name} chưa có, chạy bước trước")
        self.inputs.append((name, version))
        return self.lake.read(name, version, columns)

    def wrote(self, name, version=None, rows=None):
        self.outputs.append((name, version, rows))

    def manifest(self, name):
        found = self.lake.get(f"manifests/{name}.json")
        if found is None:
            raise NotReady(f"chưa có manifests/{name}.json, chạy bước trước")
        return found


def step(name, group):
    def register(function):
        STEPS[name] = (group, function)
        return function
    return register


def load_steps():
    from . import steps
    for module in pkgutil.iter_modules(steps.__path__):
        importlib.import_module(f"{steps.__name__}.{module.name}")


def execute(lake, name, airflow_run_id):
    group, function = STEPS[name]
    if not LOCKS[group].acquire(timeout=LOCK_SECONDS):
        raise Busy(f"một bước khác của nhóm {group} đang chạy")
    run = Run(lake, name, group, airflow_run_id)
    try:
        lineage.emit(run, "START")
        body = function(run)
        lineage.emit(run, "COMPLETE")
    except Exception as error:
        metrics.STEPS.labels(name, "failed" if isinstance(error, (Rejected, NotReady)) else "error").inc()
        try:
            lineage.emit(run, "FAIL", f"{type(error).__name__}: {error}"[:2000])
        except Exception:  # không để lỗi ghi lineage che mất lỗi gốc
            log.exception("không ghi được lineage FAIL của bước %s", name)
        raise
    finally:
        LOCKS[group].release()
    metrics.STEPS.labels(name, "ok").inc()
    return {"step": name, "run_id": run.run_id, **body}
