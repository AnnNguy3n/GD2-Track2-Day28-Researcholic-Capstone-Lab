"""JWT và ma trận quyền theo docs/API-SPEC.md. Backend và từng MCP server đều tự gọi verify(), không tin lẫn nhau."""
import os
import time

import jwt

ISSUER = "vin-day28"
ALGORITHM = "HS256"
CLAIMS = ("iss", "sub", "role", "iat", "exp")
ROLES = ("viewer", "analyst", "admin", "research")

# Tool không có tên ở đây thì không vai trò nào gọi được.
TOOL_ROLES = {
    "describe_dataset": {"viewer", "analyst", "admin", "research"},
    "read_crm": {"viewer", "analyst", "admin"},
    "read_erp": {"analyst", "admin"},
    "query_gold": {"viewer", "analyst", "admin"},
    "get_lineage": {"viewer", "analyst", "admin"},
    "search_documents": {"viewer", "analyst", "admin", "research"},
    "get_document": {"viewer", "analyst", "admin", "research"},
    "create_credit_request": {"analyst", "admin"},
    "run_python": {"viewer", "analyst", "admin"},
    "ask_research_agent": {"analyst", "admin"},
}

# Vai trò -> các min_role được đọc. Đặc tả không xếp bậc cho research, nên chỉ cho mức thấp nhất.
DOCUMENT_ROLES = {
    "viewer": ("viewer",),
    "research": ("viewer",),
    "analyst": ("viewer", "analyst"),
    "admin": ("viewer", "analyst", "admin"),
}


class Unauthorized(Exception):
    """Không biết người gọi là ai: thiếu token, sai chữ ký, sai issuer, hết hạn hoặc thiếu claim. HTTP 401."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


class Forbidden(Exception):
    """Biết người gọi là ai nhưng vai trò không được phép. HTTP 403."""


def require_secret():
    value = os.environ.get("JWT_SECRET", "")
    if len(value) < 32:
        raise RuntimeError("thiếu JWT_SECRET hoặc khóa ngắn hơn 32 ký tự")
    return value


def issue(sub, role, ttl):
    if role not in ROLES:
        raise ValueError(f"vai trò không hợp lệ: {role}")
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "sub": sub, "role": role, "iat": now, "exp": now + ttl}, require_secret(), ALGORITHM)


def verify(token):
    """Trả claims của token hợp lệ. Không tin trường alg trong header: chỉ nhận HS256."""
    try:
        claims = jwt.decode(token, require_secret(), algorithms=[ALGORITHM], issuer=ISSUER, options={"require": list(CLAIMS)})
    except jwt.ExpiredSignatureError:
        raise Unauthorized("expired", "token đã hết hạn") from None
    except jwt.InvalidTokenError:
        raise Unauthorized("invalid", "token không hợp lệ") from None
    if not isinstance(claims["sub"], str) or not claims["sub"].strip():
        raise Unauthorized("invalid", "token không hợp lệ")
    if not isinstance(claims["role"], str) or claims["role"] not in ROLES:
        raise Forbidden("vai trò trong token không được công nhận")
    return claims


def bearer(authorization):
    """Tách token khỏi header Authorization."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Unauthorized("missing", "thiếu Authorization: Bearer <token>")
    return token.strip()


def allowed(role, tool):
    return role in TOOL_ROLES.get(tool, ())
