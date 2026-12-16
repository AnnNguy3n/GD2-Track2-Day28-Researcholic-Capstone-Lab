"""agent-api, phần của CP4: đăng nhập, gọi công cụ và metrics theo docs/API-SPEC.md. Chat, bộ nhớ và duyệt người thuộc CP5."""
import os
import secrets
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from day28_common import auth, metrics
from day28_common.mcp_client import ToolCallError

from . import gateway

TOKEN_TTL = 3600
USERS = {"analyst": os.environ.get("ANALYST_PASSWORD", ""), "viewer": os.environ.get("VIEWER_PASSWORD", "")}
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "")
auth.require_secret()
if not all(USERS.values()):
    raise SystemExit("thiếu ANALYST_PASSWORD hoặc VIEWER_PASSWORD")

CALLS = metrics.Counter("day28_agent_tool_calls", "Số lời gọi tool qua agent-api theo kết quả", ["tool", "outcome"], registry=metrics.REGISTRY)
metrics.setup(auth.TOOL_ROLES)
# Mã lỗi của tool -> mã HTTP. 404 của tool lạ và 404 của dữ liệu không tồn tại phân biệt bằng detail.code.
STATUS = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "unknown_tool": 502, "conflict": 409, "invalid_argument": 422,
          "unavailable": 503, "timeout": 504, "gateway": 502, "internal": 502}

app = FastAPI(title="day28-agent-api", docs_url=None, redoc_url=None, openapi_url=None)


def fail(status, code, message):
    return HTTPException(status, {"code": code, "message": message}, {"WWW-Authenticate": "Bearer"} if status == 401 else None)


def user(authorization: str | None = Header(None)):
    """Trả (claims, token). Vai trò chỉ lấy từ chữ ký của JWT, không đọc từ body hay header khác."""
    try:
        token = auth.bearer(authorization)
        return auth.verify(token), token
    except auth.Unauthorized as error:
        metrics.AUTH_FAILURES.labels(error.reason).inc()
        raise fail(401, "unauthorized", str(error)) from None
    except auth.Forbidden as error:
        metrics.AUTH_FAILURES.labels("role").inc()
        raise fail(403, "forbidden", str(error)) from None


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class ToolCall(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    args: dict[str, Any] = Field(default_factory=dict)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/login")
def login(body: Login):
    expected = USERS.get(body.username, secrets.token_hex(24))  # tên lạ vẫn so sánh, để thời gian trả lời như nhau
    if not secrets.compare_digest(body.password.encode(), expected.encode()) or body.username not in USERS:
        raise fail(401, "unauthorized", "sai tên đăng nhập hoặc mật khẩu")
    return {"access_token": auth.issue(body.username, body.username, TOKEN_TTL), "token_type": "bearer", "role": body.username}


@app.post("/tools/call")
async def call_tool(body: ToolCall, caller=Depends(user), traceparent: str | None = Header(None)):
    claims, token = caller
    if body.tool not in auth.TOOL_ROLES:
        raise fail(404, "unknown_tool", "không có công cụ này")
    if not auth.allowed(claims["role"], body.tool):
        metrics.DENIED.labels(body.tool, claims["role"]).inc()
        raise fail(403, "forbidden", f"vai trò {claims['role']} không được dùng {body.tool}")
    if body.tool == "create_credit_request":
        # Đường này không có bước người duyệt. CP5 gọi gateway.call() sau khi /chat/resume được xác nhận.
        raise fail(409, "approval_required", "tạo yêu cầu hạn mức phải qua bước xác nhận của người duyệt")
    if body.tool not in gateway.SERVERS:
        raise fail(501, "not_implemented", f"{body.tool} chưa có ở chặng này")
    outcome = "error"
    try:
        result = await gateway.call(body.tool, body.args, token, traceparent)
        outcome = "ok"
        return {"tool": body.tool, "result": result}
    except ToolCallError as error:
        if STATUS[error.code] < 500:
            outcome = "rejected"
        raise fail(STATUS[error.code], error.code, str(error)) from None
    finally:
        CALLS.labels(body.tool, outcome).inc()


@app.get("/metrics")
def prometheus(authorization: str | None = Header(None)):
    """Nhận METRICS_TOKEN (dành cho Prometheus) hoặc JWT hợp lệ bất kỳ."""
    if not (METRICS_TOKEN and secrets.compare_digest((authorization or "").encode(), f"Bearer {METRICS_TOKEN}".encode())):
        user(authorization)
    return Response(metrics.render(), headers={"Content-Type": metrics.CONTENT_TYPE})
