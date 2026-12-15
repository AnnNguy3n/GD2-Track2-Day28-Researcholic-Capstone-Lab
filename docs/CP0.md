# CP0 – Chuẩn bị bài lab

Ngày 15/12/2026, em kiểm tra máy theo [hướng dẫn chuẩn bị laptop](../guides/00-SETUP-LAPTOP.md). Nhóm chọn máy của em (An) làm máy tích hợp chính. Em sẽ chạy đủ 22 container trên máy này để kiểm thử toàn hệ thống và thu thập bằng chứng cho bài nộp.

## 1. Repo và thành viên

Em dùng [repo công khai của nhóm](https://github.com/AnnNguy3n/GD2-Track2-Day28-Researcholic-Capstone-Lab), fork từ bài lab của VinUni. Em đã kiểm tra được repo khi chưa đăng nhập. [TEAM.md](../TEAM.md) ghi vai chính và vai phụ của cả năm bạn. Theo cập nhật của nhóm, cả năm thành viên đã có quyền cộng tác.

## 2. Tự kiểm tra máy

Em chạy `docker run --rm hello-world` và nhận được dòng `Hello from Docker!`. Em cũng gọi thử địa chỉ API của OpenAI mà không gửi khóa. Máy kết nối được và máy chủ trả HTTP 401. Em sẽ kiểm tra gọi model bằng khóa thật qua LiteLLM ở CP1.

| Mục | Yêu cầu | Thực tế |
|---|---|---|
| RAM máy | 16 GiB | 64 GiB |
| Docker | ≥ 12 GiB, 6 CPU | 15,6 GiB, 10 CPU |
| Đĩa trống | 40 GiB | khoảng 860 GiB sau khi kéo image |
| Kiến trúc | | Apple M1 Max, macOS 15.8.4, Docker `linux/arm64` |
| Docker Engine, Compose | Compose v2 trở lên | 29.10.1, v5.8.1 |
| git, make, curl, jq | có | 2.39.5, 3.81, 8.7.1, 1.7.1 |
| Python | 3.11+ | `.venv` dùng 3.12.16, chưa cài thêm package |
| `docker run --rm hello-world` | chạy được | Đạt |
| Runtime container | | chỉ có `runc` |

Máy dùng GNU Make 3.81 nên em sẽ viết Makefile chạy được trên bản này, tránh dùng `.ONESHELL`. Khi chạy đủ 22 container, em sẽ đo RAM bằng `docker stats`. Mức 9–10 GiB trong [SERVICES](SERVICES.md) là số đo tham khảo của đề bài.

Khi làm việc trên máy cá nhân, Hưng, Lâm, Duyệt và Hùng sẽ chọn một hoặc nhiều profile của Docker Compose (`core`, `data`, `agents`, `observability`) phù hợp với cấu hình máy và phần việc của mình. Mỗi bạn chỉ cần chạy các dịch vụ mình phụ trách và những dịch vụ liên quan.

## 3. Image

Em đã đối chiếu 14 image có sẵn trên máy với danh sách dịch vụ. Cả 14 đều là bản `linux/arm64`. Bảng ghi 12 ký tự đầu của digest để các bạn đối chiếu khi cần. Trong đợt chuẩn bị, nhóm chỉ chạy thử riêng Silo và vLLM. Với các image còn lại, nhóm mới kiểm tra công cụ có sẵn để viết healthcheck.

| Service | Image | Digest (12 ký tự đầu) | Công cụ HTTP có sẵn |
|---|---|---|---|
| postgres | `pgvector/pgvector:pg16` | `e6d8e5e37ceb` | không (dùng `pg_isready`) |
| kafka | `apache/kafka:3.9.1` | `4ceccc577f03` | wget |
| connect, register-cdc | `quay.io/debezium/connect:3.2.0.Final` | `b79f70f10a4a` | curl |
| airflow, scheduler | `apache/airflow:2.11.1-python3.11` | `6ed29237628b` | curl |
| minio | `pgsty/silo:RELEASE.2026-12-07T07-00-00Z` | `03a0c8c46c8d` | curl |
| qdrant | `qdrant/qdrant:v1.20.3` | `688a2aad51c5` | không, chỉ có bash |
| vllm-embedding | `vllm/vllm-openai-cpu:v0.35.0` | `b7ab9181b53e` | curl, wget |
| litellm | `ghcr.io/berriai/litellm:v1.111.0` | `ce00096d0127` | không, có python3 |
| clickhouse | `clickhouse/clickhouse-server:25.8.33.6-alpine` | `87e0a5b72f54` | wget |
| redis | `redis:7.2.11-alpine` | `1a34bdba051e` | wget (dùng `redis-cli`) |
| langfuse-web | `langfuse/langfuse:3.227.1` | `314f4d79d676` | wget |
| langfuse-worker | `langfuse/langfuse-worker:3.227.1` | `02c87eda9a9c` | wget |
| prometheus | `prom/prometheus:v3.5.0` | `63805ebb8d2b` | wget |
| grafana | `grafana/grafana:12.1.1` | `a1701c218024` | curl, wget |

Ở các chặng sau, nhóm sẽ tự build pipeline, mcp-data, mcp-knowledge, mcp-actions, research-agent, sandbox-runner, agent-api. Image Python dùng để chạy code trong sandbox cũng chưa chọn và chưa kéo.

### MinIO

Em chọn `pgsty/silo:RELEASE.2026-12-07T07-00-00Z` cho service `minio` vì lần chuẩn bị trước nhóm không kéo được image MinIO gốc. [SERVICES](SERVICES.md) cho phép dùng image tương thích S3 có phiên bản cố định.

Khi chạy thử riêng với `server /data --console-address :9001`, nhóm truy cập được console và `/minio/health/live` (HTTP 200), tạo được ba bucket, ghi rồi đọc lại một object bằng `mc`. Truy cập ẩn danh trả 403. Nhóm còn phải kiểm tra dữ liệu sau khi khởi động lại với volume, rồi thử kết nối Delta và Langfuse.

### vLLM trên ARM64

Em chọn `vllm/vllm-openai-cpu:v0.35.0` bản arm64, không cần giả lập amd64.

Trong lần thử trước, nhóm dùng BERT 12 lớp với trọng số và tokenizer giả. Container chạy không mạng, mount chỉ đọc và giới hạn 5 GiB. Nhóm ghi nhận các kết quả sau.

- `/health` trả 200 sau khoảng 27 giây.
- `/v1/embeddings` với model `embed` nhận 2 chuỗi và trả 2 vector 384 chiều.
- RAM khoảng 2 GiB.

Phép thử này chỉ chứng minh server chạy được trên M1. Nhóm chưa kiểm chứng mô hình thật, chất lượng tìm kiếm tiếng Việt và đường gọi qua LiteLLM. CP1 phải kiểm tra vector từ mô hình thật. `make models` cần tải trọn bộ tệp của mô hình, gồm cả tokenizer và cấu hình pooling.

Nếu mô hình thật không chạy được, thay bằng một server khác hỗ trợ `/v1/embeddings` kiểu OpenAI, ví dụ Text Embeddings Inference. Phương án thay thế phải giữ alias `embed`, 384 chiều, mount chỉ đọc, chạy offline, chỉ đi qua LiteLLM, và được ghi vào báo cáo.

### Sandbox

Trên macOS, em chọn `runc` với đủ cờ cứng hóa trong [API-SPEC](API-SPEC.md#sandbox-runner-nội-bộ-bearer-sandbox_token), vì gVisor không chạy được trên Docker Desktop. API phải trả đúng runtime đang dùng.

Em sẽ ghi rủi ro này vào báo cáo. Khi sandbox-runner mount `docker.sock`, ai chiếm được runner sẽ điều khiển được Docker host. `runc` cũng dùng chung kernel với máy ảo Docker. Vì vậy hệ này chỉ phù hợp cho lab một người dùng. Runner không publish cổng và không cho người gọi chọn image, mount hay mạng.

## 4. Cấu hình LLM

Em đã kiểm tra `.llm.env` có quyền `600` và hai biến `LLM_MODEL`, `LLM_API_KEY` đều có giá trị. Git bỏ qua `.env`, `.llm.env`, `.venv/` và `models/`. Repo chỉ lưu mẫu `.env.example` với các giá trị trống. Ở CP1, em sẽ bổ sung tên biến cho Redis, ClickHouse, Grafana và Langfuse khi viết `init-env`.

Nhóm dùng chung tên biến `LLM_API_KEY` cho khóa của nhà cung cấp. Chỉ LiteLLM đọc khóa này. Với OpenAI, em giữ tên model GPT hiện có trong `LLM_MODEL`. Khi đổi nhà cung cấp, nhóm dùng tên model có tiền tố phù hợp với LiteLLM và thay khóa tương ứng. Các service khác dùng alias `llm` và virtual key riêng có giới hạn chi tiêu.

Em và Lâm còn cần kiểm tra ngân sách khoảng 5 USD, hạn mức chi tiêu bên nhà cung cấp và khả năng gọi công cụ, trả lời tiếng Việt, hỗ trợ ngữ cảnh ít nhất 32k token của model đã chọn.

## 5. Phân công và quy trình

Em chia nhánh theo vai trò trong [TEAM.md](../TEAM.md). Trong tên nhánh, nhóm thay `N` bằng số chặng đang làm. Mỗi bạn review phần của một bạn khác theo bảng dưới đây.

| Người | Vai | Nhánh | Người review |
|---|---|---|---|
| An | Platform, tích hợp, báo cáo | `platform-cp0`, sau đó `platform/cpN` | Hùng |
| Hưng | Data, CDC | `data/cpN` | An |
| Lâm | Gateway/Tools, tài liệu, Qdrant | `gateway/cpN` | Duyệt |
| Duyệt | Agent, sandbox | `agent/cpN` | Lâm |
| Hùng | Observability, kiểm thử chấp nhận | `observability/cpN` | Hưng |

Mỗi người tự tạo nhánh khi bắt đầu làm, commit bằng danh tính của mình và tự mở PR.

1. Tạo nhánh từ `main` mới nhất, commit nhỏ.
2. Mở PR vào `AnnNguy3n/...:main`. Repo là fork nên GitHub có thể chọn sẵn repo của VinUni làm đích. Em kiểm tra ô **base repository** trước khi tạo PR.
3. PR nêu cách kiểm tra, kết quả và bằng chứng. Cần ít nhất một người khác duyệt.
4. Gộp bằng merge commit để giữ lịch sử. Không squash, không force-push sau hạn nộp.
5. An điều phối thứ tự gộp. Thay đổi hợp đồng chung cần mọi bên liên quan duyệt.

### Phần giao nhau

| Phần | Đầu mối | Phối hợp |
|---|---|---|
| DAG tài liệu | Lâm | Hưng cung cấp khung pipeline và quy ước DAG |
| Idempotency | Lâm (mcp-actions, trả lại cùng mã) | Duyệt sinh khóa ở agent. Hưng đặt ràng buộc `UNIQUE` |
| JWT dùng chung | Lâm | Duyệt dùng ở agent-api |
| Metrics | Hùng (tên, scrape, SLO) | Chủ từng service tự phát metrics |
| `make test` | Hùng (nội dung test) | An phụ trách target và lần chạy từ bản clone sạch |
| Postgres | Hưng (schema, quyền, dữ liệu) | An phụ trách container, volume và thứ tự khởi tạo |

### Phụ thuộc giữa các chặng

| Chặng | Cần có trước | Đầu mối |
|---|---|---|
| CP1 Core | CP0 và key LLM cho phần chat | An, Lâm |
| CP2 Dữ liệu, CDC | Postgres của CP1 | Hưng |
| CP3 Lakehouse | CP2, MinIO, Qdrant, alias `embed` | Hưng, Lâm |
| CP4 Gateway, MCP, A2A | CP1 và CP3 để kiểm tra Gold và tài liệu thật | Lâm |
| CP5 Agent | CP3, CP4 | Duyệt |
| CP6 Quan sát | Metrics từ từng service, làm dần từ CP1 | Hùng |
| CP7 Tích hợp | CP1–CP6 | An, Hùng |

Điều kiện qua từng chặng nằm ở [PHASES](../guides/PHASES.md).

## 6. Cây thư mục

Em chia thư mục theo phần việc dưới đây. Nhóm chỉ tạo thư mục khi có tệp cần lưu.

```text
compose.yaml, Makefile        An
scripts/                      An     init-env, tải mô hình, chờ sẵn sàng
config/postgres/              Hưng
config/litellm/               Lâm
config/{prometheus,grafana}/  Hùng
airflow/dags/                 Hưng, Lâm viết DAG tài liệu
contracts/                    Hưng, Lâm viết phần tài liệu
data/generator/               Hưng
data/documents/               Lâm
libs/day28_common/            Lâm    JWT, vai trò, tiện ích metrics
services/pipeline/            Hưng, Lâm viết các bước docs_*
services/{mcp_data,mcp_knowledge,mcp_actions,research_agent}/   Lâm
services/{agent_api,sandbox_runner}/                            Duyệt
tests/acceptance/             Hùng
docs/, evidence/, submission/ người làm phần nào ghi phần đó, An tổng hợp
```

Tên service và container dùng `kebab-case`, module Python dùng `snake_case`, biến môi trường dùng `UPPER_SNAKE_CASE`. Test riêng của service đặt cạnh service đó.

## 7. Quy ước hạ tầng

Em dùng [SERVICES](SERVICES.md) và [ARCHITECTURE](ARCHITECTURE.md) để cấu hình Compose.

- Compose project là `vin-day28`. Hệ có 22 container thường trực. `register-cdc` chạy một lần, thoát mã 0 và không tính vào 22.
- Cổng lấy theo bảng trong [SERVICES](SERVICES.md), luôn bind `127.0.0.1`. Postgres, Kafka, vLLM, ClickHouse, Redis, langfuse-worker và sandbox-runner không publish cổng.
- Mỗi service có `mem_limit`. Em kiểm tra healthcheck của các service chạy thường trực và mã thoát của `register-cdc`. Mức RAM khởi điểm lấy theo SERVICES. Nếu hạ ClickHouse hoặc Airflow thì ghi vào báo cáo.
- Script chờ sẵn sàng do nhóm tự viết, vì `docker compose up --wait` có thể treo khi có service chạy một lần ([TROUBLESHOOTING](../TROUBLESHOOTING.md)).
- Volume có tên cho Postgres, Kafka, MinIO, Qdrant, ClickHouse, Redis, Prometheus, Grafana. `./models` là bind mount chỉ đọc.

| Network | Thành phần chính | Ghi chú |
|---|---|---|
| `core-net` | Postgres, Kafka, MinIO, Qdrant và các service dùng chúng | |
| `agents-net` | agent-api, LiteLLM, MCP, research-agent, pipeline | LiteLLM cần ra Internet |
| `obs-net` | Prometheus, Grafana, Langfuse, ClickHouse, Redis | |
| `sandbox-net` | sandbox-runner chỉ nối mạng này. agent-api gọi runner và Prometheus đọc metrics qua mạng này | `internal` |
| `models` | vllm-embedding, LiteLLM | `internal` |

Container tạm chạy code của người dùng không nối vào network nào.

### Makefile

Makefile có sáu target bắt buộc gồm `make models`, `make up`, `make test`, `make verify`, `make stop`, `make status`.

Giảng viên clone repo, tạo `.llm.env` bằng key riêng rồi chạy `make up && make test`. Em sẽ viết `make up` để thực hiện đủ các bước sau.

- Tự sinh `.env` nếu chưa có, không ghi đè tệp đã có.
- Tự gọi `make models` nếu thiếu mô hình.
- Khởi động theo thứ tự phụ thuộc và chờ sẵn sàng.
- Chạy lại được nhiều lần mà không hỏng dữ liệu hay đổi bí mật.

## 8. Hợp đồng dữ liệu và API

| Nội dung | Nguồn |
|---|---|
| Schema nguồn, quy mô, seed, tài liệu, contract, lineage | [DATA-SPEC](DATA-SPEC.md) |
| JWT, ma trận quyền, endpoint, MCP, A2A, sandbox, tên metrics | [API-SPEC](API-SPEC.md) |
| JWT kiểm ở cả backend và từng MCP server | [ARCHITECTURE](ARCHITECTURE.md#nguyên-tắc-thiết-kế-bắt-buộc) |
| 10 case và cách chấm | [ACCEPTANCE](../tests/ACCEPTANCE.md), [RUBRIC](../RUBRIC.md) |
| Thuật toán tham khảo | [pseudocode/](../pseudocode/) |

Em tính `confirmed_total_vnd` bằng tổng `amount_vnd` của các đơn có `status = 'confirmed'`. Số đơn xác nhận dùng cùng điều kiện. Đơn `paid` không được tính. [DATA-SPEC](DATA-SPEC.md#lakehouse-delta-trên-minio-bucket-lake) cho phép nhóm tự chọn. Định nghĩa này áp dụng cho Silver SQL, Gold, `serving.account_features`, câu trả lời của agent và bộ test. Điều kiện nâng hạn mức dựa trên đơn **đã thanh toán** là một chỉ số khác, không dùng thay cho nhau.

Seed cố định phải cho cùng kết quả, nhưng code phải chạy đúng với seed khác. Không hardcode mã khách, số tiền hay tên tài liệu.

### Cách nhóm xử lý yêu cầu nâng hạn mức

- Bạn Duyệt tách bước tạo yêu cầu và bước xác nhận qua `/chat/resume`. Theo case 4, analyst có thể xác nhận trong chính hội thoại của mình. Viewer nhận 403. Nếu người dùng từ chối, hệ thống không ghi vào ERP.
- Theo [pseudocode của agent](../pseudocode/04-agent-hitl.md), Duyệt tạo khóa từ `thread_key`, mã khách, số tiền và lý do. Khi gửi lại cùng yêu cầu trong cùng hội thoại, hệ thống phải trả cùng mã. Hai hội thoại khác nhau có khóa riêng.
- Hưng dành một dải số cho dữ liệu mẫu. Lâm dùng dải riêng cho mã `R-<số>` sinh từ khóa, kiểm tra cả mã và khóa khi có xung đột để tránh trả nhầm yêu cầu.
- Lâm kiểm tra quyền `admin` bằng JWT do bộ kiểm thử cấp với khóa riêng của môi trường test. Backend và MCP vẫn phải kiểm tra chữ ký, vai trò, issuer và thời hạn như khi chạy thật.

## 9. Bằng chứng và báo cáo

Em dùng tên `evidence/cp1-core.txt` theo [hướng dẫn các chặng](../guides/PHASES.md). Từ CP2 trở đi, nhóm thống nhất cách đặt tên như bảng dưới. Mỗi bạn lưu đầu ra thật và che thông tin nhạy cảm trước khi commit.

| Chặng | Tệp | Người lưu |
|---|---|---|
| CP1 | `evidence/cp1-core.txt` | An, Lâm |
| CP2 | `evidence/cp2-cdc.txt` | Hưng |
| CP3 | `evidence/cp3-lakehouse.txt` | Hưng, Lâm |
| CP4 | `evidence/cp4-gateway.txt` | Lâm |
| CP5 | `evidence/cp5-agent.txt` | Duyệt |
| CP6 | `evidence/cp6-observability.txt` và ảnh Grafana, Langfuse trong `submission/` | Hùng |
| CP7 | `evidence/cp7-clean-start.txt`, `evidence/cp7-test-run-{1,2,3}.txt` | An, Hùng |

Mỗi lần chạy `make test`, nhóm ghi thời điểm bắt đầu kèm múi giờ, commit, run ID, tên model, kết quả từng case, tổng số case đạt, thời lượng và mã thoát. Lần chạy rớt cũng được giữ lại. Mục tiêu là 10/10 cả ba lần. Các case 4, 7, 10 phải đạt ở mọi lần.

### Mẫu ghi chi phí

| Ngày | Người chạy | Model | Mục đích hoặc run ID | Chi phí (USD) | Nguồn số liệu |
|---|---|---|---|---|---|

### Mẫu ghi lỗi

Báo cáo cần ít nhất 5 lỗi thật.

| Ngày | Triệu chứng | Nguyên nhân gốc | Cách sửa | Người phụ trách | Bằng chứng |
|---|---|---|---|---|---|

Em ghi lại lỗi ngay khi gặp và bổ sung nguyên nhân sau khi kiểm tra. Riêng lần kéo image MinIO thất bại, nhóm chưa có đủ dữ liệu để kết luận nguyên nhân.

## 10. Việc tiếp theo

Ở [CP1](../guides/PHASES.md), em phụ trách Compose, `init-env`, Postgres, MinIO và Qdrant. Lâm cấu hình LiteLLM, tải model embedding thật và kiểm tra hai alias `llm`, `embed`. Em và Lâm sẽ lưu kết quả kiểm tra vào `evidence/cp1-core.txt`.
