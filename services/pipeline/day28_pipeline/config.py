"""Cấu hình đọc từ biến môi trường. Kết nối Postgres dùng các biến PG* chuẩn của libpq nên không khai báo ở đây."""
import os
from pathlib import Path

TOKEN = os.environ.get("PIPELINE_TOKEN", "")
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "")
LAKE_URI = os.environ.get("LAKE_URI", "s3://lake")
LAKE_ENDPOINT = os.environ.get("LAKE_ENDPOINT", "minio:9000")
LAKE_ACCESS_KEY = os.environ.get("LAKE_ACCESS_KEY", "")
LAKE_SECRET_KEY = os.environ.get("LAKE_SECRET_KEY", "")
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
CONTRACTS_DIR = Path(os.environ.get("CONTRACTS_DIR", "/contracts"))

# Mỗi commit Bronze chứa tối đa BRONZE_BATCH sự kiện. Một lượt gọi dừng sau BRONZE_SECONDS, phần còn lại để lượt sau.
BRONZE_BATCH = int(os.environ.get("BRONZE_BATCH", "2000"))
BRONZE_SECONDS = float(os.environ.get("BRONZE_SECONDS", "40"))
