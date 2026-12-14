# Chuẩn bị trên laptop (CP0)

## Yêu cầu máy

| Mục | Tối thiểu |
|---|---|
| RAM | 16 GiB (Docker Desktop cấp >= 12 GiB), đo thực tế hệ chạy ~9 GiB |
| CPU / đĩa | 6 nhân cấp cho Docker, 40 GiB trống |
| Phần mềm | Docker Desktop (hoặc Docker Engine) có `docker compose` v2, `git`, `make`, Python 3.11+ (cho bộ test/tiện ích của nhóm), `curl`, `jq` |
| Mạng | Kéo image lần đầu ~6–8 GiB; cần Internet tới OpenRouter khi chạy agent |

Không cần GPU. Không chạy mô hình cục bộ (không llama.cpp).

## Nếu laptop không đủ chạy 21 container cùng lúc

Chia compose theo **profile**: `core` (postgres, kafka, minio, qdrant) -> `data` (connect, airflow, pipeline) -> `agents` (litellm, mcp, agent-api, ...) -> `observability` (prometheus, grafana, langfuse...). Mỗi người bật phần mình làm. Khi tích hợp, **một máy mạnh nhất** của nhóm chạy toàn bộ để chụp bằng chứng. Hạ giới hạn ClickHouse/Airflow là chấp nhận được nếu ghi trong báo cáo.

## Việc phải làm trước buổi học

1. Cài Docker, cấp RAM/CPU như trên; `docker run hello-world`.
2. Kéo trước các image trong [docs/SERVICES.md](../docs/SERVICES.md) (`docker pull ...`) để khỏi mất thời gian trên lớp.
3. Nhận khóa mô hình từ giảng viên, đặt vào `.openrouter.env` (`chmod 600`), chắc chắn file nằm trong `.gitignore`.
4. Tạo repo công khai của nhóm từ repo này, mời thành viên, điền [TEAM.md](../TEAM.md).
5. Kiểm tra gVisor: Linux có thể cài `runsc`; **macOS/Windows (Docker Desktop) không dùng được** -> dùng `runc` + cờ cứng hóa (xem TROUBLESHOOTING). Ghi quyết định vào báo cáo.

## Quy ước

- Compose project `vin-day28`; cổng host `127.0.0.1:28101-28116`; secret sinh bởi script `init-env` của nhóm (random, quyền 600).
- Một lệnh `make up` dựng mọi thứ từ máy trống; chạy lại không hỏng.
- Commit nhỏ, PR có review; không commit file `.env*`.
