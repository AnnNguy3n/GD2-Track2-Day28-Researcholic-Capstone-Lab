# CP1 – Dựng và kiểm tra năm dịch vụ lõi

Ở CP1, em phụ trách ghép phần Postgres của Hưng và phần LiteLLM của Lâm vào cấu hình Docker Compose của nhóm. Điều em muốn kiểm tra sau khi cả năm dịch vụ chạy được là liệu nhóm có thể dừng hệ thống, mở lại và tiếp tục dùng dữ liệu cũ hay không.

Em ghi thử dữ liệu vào Postgres, MinIO và Qdrant, chạy lại `make up`, rồi dừng và khởi động lại cả hệ thống. Em đọc lại được dữ liệu ở cả ba nơi. Tệp `.env`, các khóa LiteLLM và 10 tệp của mô hình embedding cũng giữ nguyên.

## 1. Kết quả chạy trên máy của em

Ngày 16/12/2026, em tạo một bản clone cục bộ từ commit `7217ef6` và chép thêm phần kiểm thử đang làm trên nhánh `integration-cp1`. Lúc chạy, em chưa commit phần này. Em dùng một project Compose riêng với các volume trống để tránh ảnh hưởng đến dữ liệu đang có trên máy.

Máy đã có sẵn các image từ CP0. Em mất 14,4 giây để tải mô hình bằng `make models` và thêm 37,7 giây để chạy `make up`. Hai số đo này chưa tính thời gian tải image trên máy mới.

| Lệnh | Nội dung em kiểm tra | Đạt | Lỗi | Bỏ qua |
|---|---|---:|---:|---:|
| `make verify` | Trạng thái dịch vụ, mạng, cổng, RAM và cấu hình | 75 | 0 | 0 |
| `make test` | Quyền truy cập, đọc ghi dữ liệu, embedding và chat | 75 | 0 | 3 |
| `make test-restart` | Dữ liệu và cấu hình sau khi khởi động lại | 21 | 0 | 0 |

Ba mục bỏ qua đều liên quan đến quyền trên các bảng `crm.accounts`, `erp.orders` và `erp.credit_requests`. Nhóm sẽ tạo ba bảng này ở CP2. Trong lần chạy này, em đã thử phân quyền trên các bảng cùng tên trong một cơ sở dữ liệu tạm.

Em gửi ba câu tiếng Việt qua alias `embed` và nhận được ba vector, mỗi vector có 384 chiều. Độ tương đồng cosine của hai câu gần nghĩa là 0,536, còn của cặp câu khác nghĩa là −0,022. Đây mới là một ví dụ nhỏ. Nhóm sẽ kiểm tra thêm với tài liệu chính sách ở CP3.

Với alias `llm`, em gửi một câu hỏi qua khóa của `agent-api`. LiteLLM ghi nhận 60 token và chi phí 0,0000204 USD cho lượt chat này. Em lưu kết quả từng phép thử trong [nhật ký CP1](../evidence/cp1-core.txt).

## 2. Cách chạy lại

Sau khi nhóm gộp phần tích hợp vào `main`, các bạn có thể chạy lại từ bản clone mới. Máy cần Docker với Compose từ 2.24, Git, Make, curl và Python từ 3.11. Các script CP1 chỉ dùng thư viện chuẩn của Python.

```bash
git clone https://github.com/AnnNguy3n/GD2-Track2-Day28-Researcholic-Capstone-Lab.git
cd GD2-Track2-Day28-Researcholic-Capstone-Lab
touch .llm.env && chmod 600 .llm.env
```

Trước khi chạy tiếp, mỗi bạn mở `.llm.env` trên máy mình, điền tên mô hình vào `LLM_MODEL` và khóa của nhà cung cấp vào `LLM_API_KEY`. Chỉ LiteLLM nhận tệp này. Em đã thử với `gpt-6-luna` của OpenAI. Khi đổi mô hình hoặc nhà cung cấp, nhóm sửa hai biến trên rồi chạy lại `make up`.

