# Trợ lý dữ liệu nội bộ – nhóm Researcholic

Bài capstone Day 28 của nhóm em. Đây là trợ lý trả lời bằng tiếng Việt về khách hàng, đơn hàng, hạn mức tín dụng và chính sách của một nhà phân phối thiết bị văn phòng. Trợ lý có thể đề xuất nâng hạn mức, nhưng chỉ ghi vào ERP sau khi người có quyền duyệt.

Cả hệ chạy bằng Docker Compose trên một laptop, gồm 22 container thường trực và 7 tác vụ khởi tạo. Dữ liệu đi từ PostgreSQL qua Debezium, Kafka và lakehouse Delta rồi mới tới câu trả lời. Kết quả, số đo và giới hạn nằm trong [báo cáo của nhóm](submission/REPORT.md).

![Tổng quan kiến trúc](assets/diagrams/overview.png)

## Chạy từ máy trống

Máy cần có:

- Docker với Compose từ 2.24, cấp ít nhất 12 GiB RAM và 6 CPU
- 40 GiB đĩa trống, có mạng để tải image và model ở lần đầu
- Git, Make, curl và Python từ 3.11. Các script chỉ dùng thư viện chuẩn, không phải cài thêm gói nào
- Khóa của một nhà cung cấp mô hình có hỗ trợ gọi công cụ

```bash
git clone https://github.com/AnnNguy3n/GD2-Track2-Day28-Researcholic-Capstone-Lab.git
cd GD2-Track2-Day28-Researcholic-Capstone-Lab
touch .llm.env && chmod 600 .llm.env
```

Mở `.llm.env` bằng trình soạn thảo và điền hai dòng dưới đây. Tên mô hình viết theo cách gọi của LiteLLM, ví dụ `gpt-...`, `anthropic/claude-...` hoặc `openrouter/<hãng>/<model>`.

```text
LLM_MODEL=
LLM_API_KEY=
```

```bash
make up
make test
```

`make up` tự sinh `.env` với mật khẩu ngẫu nhiên, tải model embedding khoảng 462 MiB vào `models/`, dựng các container theo thứ tự rồi chờ tới khi Gold đã công bố và 46 tài liệu đã vào Qdrant. Chạy lại lệnh này không làm mất dữ liệu. Trên máy của em, khi đã có sẵn image và model, lần dựng đầu mất 74 giây. Em chưa đo thời gian tải image trên máy mới. Cả hệ dùng khoảng 10,9 GiB RAM sau khi nghiệm thu, đo trên Docker được cấp 15,6 GiB.

Nếu `python3` trên máy cũ hơn 3.11, thêm đường dẫn Python vào lệnh, ví dụ `make up PYTHON=/duong/dan/python3.12`.

Muốn đổi mô hình hay nhà cung cấp, sửa hai dòng trong `.llm.env` rồi chạy lại `make up`. Nhóm em mới chạy thật với `gpt-6-luna`.

## `make test` kiểm gì

Lệnh này chạy đủ [10 ca chấp nhận](tests/ACCEPTANCE.md) bằng mô hình thật, mất khoảng 2 phút và **có tính phí**. Mỗi lượt của nhóm em tốn khoảng 0,004 đến 0,005 USD. Mỗi ca được đối chiếu với ba nguồn: công cụ đã gọi, nội dung câu trả lời so với dữ liệu đọc riêng, và tác dụng thật trong PostgreSQL cùng Langfuse.

| Mã thoát in ở cuối | Ý nghĩa |
|---:|---|
| 0 | Cả 10 ca đạt |
| 1 | Có ca rớt, thiếu trace, lộ bí mật hoặc hệ chưa sẵn sàng |
| 3 | Chưa chạy đủ 10 ca hoặc đang dùng mô hình mô phỏng |

Make báo mọi mã khác 0 thành lỗi 2, nên cần xem mã ở dòng cuối của bài test. Có thể đặt thêm các biến sau trước `make test`.

| Biến | Tác dụng |
|---|---|
| `RUN_BUDGET_USD=0.15` | Dừng trước câu hỏi có thể làm lượt chạy vượt số tiền này |
| `SKIP_CHAT=1` | Không gọi mô hình. Cả 10 ca được ghi là chưa chạy và lệnh trả lỗi |
| `CASES="4 7 10"` | Chỉ chạy vài ca khi sửa lỗi, không tính là nghiệm thu |
| `TEST_SEED=791729` | Chọn lại đúng khách và số tiền của một lượt cũ |

### Thử với dữ liệu khác

Trong một project Compose mới có volume trống, chạy `make up DATA_SEED=99` để sinh bộ CRM và ERP khác. Nếu trên máy đã có hệ đang chạy, cần để trống các cổng trong bảng bên dưới trước khi dựng project mới. Khi database đã có dữ liệu, bước nạp giữ nguyên dữ liệu cũ. Biến `TEST_SEED` chỉ thay đổi cách chọn tình huống trong bài test.

