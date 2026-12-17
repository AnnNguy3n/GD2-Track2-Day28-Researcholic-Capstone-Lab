"""Khóa và token chỉ dùng trong unit test. Nạp module này trước các module đọc biến môi trường."""
import asyncio
import base64
import json
import os
import time

SECRET = "khoa-chi-dung-trong-unit-test-0123456789"
METRICS = "metrics-chi-dung-trong-unit-test"
os.environ.update(JWT_SECRET=SECRET, METRICS_TOKEN=METRICS, A2A_TOKEN="a2a-chi-dung-trong-unit-test", SANDBOX_TOKEN="sandbox-chi-dung-trong-unit-test",
                  SANDBOX_IMAGE="python:3.12-slim@sha256:" + "0" * 64,
                  ANALYST_PASSWORD="mat-khau-analyst", VIEWER_PASSWORD="mat-khau-viewer", PIPELINE_TOKEN="pipeline-test", LITELLM_API_KEY="sk-unit")

import httpx2  # noqa: E402
import jwt  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from day28_common import auth  # noqa: E402


def claims(**changes):
    now = int(time.time())
    base = {"iss": auth.ISSUER, "sub": "an", "role": "analyst", "iat": now, "exp": now + 60}
    return {key: value for key, value in (base | changes).items() if value is not None}


def bad_tokens():
    """{tên ca: token}. Mọi token ở đây đều phải bị từ chối."""
    sign = lambda body, key=SECRET, algorithm="HS256": jwt.encode(body, key, algorithm)  # noqa: E731
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()  # noqa: E731
    good = sign(claims())
    return {
        "sai chữ ký": sign(claims(), "khoa-khac-" + "0" * 40),
        "sai issuer": sign(claims(iss="he-thong-khac")),
        "hết hạn": sign(claims(iat=int(time.time()) - 120, exp=int(time.time()) - 60)),
        "alg none": f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(claims())}.",
        "HS512": sign(claims(), SECRET * 2, "HS512"),
        "HS512 đúng khóa": sign(claims(), SECRET, "HS512"),
        "sửa role, giữ chữ ký cũ": f"{good.split('.')[0]}.{part(claims(role='admin'))}.{good.split('.')[2]}",
        "chuỗi bất kỳ": "khong-phai-jwt",
        "sub rỗng": sign(claims(sub=" ")),
        **{f"thiếu {name}": sign(claims(**{name: None})) for name in auth.CLAIMS},
    }


def mcp_call(app, steps, token, **headers):
    """Chạy client MCP thật với ứng dụng ASGI trong bộ nhớ. steps: hàm nhận client, trả coroutine."""
    async def run():
        async with app.app.router.lifespan_context(app.app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, headers={"Authorization": f"Bearer {token}", **headers}) as http:
                async with Client(streamable_http_client("http://localhost:8000/mcp", http_client=http), mode="legacy") as client:
                    return await steps(client)
    return asyncio.run(run())