```bash
make up
make status
make verify
make test
make test-restart
```

Lần đầu chạy, `make up` tự tạo `.env`, tải mô hình nếu còn thiếu và chờ các dịch vụ sẵn sàng. Em giữ lại `.env` cùng với các volume vì nếu tạo lại tệp này, mật khẩu mới có thể không khớp với mật khẩu Postgres đang dùng. Cả `.env` và `.llm.env` đều được Git bỏ qua.

Makefile ưu tiên `.venv/bin/python` rồi mới tìm `python3`. Trên máy có nhiều bản Python, em có thể chọn bản cần dùng bằng cách thêm `PYTHON=/đường/dẫn/python3.12` sau lệnh `make`.

| Khi cần | Lệnh |
|---|---|
| Chạy Postgres, MinIO và Qdrant mà chưa cần khóa LLM | `make up PROFILES=core` |
| Chạy Postgres, vLLM và LiteLLM | `make up PROFILES=agents` |
| Tải hoặc kiểm tra riêng mô hình embedding | `make models` |
| Kiểm tra trạng thái và RAM của từng dịch vụ | `make status` |
| Áp lại quyền Postgres sau khi tạo bảng | `make db-init` |
| Bỏ lượt chat tính phí khi thử lại | `SKIP_CHAT=1 make test` |
| Dừng các dịch vụ và giữ lại volume | `make stop` |

Em chạy các bài kiểm thử tích hợp khi đã bật đủ năm dịch vụ. Riêng `make test-restart` sẽ dừng cả hệ thống trong lúc kiểm tra. Ở CP1, `make test` chỉ kiểm tra phần hạ tầng. Đến CP7, Hùng sẽ tích hợp [10 tình huống kiểm thử trợ lý](../tests/ACCEPTANCE.md) vào lệnh này.

## 3. Cấu hình nhóm đang dùng

### Dịch vụ và bộ nhớ

Em ghi lại lượng RAM ngay sau khi khởi động bằng `make status`. Mức dùng có thể thay đổi khi nhóm nạp dữ liệu và chạy thêm dịch vụ. Các cổng mở trên máy đều gắn với `127.0.0.1`.

| Dịch vụ | Cổng trên máy | Mạng Docker | RAM lúc đo | Giới hạn |
|---|---|---|---:|---:|
| Postgres | Không mở | `core-net` | 85,46 MiB | 1 GiB |
| MinIO | 28103 (API), 28104 (giao diện) | `core-net` | 96,28 MiB | 0,8 GiB |
| Qdrant | 28107 | `core-net` | 235,9 MiB | 1 GiB |
| vLLM embedding | Không mở | `models` | 3,436 GiB | 5 GiB |
| LiteLLM | 28108 | `core-net`, `agents-net`, `models` | 1 018 MiB | 2 GiB |

Khi xem trạng thái, em còn thấy ba container `postgres-init`, `minio-init` và `litellm-init` đã dừng với mã thoát 0. Cả ba đã làm xong việc khởi tạo nên nhóm chỉ tính năm dịch vụ chạy thường trực ở chặng này.

### Postgres và lưu trữ

Hưng chia các câu lệnh SQL thành [bốn tệp](../config/postgres/sql/) để nhóm có thể cập nhật quyền mà vẫn giữ dữ liệu. Trong database `capstone`, `cdc` đọc dữ liệu nguồn, `ingest` ghi vào schema `serving`, còn `agent_app` đọc dữ liệu phục vụ trợ lý. Quyền ghi yêu cầu hạn mức được cấp riêng sau khi có bảng ở CP2.

Từ CP0, nhóm không kéo được image MinIO gốc nên em dùng `pgsty/silo` theo lựa chọn tương thích S3 trong [đặc tả dịch vụ](SERVICES.md). Em giữ tên dịch vụ là `minio` và tạo ba bucket `lake`, `artifacts`, `langfuse`. Nhóm còn phải thử đọc ghi Delta và lưu dữ liệu Langfuse trên Silo ở các chặng sau.