## Các lệnh khác

| Lệnh | Dùng khi | Tính phí |
|---|---|---|
| `make demo` | Xem một vòng trọn vẹn: sửa CRM, Gold lên phiên bản mới, hỏi, duyệt, kiểm ERP, mở trace | Có |
| `make verify` | Kiểm nhanh từng chặng CP1 đến CP6, khoảng 2 phút | Không |
| `make test-checks` | Thử riêng cách chấm của bộ 10 ca, dưới một giây. Cần `.env` do `make up` hoặc `make init-env` sinh | Không |
| `make test-regression` | Test tích hợp của từng chặng, ước khoảng 20 phút | Không |
| `make status` | Xem trạng thái và RAM | Không |
| `make stop` | Dừng hệ, giữ dữ liệu | Không |

`make help` liệt kê đầy đủ. Khi máy không đủ RAM, có thể bật từng phần: `make up PROFILES=core`, `make up PROFILES="core data"` hoặc `make up PROFILES="core data agents"`. Hai cách đầu không cần khóa mô hình. `make test` cần đủ bốn profile, tức là `make up` không kèm gì.

## Cổng và tài khoản

Mọi cổng chỉ mở trên `127.0.0.1`. Các dịch vụ không có trong bảng không mở cổng ra máy.

| Dịch vụ | Cổng | Đăng nhập |
|---|---:|---|
| agent-api | 28101 | `POST /auth/login` |
| Airflow | 28102 | `admin`, `AIRFLOW_ADMIN_PASSWORD` |
| MinIO API, giao diện | 28103, 28104 | `day28-admin`, `MINIO_ROOT_PASSWORD` |
| Grafana | 28105 | `admin`, `GRAFANA_ADMIN_PASSWORD` |
| Prometheus | 28106 | Không cần |
| Qdrant | 28107 | `QDRANT_API_KEY` |
| LiteLLM | 28108 | `LITELLM_MASTER_KEY` |
| Langfuse | 28109 | `admin@day28.local`, `LANGFUSE_ADMIN_PASSWORD` |
| research-agent | 28111 | `A2A_TOKEN`, riêng agent card đọc tự do |
| mcp-data, mcp-knowledge, mcp-actions | 28112, 28113, 28114 | JWT của người dùng |
| Kafka Connect | 28115 | Không cần |
| pipeline | 28116 | `PIPELINE_TOKEN` |

Các mật khẩu nằm trong `.env` trên máy chạy. File này và `.llm.env` đều được Git bỏ qua. Chỉ LiteLLM nhận khóa của nhà cung cấp.

Có hai tài khoản để hỏi trợ lý. `viewer` đọc CRM, Gold, tài liệu chung và chạy được Python trong sandbox. `analyst` đọc thêm ERP và tài liệu nội bộ, tạo và duyệt được yêu cầu nâng hạn mức. Mật khẩu là `VIEWER_PASSWORD` và `ANALYST_PASSWORD`.

## Thành viên

| Thành viên | Vai chính | Vai phụ |
|---|---|---|
| Nguyễn Hữu An | Platform | Tích hợp và báo cáo |
| Trần Cảnh Hưng | Data | CDC |
| Lê Đức Trúc Lâm | Gateway và công cụ | Tài liệu và Qdrant |
| Hoàng Thế Duyệt | Agent | Sandbox |
| Bùi Ngọc Hùng | Observability | Kiểm thử chấp nhận |

Đây là phân công ban đầu. Từ CP4, An viết và commit phần mã còn lại, theo [ghi chú trong TEAM.md](TEAM.md). Phần đóng góp theo lịch sử Git nằm ở mục 11 của [báo cáo](submission/REPORT.md).

## Tài liệu

- Nhật ký từng chặng: [CP0](docs/CP0.md), [CP1](docs/CP1.md), [CP2](docs/CP2.md), [CP3](docs/CP3.md), [CP4](docs/CP4.md), [CP5](docs/CP5.md), [CP6](docs/CP6.md), [CP7](docs/CP7.md). Bằng chứng thô ở [evidence/](evidence/).
- Đề bài: [chuẩn bị máy](guides/00-SETUP-LAPTOP.md), [các chặng](guides/PHASES.md), [kiến trúc](docs/ARCHITECTURE.md), [dịch vụ](docs/SERVICES.md), [dữ liệu](docs/DATA-SPEC.md), [API](docs/API-SPEC.md), [pseudocode](pseudocode/), [10 ca chấp nhận](tests/ACCEPTANCE.md), [rubric](RUBRIC.md), [cách nộp](SUBMISSION.md).
- Khi gặp lỗi lúc dựng: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

Khi trình bày, nhóm em dùng [kịch bản demo và câu hỏi vấn đáp](docs/DEMO.md).
