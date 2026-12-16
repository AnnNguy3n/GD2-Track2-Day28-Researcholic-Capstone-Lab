# Dùng chung cho agent-api, research-agent và ba MCP server. Lớp cài thư viện giống nhau nên chỉ phải build một lần.
# Build từ thư mục gốc của repo: docker build -f services/Dockerfile --build-arg SERVICE=mcp_data .
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY services/requirements.txt .
RUN pip install --no-cache-dir --no-deps -r requirements.txt && pip check
COPY libs/day28_common ./day28_common

ARG SERVICE
ENV SERVICE=${SERVICE}
COPY services/${SERVICE} ./${SERVICE}

USER 10001
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn $SERVICE.main:app --host 0.0.0.0 --port 8000 --no-server-header --no-access-log"]
