"""Tạo hoặc cập nhật tài khoản admin của giao diện Airflow. Chạy trong container airflow-init.

Mật khẩu lấy từ biến môi trường nên không nằm trên dòng lệnh. Đổi AIRFLOW_ADMIN_PASSWORD trong .env rồi make up là đủ.
Role Admin của Airflow có sẵn quyền xem, chạy mọi DAG và đọc log.
"""
import os

from airflow.providers.fab.auth_manager.cli_commands.utils import get_application_builder

name, password = "admin", os.environ["AIRFLOW_ADMIN_PASSWORD"]
with get_application_builder() as builder:
    security = builder.sm
    user, role = security.find_user(username=name), security.find_role("Admin")
    if user is None:
        if not security.add_user(name, "Day28", "Admin", "admin@day28.invalid", role, password=password):
            raise SystemExit("airflow-init: không tạo được tài khoản admin")
        action = "đã tạo"
    else:
        security.reset_password(user.id, password)
        if role not in user.roles:
            user.roles.append(role)
            security.update_user(user)
        action = "đã có, đặt lại mật khẩu theo .env"
print(f"airflow-init: metadata đã cập nhật, tài khoản {name} {action}")
