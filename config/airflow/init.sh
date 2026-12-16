#!/bin/bash
# Chuẩn bị Airflow ở mỗi lần make up: nâng cấp bảng metadata rồi đặt tài khoản quản trị. Chạy lại được trên volume cũ.
set -euo pipefail
airflow db migrate
python /config/admin_user.py
