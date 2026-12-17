"""Sinh .env (quyền 600). Giữ nguyên giá trị đã có, chỉ bổ sung biến thiếu hoặc rỗng. Không in giá trị nào."""
import base64
import os
import secrets
import tempfile

from common import ENV_FILE, die, read_env


def random_hex():
    return secrets.token_hex(24)


def sk():  # LiteLLM bắt buộc key có tiền tố sk-
    return "sk-" + secrets.token_hex(24)


def fernet():  # Airflow cần đúng 32 byte viết theo base64 dùng cho URL
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


GENERATORS = {
    # Postgres
    "PG_ADMIN_PASSWORD": random_hex,
    "CDC_PASSWORD": random_hex,
    "INGEST_DB_PASSWORD": random_hex,
    "APP_DB_PASSWORD": random_hex,
    "AIRFLOW_DB_PASSWORD": random_hex,
    "LITELLM_DB_PASSWORD": random_hex,
    "LANGFUSE_DB_PASSWORD": random_hex,
    "AGENT_DB_PASSWORD": random_hex,
    # Lưu trữ và gateway
    "MINIO_ROOT_PASSWORD": random_hex,
    "QDRANT_API_KEY": random_hex,
    "LITELLM_MASTER_KEY": sk,
    "LITELLM_KEY_AGENT_API": sk,
    "LITELLM_KEY_RESEARCH_AGENT": sk,
    "LITELLM_KEY_PIPELINE": sk,
    "LITELLM_KEY_MCP_KNOWLEDGE": sk,
    # Airflow và kho lake (CP3)
    "AIRFLOW_FERNET_KEY": fernet,
    "AIRFLOW_WEBSERVER_SECRET_KEY": random_hex,
    "AIRFLOW_ADMIN_PASSWORD": random_hex,
    "LAKE_SECRET_KEY": random_hex,
    # Ứng dụng (CP3 đến CP5)
    "JWT_SECRET": random_hex,
    "PIPELINE_TOKEN": random_hex,
    "SANDBOX_TOKEN": random_hex,
    "A2A_TOKEN": random_hex,
    "ANALYST_PASSWORD": random_hex,
    "VIEWER_PASSWORD": random_hex,
    "METRICS_TOKEN": random_hex,
    # Quan sát (CP6)
    "REDIS_PASSWORD": random_hex,
    "CLICKHOUSE_PASSWORD": random_hex,
    "GRAFANA_ADMIN_PASSWORD": random_hex,
    "LANGFUSE_NEXTAUTH_SECRET": random_hex,
    "LANGFUSE_SALT": random_hex,
    "LANGFUSE_ENCRYPTION_KEY": lambda: secrets.token_hex(32),  # bắt buộc đúng 64 ký tự hex
    "LANGFUSE_PUBLIC_KEY": lambda: "pk-lf-" + secrets.token_hex(16),
    "LANGFUSE_SECRET_KEY": lambda: "sk-lf-" + secrets.token_hex(16),
    "LANGFUSE_ADMIN_PASSWORD": random_hex,
    "LANGFUSE_S3_SECRET_KEY": random_hex,
}


def ensure_env():
    """Trả danh sách tên biến vừa được sinh."""
    target = ENV_FILE.resolve()
    current = read_env(target)
    if current.get("LLM_API_KEY"):
        die("LLM_API_KEY đang nằm trong .env. Chuyển sang .llm.env rồi xóa khỏi .env, chỉ LiteLLM được đọc khóa này.")
    weak = [name for name in GENERATORS if 0 < len(current.get(name, "")) < 24]
    if weak:
        print(f"CẢNH BÁO: giá trị có sẵn ngắn hơn 24 ký tự, script giữ nguyên: {', '.join(weak)}")

    missing = [name for name in GENERATORS if not current.get(name)]
    if not missing:
        if target.stat().st_mode & 0o077:
            target.chmod(0o600)
        return []

    lines = target.read_text(encoding="utf-8").splitlines() if target.exists() else [
        "# Do scripts/init_env.py sinh. KHÔNG commit. Khóa của nhà cung cấp LLM nằm riêng trong .llm.env.",
    ]
    # Bỏ dòng rỗng giá trị của biến sắp sinh để không có hai dòng cùng tên.
    lines = [line for line in lines if line.split("=", 1)[0].strip() not in missing]
    lines += [f"{name}={GENERATORS[name]()}" for name in missing]

    # Ghi tệp tạm (mkstemp tạo quyền 600) rồi đổi tên, nên lỗi giữa chừng không làm hỏng .env cũ.
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".env")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise
    return missing


if __name__ == "__main__":
    created = ensure_env()
    print(f".env: đã sinh {len(created)} biến ({', '.join(created)})" if created else ".env: đã đủ, không đổi gì")