Image Qdrant thiếu curl nên em dùng `/dev/tcp` của Bash để kiểm tra cổng trong container. Từ máy của em, `make up` kiểm tra thêm `/readyz`, còn `make verify` thử truy cập API khi có và khi thiếu khóa.

### Mô hình và khóa LiteLLM

Lâm dùng `paraphrase-multilingual-MiniLM-L12-v2` với phiên bản bắt đầu bằng `e8f8c211`. Bộ tệp có dung lượng khoảng 462 MiB. Khi chạy lại, script so mã SHA-256 với [danh sách tệp của mô hình](../config/litellm/embedding-model.json) và chỉ tải những tệp còn thiếu hoặc sai mã.

Nhóm giữ khóa quản trị cho việc cấu hình LiteLLM và cấp khóa riêng cho từng dịch vụ. Hạn mức trong bảng được cộng dồn, không tự đặt lại mỗi tháng.

| Dịch vụ | Biến trong `.env` | Alias được gọi | Hạn mức |
|---|---|---|---:|
| `agent-api` | `LITELLM_KEY_AGENT_API` | `llm` | 1 USD |
| `research-agent` | `LITELLM_KEY_RESEARCH_AGENT` | `llm` | 0,5 USD |
| `pipeline` | `LITELLM_KEY_PIPELINE` | `embed` | 0,1 USD |
| `mcp-knowledge` | `LITELLM_KEY_MCP_KNOWLEDGE` | `embed` | 0,1 USD |

Em dùng một khóa tạm đã vượt hạn mức để gọi `llm`. LiteLLM trả HTTP 422 với lỗi `budget_exceeded`. Với `embed`, chi phí bằng 0 nên LiteLLM bỏ qua bước xét ngân sách. Em thử dùng khóa của `pipeline` để gọi `llm` và bị từ chối đúng như cấu hình.

Khi đổi hạn mức, nhóm cần sửa cả [script đăng ký khóa](../config/litellm/register_keys.py) và bảng `KEYS` trong [bài kiểm thử Gateway](../tests/cp1/gateway.py), rồi chạy lại `make up`.

## 4. Những lỗi nhóm gặp khi chạy thử

Trong các lần chạy trước khi tích hợp, nhóm gặp một số lỗi mà em ghi lại dưới đây để các bạn tiện đối chiếu khi dựng trên máy khác.

| Hiện tượng | Nguyên nhân | Cách nhóm xử lý |
|---|---|---|
| vLLM khởi động lại liên tục khi đặt độ dài 512 token | Mô hình khai báo `max_seq_length=128` dù kiến trúc có 512 vị trí | Bật `VLLM_ALLOW_LONG_MAX_MODEL_LEN` để vLLM nhận đầu vào dài hơn 128 token |
| vLLM báo thiếu bộ nhớ ở `/dev/shm` | vLLM cần 160 MiB, trong khi Docker cấp 64 MiB | Đặt `shm_size: 512m` |
| Sửa `config.yaml` rồi chạy `make up` nhưng LiteLLM vẫn dùng cấu hình cũ | Compose không tự khởi động lại container khi nội dung tệp được mount thay đổi | Cho `scripts/up.py` so thời điểm sửa tệp với lúc container khởi động để biết khi nào cần chạy lại |
| Đọc `/metrics/` của LiteLLM bị lỗi 401 | Phiên bản 1.111.0 mặc định yêu cầu khóa | Đặt `require_auth_for_metrics_endpoint: false` để Prometheus đọc được số liệu mà không cần giữ khóa quản trị |
| Docker tạo năm volume dù nhóm chỉ khai báo ba | Hai tác vụ khởi tạo kế thừa `VOLUME` từ image Postgres và Silo | Dùng `tmpfs` cho các đường dẫn đó và thêm bước đếm volume vào `make verify` |
| `make status` không đọc được trạng thái container | Mẫu lệnh Docker dùng sai tên trường ID | Sửa `.Id` thành `.ID` |

