"""Trace của hội thoại gửi về Langfuse: mỗi lượt một trace agent-chat, bên trong có CHAT cho từng lần gọi mô hình và TOOL cho từng công cụ đã chạy.

Trace chỉ có hình dạng của lượt: thời gian, kết quả, tên công cụ, độ dài, phiên bản dữ liệu. Không gửi câu hỏi, câu trả lời, mã khách, JWT hay prompt.
Gửi ở luồng nền có hàng đợi giới hạn. Langfuse chậm hay tắt thì mất trace, không mất lượt chat: mọi lỗi ở đây chỉ được ghi log.
Token và chi phí nằm ở trace litellm-acompletion do LiteLLM tự gửi. CHAT chỉ giữ mã của trace đó, để tổng chi phí không bị cộng hai lần."""
import contextlib
import logging
import os
import re
import secrets
import threading
from collections import OrderedDict

from day28_common.mcp_client import traceparent

log = logging.getLogger("uvicorn.error")
HOST, PUBLIC, SECRET = (os.environ.get(f"LANGFUSE_{name}", "") for name in ("HOST", "PUBLIC_KEY", "SECRET_KEY"))
TIMEOUT = 5  # giây, cho một lần gửi và cho lần xả cuối khi tắt
REMEMBERED = 2000
SAFE_ARGS = ("category", "doc_id", "kind", "limit", "name", "region", "segment", "status", "top_k", "view")
SAFE_RESULT = ("count", "exit_code", "gold_version", "idempotent_replay", "state", "total")
WORD = re.compile(r"[\w .-]{1,40}")

client = None
_seen, _lock = OrderedDict(), threading.Lock()


def start():
    """Bật khi có đủ khóa và không bị tắt bằng OTEL_SDK_DISABLED. Không chờ Langfuse sẵn sàng."""
    global client
    if not (HOST and PUBLIC and SECRET) or os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
        log.info("trace: tắt")
        return
    try:
        os.environ.setdefault("LANGFUSE_MEDIA_UPLOAD_ENABLED", "false")
        from langfuse import Langfuse
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        # Provider riêng: thư viện khác có tự tạo span OpenTelemetry thì cũng không lọt vào Langfuse.
        client = Langfuse(host=HOST, public_key=PUBLIC, secret_key=SECRET, timeout=TIMEOUT, flush_interval=2,
                          tracer_provider=TracerProvider(resource=Resource({"service.name": "agent-api"}), shutdown_on_exit=False))
        logging.getLogger("opentelemetry.exporter").setLevel(logging.CRITICAL)  # log lỗi gửi có cả traceback, lặp lại mỗi lô
        log.info("trace: bật")
    except Exception as error:
        log.error("trace không khởi động được: %s", type(error).__name__)


def stop():
    """Xả phần còn lại, tối đa TIMEOUT giây."""
    global client
    closing, client = client, None
    if closing:
        worker = threading.Thread(target=_quiet, args=(closing.shutdown,), daemon=True)
        worker.start()
        worker.join(TIMEOUT)


def _quiet(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Exception as error:
        log.warning("trace lỗi: %s", type(error).__name__)
        return None


def _fresh(trace_id):
    """Mã trace của người gọi, hoặc mã mới nếu mã đó đã dùng cho một lượt khác. Nhờ vậy hai lượt không bị gộp vào một trace."""
    with _lock:
        if trace_id in _seen:
            trace_id = secrets.token_hex(16)
        _seen[trace_id] = True
        while len(_seen) > REMEMBERED:
            _seen.popitem(last=False)
    return trace_id


class Span:
    """Một bước của lượt. raw là None khi trace đang tắt hoặc hỏng, lúc đó mọi thao tác đều không làm gì."""

    def __init__(self, raw=None, shared=None, trace=None):
        self.raw, self.shared, self.trace, self.output = raw, shared or {}, trace, {}

    @property
    def ids(self):
        return {"agent_trace_id": self.raw.trace_id, "agent_span_id": self.raw.id} if self.raw else {}

    def note(self, **output):
        self.output |= output

    def end(self, failure=None, level="ERROR"):
        if self.raw:
            _quiet(self.raw.update, output=self.output or None, **({"level": level, "status_message": failure} if failure else {}))
            _quiet(self.raw.end)
            self.raw = None


def _open(starter, name, kind, shared, given, **extra):
    from langfuse import propagate_attributes
    with propagate_attributes(**shared):
        raw = starter(name=name, as_type=kind, input=given, **extra)
    return Span(raw, shared, f"00-{raw.trace_id}-{raw.id}-01")


def turn(caller, **given):
    """Mở trace agent-chat của một lượt. trace của Span là traceparent để gửi tiếp cho LiteLLM, MCP, sandbox và research-agent."""
    if client:
        shared = {"session_id": caller.thread_key, "user_id": caller.sub, "trace_name": "agent-chat"}
        context = {"trace_id": _fresh(traceparent(caller.trace).split("-")[1])}
        if span := _quiet(_open, client.start_observation, "agent-chat", "agent", shared, given | {"role": caller.role}, trace_context=context):
            return span
    return Span(trace=caller.trace)


@contextlib.contextmanager
def step(parent, name, kind, trace=None, given=None):
    """Một bước con. Bước hỏng chỉ để lại mã lỗi hoặc tên loại lỗi, vì thông điệp gốc có thể chứa địa chỉ nội bộ hay nội dung."""
    span = None
    if parent and parent.raw:
        span = _quiet(_open, parent.raw.start_observation, name, kind, parent.shared, given)
    span = span or Span(trace=parent.trace if parent else trace)
    failure, level = None, "ERROR"
    try:
        yield span
    except BaseException as error:
        failure = getattr(error, "code", None)
        failure = failure if isinstance(failure, str) else type(error).__name__
        level = "WARNING" if failure in ("invalid_argument", "not_found", "conflict", "forbidden") else "ERROR"
        raise
    finally:
        span.end(failure, level)


def arguments(given):
    """Tên mọi tham số, và giá trị của những tham số không định danh ai."""
    kept = {k: given[k] for k in SAFE_ARGS if isinstance(given.get(k), int) or (isinstance(given.get(k), str) and WORD.fullmatch(given[k]))}
    return {"names": sorted(map(str, given))[:20], **kept}


def result(value):
    if not isinstance(value, dict):
        return {}
    kept = {k: value[k] for k in SAFE_RESULT if isinstance(value.get(k), (int, str)) and len(str(value[k])) <= 80}
    documents = [d.get("doc_id") for d in value.get("documents") or [] if isinstance(d, dict)] if isinstance(value.get("documents"), list) else []
    return kept | ({"doc_ids": documents[:20]} if documents else {})
