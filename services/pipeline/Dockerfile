FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --no-deps -r requirements.txt && pip check
COPY day28_pipeline ./day28_pipeline
COPY tests ./tests

USER 10001
EXPOSE 8000
# Một tiến trình duy nhất, vì khóa tránh hai bước chạy chồng nhau nằm trong bộ nhớ (xem registry.py).
CMD ["uvicorn", "day28_pipeline.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