Khi kiểm tra `/metrics/`, em thấy tên khóa và số liệu chi tiêu. Bộ test không tìm thấy giá trị khóa trong phản hồi. Vì đường dẫn này cho phép đọc mà không cần đăng nhập, nhóm chỉ mở cổng LiteLLM trên địa chỉ cục bộ của máy.

Khi một dịch vụ không khởi động được, em dùng `make status` để tìm tên dịch vụ rồi xem log, chẳng hạn `docker compose logs litellm`. Trước khi chia sẻ log, em kiểm tra và che mật khẩu, khóa và chuỗi kết nối. Đầu ra đầy đủ của `docker compose config` và `docker inspect` có thể chứa các giá trị này.

## 5. Việc cần kiểm tra tiếp ở CP2 và CP3

Ở CP2, em sẽ cùng Hưng kiểm tra lại quyền trên dữ liệu thật theo thứ tự sau.

1. Tạo các bảng nguồn bằng role `postgres` vì quyền mặc định của `cdc`, `agent_app` và `ingest` gắn với role tạo bảng.
2. Chạy `make db-init` sau khi tạo `erp.credit_requests` để cấp riêng quyền `INSERT` cho `agent_app`.
3. Bật đủ năm dịch vụ rồi chạy `SKIP_CHAT=1 make test`. Bộ test dùng `has_table_privilege` để kiểm tra `SELECT`, `INSERT`, `UPDATE`, `DELETE` và `TRUNCATE` trên từng bảng nguồn. Cả `cdc` và `agent_app` phải đọc được ba bảng. Trong các quyền ghi đã kiểm tra, chỉ `agent_app` được thêm dòng vào `erp.credit_requests`. Nếu còn mục kiểm tra quyền bị bỏ qua, em sẽ kiểm tra lại tên bảng và schema.
4. Tạo publication `day28_publication` bằng `postgres`. Em đã thử tạo logical replication slot bằng `cdc` thành công, nhưng role này không sở hữu các bảng nguồn.

Khi thêm `register-cdc` vào Compose, nhóm có thể dùng lại `*oneshot` để `make up` chờ tác vụ kết thúc với mã 0. Nếu image khai báo `VOLUME`, em sẽ kiểm tra xem tác vụ có tạo thêm volume ẩn danh hay không. Với mỗi biến bí mật mới, nhóm thêm cách sinh giá trị vào `GENERATORS` trong `scripts/init_env.py` và chỉ ghi tên biến trong `.env.example`.

Ở CP3, `pipeline` và `mcp-knowledge` sẽ dùng khóa riêng để gọi `http://litellm:4000/v1/embeddings` với model `embed`. Trước khi chọn độ dài mỗi đoạn tài liệu, em và Lâm cần so sánh kết quả tìm kiếm với các đoạn ngắn và dài hơn 128 token.

Trong đợt này, em chưa thử trên máy amd64, chưa đổi nhà cung cấp LLM và chưa kiểm tra khả năng gọi công cụ qua `llm`.

## 6. Phân công và lịch sử tích hợp

| Phần việc | Người thực hiện | Commit và PR |
|---|---|---|
| Dựng khung Compose, Makefile và môi trường | An | `658d7de`, PR #2 do Hùng gộp ở `f1e0cc9` |
| Khởi tạo Postgres và kiểm tra quyền | Hưng | `aec91db`, PR #3 do An gộp ở `c971a3a` |
| Chuyển năm tệp từ `conffig/` sang `config/postgres/` cho đúng đường dẫn trong Compose | An | `9449aad` |
| Cấu hình LiteLLM, mô hình embedding và khóa cho từng dịch vụ | Lâm | `b4157d3`, PR #4 do Duyệt gộp ở `7217ef6` |

Sau khi Duyệt gộp PR #4, em ghép các bài kiểm thử vào cùng một lệnh chạy, bổ sung phần kiểm tra quyền trên từng bảng nguồn và ghi lại kết quả trước và sau khi khởi động lại hệ thống.
