"""Khung chung của ba MCP server: xác thực từng request, kiểm quyền từng tool, lỗi có cấu trúc, /health và /metrics.

Thứ tự kiểm tra của một lời gọi tool: JWT (HTTP 401), tên tool, vai trò, tham số, rồi mới chạy tool.
Kiểm quyền trước tham số để người thiếu quyền không dò được tool nhận tham số gì.
"""
import json
import logging
import os
import re
import secrets
import time

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError
from starlette.responses import JSONResponse, Response

from . import auth, metrics

log = logging.getLogger("uvicorn.error")
CALLS = metrics.Counter("day28_mcp_tool_calls", "Số lời gọi tool theo kết quả", ["tool", "outcome"], registry=metrics.REGISTRY)
# ok, denied (thiếu quyền), rejected (tham số sai, không tìm thấy, xung đột), error (dịch vụ phía sau hoặc lỗi mã)
OUTCOMES = ("ok", "denied", "rejected", "error")
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}")


class ToolFailure(Exception):
    """Lỗi đã lường trước, thông điệp được phép trả cho người gọi."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def unavailable(what):
    return ToolFailure("unavailable", f"{what} tạm thời không phục vụ được, thử lại sau")


def failure(code, message):
    body = {"error": {"code": code, "message": message}}
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(body, ensure_ascii=False))], structured_content=body, is_error=True)


def describe(error: ValidationError):
    """Nêu tên tham số và lý do, không lặp lại giá trị người gọi gửi lên."""
    return "; ".join(f"{'.'.join(map(str, item['loc'])) or 'tham số'}: {item['msg']}" for item in error.errors(include_url=False, include_input=False))


class SecureServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        started = time.monotonic()
        headers = (context.headers if context else None) or {}
        outcome, role, result = "error", "?", None
        tools = {tool.name: tool for tool in self._tool_manager.list_tools()}
        label = name if name in tools else "unknown"
        try:
            claims = auth.verify(auth.bearer(headers.get("authorization")))
            role = claims["role"]
            if name not in tools:
                raise ToolFailure("unknown_tool", "không có công cụ này")
            if not auth.allowed(role, name):
                metrics.DENIED.labels(name, role).inc()
                outcome = "denied"
                return failure("forbidden", f"vai trò {role} không được dùng {name}")
            extra = sorted(set(arguments) - set(tools[name].parameters.get("properties", {})))
            if extra:  # bỏ qua âm thầm thì gõ sai tên bộ lọc sẽ trả nhầm dữ liệu
                raise ToolFailure("invalid_argument", f"tham số không hỗ trợ: {', '.join(extra)[:200]}")
            result = await super().call_tool(name, arguments, context)
            outcome = "ok"
            return result
        except auth.Unauthorized as error:
            outcome = "denied"
            return failure("unauthorized", str(error))
        except auth.Forbidden as error:
            outcome = "denied"
            return failure("forbidden", str(error))
        except ToolFailure as error:
            outcome = "error" if error.code == "unavailable" else "rejected"
            return failure(error.code, str(error))
        except ToolError as error:
            cause = error.__cause__
            if isinstance(cause, ToolFailure):
                outcome = "error" if cause.code == "unavailable" else "rejected"
                return failure(cause.code, str(cause))
            if isinstance(cause, ValidationError):
                outcome = "rejected"
                return failure("invalid_argument", describe(cause))
            log.error("tool %s lỗi ngoài dự kiến", name, exc_info=cause or error)
            return failure("internal", "lỗi nội bộ của máy chủ công cụ")
        finally:
            CALLS.labels(label, outcome).inc()
            trace = TRACEPARENT.fullmatch(headers.get("traceparent", ""))
            log.info("tool=%s role=%s outcome=%s ms=%d trace=%s", label, role, outcome, (time.monotonic() - started) * 1000, trace[1] if trace else "-")


class Authenticate:
    """Chặn ở tầng HTTP mọi request không có JWT hợp lệ, kể cả initialize và tools/list. Chỉ /health không cần token."""

    def __init__(self, app, metrics_token):
        self.app, self.metrics_token = app, metrics_token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            return await self.app(scope, receive, send)
        header = next((value.decode("latin-1") for key, value in scope["headers"] if key == b"authorization"), None)
        response = None
        try:
            token = auth.bearer(header)
            if not (scope["path"] == "/metrics" and same(token, self.metrics_token)):
                auth.verify(token)
        except auth.Unauthorized as error:
            metrics.AUTH_FAILURES.labels(error.reason).inc()
            response = JSONResponse({"error": {"code": "unauthorized", "message": str(error)}}, 401, {"WWW-Authenticate": "Bearer"})
        except auth.Forbidden as error:
            metrics.AUTH_FAILURES.labels("role").inc()
            response = JSONResponse({"error": {"code": "forbidden", "message": str(error)}}, 403)
        await (response or self.app)(scope, receive, send)


def same(a, b):
    return bool(b) and secrets.compare_digest(a.encode(), b.encode())


def build(name, instructions, tools):
    """Trả ứng dụng ASGI. name là tên dịch vụ trong mạng Docker, dùng luôn để giới hạn header Host."""
    auth.require_secret()  # thiếu khóa thì dừng ngay lúc khởi động, không đợi tới request đầu
    server = SecureServer(name, instructions=instructions, log_level="WARNING")
    for tool in tools:
        server.add_tool(tool)
        for outcome in OUTCOMES:
            CALLS.labels(tool.__name__, outcome)
    metrics.setup([tool.__name__ for tool in tools])

    @server.custom_route("/health", methods=["GET"])
    async def health(request):
        return JSONResponse({"status": "ok"})

    @server.custom_route("/metrics", methods=["GET"])
    async def prometheus(request):
        return Response(metrics.render(), headers={"Content-Type": metrics.CONTENT_TYPE})

    # Không giữ phiên: mỗi request mang JWT riêng nên không có phiên nào để lẫn quyền giữa hai người dùng.
    app = server.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=64 * 1024, transport_security=TransportSecuritySettings(
        allowed_hosts=[f"{name}:*", "127.0.0.1:*", "localhost:*"], allowed_origins=[]))
    return Authenticate(app, os.environ.get("METRICS_TOKEN", ""))
