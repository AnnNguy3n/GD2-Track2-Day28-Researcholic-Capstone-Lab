# TEAM

| Họ tên | MSSV | GitHub | Vai chính | Vai phụ |
|---|---|---|---|---|
| Nguyễn Hữu An | 2A202604024 | annnguy3n | Platform | Tích hợp và báo cáo |
| Trần Cảnh Hưng | 2A202603759 | danialtranz | Data | CDC |
| Lê Đức Trúc Lâm | 2A202603787 | truclamld | Gateway/Tools | Tài liệu và Qdrant |
| Hoàng Thế Duyệt | 2A202603980 | theduythg | Agent | Sandbox |
| Bùi Ngọc Hùng | 2A202603770 | ngochung1772k4 | Observability | Kiểm thử chấp nhận |

## Phạm vi phụ trách

- **An** quản lý Compose, mạng, volume, healthcheck, secret và Makefile. An tích hợp hệ thống, tổng hợp báo cáo và điều phối demo.
- **Hưng** thiết kế schema Postgres, sinh dữ liệu CRM/ERP, triển khai Debezium, Kafka, Airflow, Delta, contract và lineage. Hưng quản lý khung pipeline và DAG nghiệp vụ.
- **Lâm** phụ trách LiteLLM, embedding, JWT/RBAC, ba MCP server và A2A. Lâm soạn dữ liệu chính sách, triển khai DAG tài liệu và tìm kiếm có phân quyền trên Qdrant.
- **Duyệt** xây dựng Agent API, bộ nhớ, prompt, luồng phê duyệt, khóa idempotency và sandbox. Duyệt phối hợp với Lâm để kiểm tra ghi ERP không trùng.
- **Hùng** phụ trách Prometheus, SLO, Grafana, Langfuse và bộ kiểm thử cho `make test`. Hùng phối hợp với An kiểm chứng hệ thống từ bản clone sạch.

Mỗi thành viên viết kiểm thử, bổ sung metrics, lưu bằng chứng và viết phần báo cáo cho module mình phụ trách. Mỗi vai làm việc trên nhánh riêng và gửi Pull Request để thành viên khác review.

## Thay đổi cách làm từ CP4

Từ CP4, An làm và commit toàn bộ phần mã còn lại trên một nhánh cho mỗi chặng. Bảng vai trò ở trên và lịch sử CP0 đến CP3 giữ nguyên. Mỗi Pull Request vẫn cần một thành viên khác review theo [quy ước ở CP0](docs/CP0.md).
