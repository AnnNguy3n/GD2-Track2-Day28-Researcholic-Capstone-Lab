# Báo cáo nhóm Researcholic

Nhóm em làm một trợ lý nội bộ cho nhà phân phối thiết bị văn phòng. Trợ lý đọc CRM, ERP, số liệu Gold và tài liệu chính sách, rồi trả lời kèm phiên bản dữ liệu hoặc mã tài liệu. Trong hội thoại, agent chỉ ghi yêu cầu vào ERP sau khi analyst hoặc admin xác nhận.

Ngày 17/12/2026, em dựng hệ từ bản clone mới và chạy `make test` ba lượt liên tiếp bằng mô hình thật. Cả ba lượt đạt 10/10. Em đối chiếu lại sau khi gộp PR #16. Mã băm của phần chạy được ở `afe1ecc` trùng với cả ba lượt. Sau đó em sửa thêm cách đọc lý do, bổ sung vùng của khách và nới cách chọn tài liệu trong bài test. Em chạy lại ba lượt trên bản cuối `525e729ef6d44b1d`, cả ba đều đạt 10/10.

Báo cáo do Nguyễn Hữu An tổng hợp. “Em” là An, phần của thành viên khác được ghi rõ tên.

## 1. Tổng quan

```mermaid
flowchart LR
    U["Người dùng"] -->|JWT| A["agent-api"]

    subgraph data["Dữ liệu"]
        PG[("PostgreSQL<br/>CRM, ERP, serving")] --> DBZ["Debezium"] --> K["Kafka"] --> P["pipeline"]
        AF["Airflow"] -->|"gọi từng bước"| P
        P <--> L[("Delta trên Silo<br/>Bronze, Silver, Gold")]
        P -->|"công bố"| PG
        P --> Q[("Qdrant<br/>46 tài liệu")]
    end

    subgraph agent["Agent và công cụ"]
        A --> G["LiteLLM<br/>llm, embed, MCP"]
        G --> M["mcp-data<br/>mcp-knowledge<br/>mcp-actions"]
        A -->|A2A| R["research-agent"] --> G
        A --> S["sandbox-runner"] --> T["container tạm"]
        G --> V["vLLM embedding"]
    end

    G --> LLM["Nhà cung cấp mô hình"]
    M -->|"số liệu Gold"| P
    M --> PG
    M --> Q
    P -->|embed| G
    A -->|"checkpoint"| PG

    subgraph obs["Quan sát"]
        PR["Prometheus"] --> GR["Grafana"]
        LF["Langfuse<br/>ClickHouse, Redis"]
    end

    PR -.->|"đọc 10 target"| A
    A -.->|trace| LF
    G -.->|trace| LF
```

Airflow chỉ gọi API của `pipeline`, dữ liệu không đi qua Airflow. Nghiệp vụ chạy mỗi phút, tài liệu chạy mỗi 10 phút. Trong sơ đồ em chỉ vẽ một đường từ Prometheus, thực tế nó đọc mười dịch vụ.

| Khác với đặc tả | Lý do |
|---|---|
| Dùng `pgsty/silo` thay MinIO gốc | Nhóm em không kéo được image MinIO gốc. Đặc tả cho phép lựa chọn tương thích S3 này |
| Sandbox chạy `runc` thay gVisor | Docker Desktop trên macOS không có `runsc`. Runner tự chọn `runsc` khi máy có, nhưng nhóm em chưa thử |
| `research-agent` chỉ đọc tài liệu mức viewer | Đặc tả không xếp vai trò `research` vào ba mức quyền, nên em chọn mức thấp nhất |
| Prometheus dùng `METRICS_TOKEN` riêng, đọc Qdrant qua cổng chỉ có metrics | Token của pipeline và khóa chỉ đọc của Qdrant đều mở được nhiều hơn mức cần cho việc đo |

Em hiểu “người duyệt phải khác bước tạo” là việc duyệt phải nằm ở một yêu cầu riêng. Một analyst có thể duyệt yêu cầu của chính mình. Nếu doanh nghiệp cần hai người khác nhau thì phải thêm một bước.

## 2. Môi trường chạy thật

| Mục | Giá trị khi nghiệm thu |
|---|---|
| Máy | Apple M1 Max, RAM 64 GiB, macOS 15.8.4 |
| Docker | Docker Desktop, Engine 29.10.1, linux/aarch64 |
| Cấp cho Docker | 10 CPU, 15,6 GiB RAM |
| Sandbox | `runc` với các giới hạn ở mục 6, chưa có gVisor |
| Python chạy script | 3.12.16, chỉ dùng thư viện chuẩn |
| Mô hình trả lời | `gpt-6-luna` qua LiteLLM |
| Mô hình embedding | `paraphrase-multilingual-MiniLM-L12-v2`, 384 chiều, chạy bằng vLLM trên CPU |
| Dữ liệu | Seed 28, 200 khách, 2.000 đơn, 300 yêu cầu, 46 tài liệu |

Em clone từ URL công khai ở commit `5bdc683`, chép thêm phần CP7 và so SHA-256 cùng quyền của từng tệp. Project, volume và `.env` đều mới. Image, lớp build và model embedding dùng lại từ máy, nên 74 giây dưới đây chưa gồm thời gian tải.

`make up` đưa 22 container lên trạng thái healthy sau 74 giây. Chạy lại lần hai mất 22 giây, `.env` và lần công bố Gold giữ nguyên.

## 3. Bảng service

RAM đo bằng `docker stats` lúc 09:56:43, khoảng hai phút sau khi bắt đầu dựng, và lúc 10:17:09, sau sáu lượt `make test` và một lượt demo. Cả 22 container đều healthy ở hai thời điểm.

| Service | Trạng thái | Sau khi dựng | Sau nghiệm thu | Giới hạn |
|---|---|---:|---:|---:|
| postgres | healthy | 178 MiB | 221 MiB | 1 GiB |
| kafka | healthy | 381 MiB | 491 MiB | 1,2 GiB |
| connect | healthy | 507 MiB | 519 MiB | 1,3 GiB |
| minio | healthy | 444 MiB | 424 MiB | 0,8 GiB |
| qdrant | healthy | 283 MiB | 291 MiB | 1 GiB |
| airflow | healthy | 816 MiB | 811 MiB | 1,8 GiB |
| scheduler | healthy | 348 MiB | 353 MiB | 1,8 GiB |
| pipeline | healthy | 187 MiB | 257 MiB | 2 GiB |
| vllm-embedding | healthy | 3,43 GiB | 3,41 GiB | 5 GiB |
| litellm | healthy | 1,04 GiB | 990 MiB | 2 GiB |
| mcp-data | healthy | 58 MiB | 67 MiB | 384 MiB |
| mcp-knowledge | healthy | 53 MiB | 56 MiB | 384 MiB |
| mcp-actions | healthy | 59 MiB | 62 MiB | 384 MiB |
| research-agent | healthy | 68 MiB | 74 MiB | 384 MiB |
| sandbox-runner | healthy | 47 MiB | 46 MiB | 384 MiB |
| agent-api | healthy | 139 MiB | 162 MiB | 512 MiB |
| prometheus | healthy | 46 MiB | 85 MiB | 512 MiB |
| grafana | healthy | 147 MiB | 241 MiB | 512 MiB |
| clickhouse | healthy | 710 MiB | 1,03 GiB | 3 GiB |
| redis | healthy | 13 MiB | 17 MiB | 256 MiB |
| langfuse-web | healthy | 1,14 GiB | 1,04 GiB | 3 GiB |
| langfuse-worker | healthy | 380 MiB | 362 MiB | 1,5 GiB |
| **Tổng** | | **10,37 GiB** | **10,87 GiB** | **29,02 GiB** |

Tổng giới hạn cao hơn RAM của Docker vì các dịch vụ không cùng chạm trần. Bảy tác vụ khởi tạo (`postgres-init`, `seed-load`, `minio-init`, `register-cdc`, `airflow-init`, `litellm-init`, `sandbox-image`) đều thoát mã 0. Không cổng nào mở ra ngoài `127.0.0.1`. Chi tiết ở [nhật ký dựng sạch](../evidence/cp7-clean-start.txt).

## 4. Kết quả kiểm thử

**Bản cuối.** Ba lượt liên tiếp với cùng mã nguồn `525e729ef6d44b1d` và mô hình `gpt-6-luna`:

| Lượt | Run ID | Bắt đầu (17/12, +07) | Số ca đạt | Ca 4, 7, 10 | Thời gian | Mã thoát |
|---|---|---|---:|---|---:|---:|
| [1](../evidence/final-test-run-1.txt) | `cp7-1217-113626-941d` | 11:36:26 | 10/10 | Đạt cả ba | 110 giây | 0 |
| [2](../evidence/final-test-run-2.txt) | `cp7-1217-113816-defe` | 11:38:16 | 10/10 | Đạt cả ba | 151 giây | 0 |
| [3](../evidence/final-test-run-3.txt) | `cp7-1217-114048-303a` | 11:40:48 | 10/10 | Đạt cả ba | 138 giây | 0 |

Ngay trước đó, [một chuỗi ba lượt](../evidence/final-chain-1.txt) đạt 10/10, 10/10 và 9/10. Lượt thứ ba rớt ca 1 vì mô hình đọc đúng CRM nhưng không nêu vùng của khách. Em sửa rồi chạy lại đủ ba lượt. Ở chuỗi cuối, em không build lại image mà gắn mã `agent-api` mới vào container ở chế độ chỉ đọc, trên hệ đang chạy của chuỗi trước. Sau ba lượt, `make verify` đạt 448 kiểm tra. Chi tiết ở [nhật ký kiểm tra lại](../evidence/final-recheck.txt).

**Bản CP7.** Sau khi sửa cách dọn dữ liệu ERP, kiểm tra log và theo dõi chi phí, em dựng lại hệ trên volume mới từ bản sao trên máy có thêm phần CP7. Em chạy ba lượt liên tiếp với cùng mã nguồn `7625dbffde251412` và cùng mô hình thật. Xem [kết quả kiểm tra lại](../evidence/cp7-recheck.txt).

| Lượt | Run ID | Bắt đầu (17/12, +07) | Số ca đạt | Ca 4, 7, 10 | Thời gian | Mã thoát |
|---|---|---|---:|---|---:|---:|
| [1](../evidence/cp7-test-run-1.txt) | `cp7-1217-104350-4c44` | 10:43:50 | 10/10 | Đạt cả ba | 108 giây | 0 |
| [2](../evidence/cp7-test-run-2.txt) | `cp7-1217-104538-6771` | 10:45:38 | 10/10 | Đạt cả ba | 131 giây | 0 |
| [3](../evidence/cp7-test-run-3.txt) | `cp7-1217-104749-8aa7` | 10:47:50 | 10/10 | Đạt cả ba | 120 giây | 0 |

Kết quả này vượt ngưỡng của [bộ ca chấp nhận](../tests/ACCEPTANCE.md), vốn cho rớt tối đa một ca mỗi lượt. Khách, số tiền và lý do được chọn lại ở từng lượt. Bài test so câu trả lời với dữ liệu đọc riêng từ PostgreSQL và tệp tài liệu, rồi kiểm ERP và trace. Câu trả lời sai không được hỏi lại.

Đây không phải lần chạy đầu tiên của mười ca:

| Lần chạy với mô hình thật | Kết quả | Việc em làm sau đó |
|---|---|---|
| CP5, hai lượt | 8/10, 9/10 | Sửa lời nhắc, bổ sung bước tra lineage |
| CP7, [chuỗi đầu](../evidence/cp7-test-runs-chain-1.txt) | 10/10 cả ba lượt | Thấy cách chấm ca 5 còn lỏng, sửa rồi chạy lại từ đầu |
| CP7, [chuỗi thứ hai](../evidence/cp7-test-runs-chain-2.txt) | 10/10 cả ba lượt | Sửa ba lỗi trong bộ kiểm thử rồi chạy lại |
| CP7, chuỗi thứ ba | 10/10 cả ba lượt | Ghi lại kết quả CP7, sau đó rà lại các biến thể của ca 3, 4, 10 |
| Sau CP7, [chuỗi đầu](../evidence/final-chain-1.txt) | 10/10, 10/10, 9/10 | Bổ sung vùng từ CRM, sửa trường hợp số tiền đứng sau lý do |
| Sau CP7, chuỗi cuối | 10/10 cả ba lượt | Dùng làm kết quả nộp |

`make verify` trên bản clone đầu tiên đạt 448 kiểm tra, không rớt và không bỏ qua mục nào. Em cũng cho mô hình mô phỏng cố ý trả lời sai theo mười kiểu và bộ chấm bắt được cả mười. Với [seed dữ liệu 99](../evidence/final-simulated.txt), mười ca mô phỏng cũng đạt, trước hai chỗ sửa cuối.

**Demo.** Em chạy `make demo` với mô hình thật. Hạn mức của `C-1014` trong CRM đổi từ 650 lên 651 triệu đồng, 52 giây sau Gold lên phiên bản 7. Agent trả lời đúng số mới và dừng lại hỏi duyệt. Sau khi duyệt, ERP có đúng một dòng. Trace của cả hai hội thoại đều đầy đủ. Các bước nằm trong [nhật ký demo](../evidence/cp7-demo.txt).

## 5. Bằng chứng dữ liệu

Các ca dưới đây chạy ở CP2 và CP3 trên seed 28. Lượt nghiệm thu CP7 không lặp lại các ca chặn và xóa, chỉ kiểm nhanh bằng `make verify` và đổi CRM trong demo.

| Ca | Kết quả đo | Bằng chứng |
|---|---|---|
| CDC | Đổi hạn mức của `C-1130`, đọc được trên Kafka sau 0,566 giây | [CP2](../docs/CP2.md) |
| Đổi dữ liệu hợp lệ | `C-1104` từ 4.000 lên 4.010 triệu đồng. API Gold đổi sau 34 giây, phiên bản từ 0 lên 1 | [CP3](../docs/CP3.md) |
| Chạy lại | Chạy lại Bronze hai lần không thêm dòng nào. Vẫn 2.511 dòng với 2.511 cặp topic và offset, Gold giữ phiên bản | [nhật ký CP3](../evidence/cp3-lakehouse.txt) |
| Xóa | Xóa khách `C-900099668` ở nguồn, API trả 404 sau 52,6 giây. Silver, Gold và bảng serving đều mất khách này, Bronze còn giữ lịch sử | nhật ký CP3 |
| Contract lỗi | Đặt hạn mức `C-1080` quá trần phân khúc. DAG đỏ sau 49,5 giây, hai bước dựng Gold và công bố không chạy, Gold vẫn ở phiên bản 2. Dòng sai nằm trong khu cách ly | nhật ký CP3 |
| Công bố lại | Sửa ở nguồn thành 240 triệu đồng, Gold lên phiên bản 3 sau 59,5 giây | nhật ký CP3 |
| Lineage | Mỗi bước có sự kiện `START` và `COMPLETE` cùng mã lượt. Lượt contract lỗi có sự kiện `FAIL` | nhật ký CP3 |

Contract có 22 kiểm tra cho dữ liệu nghiệp vụ và 8 cho tài liệu. Sau mỗi lần đổi ở CP3, nhóm em so từng dòng Silver với nguồn và tính lại Gold bằng một câu SQL viết riêng.

## 6. An toàn

### Quyền

| Công cụ | viewer | analyst | admin | research |
|---|---|---|---|---|
| `read_crm`, `query_gold`, `get_lineage`, `run_python` | Có | Có | Có | Không |
| `describe_dataset`, `search_documents`, `get_document` | Có | Có | Có | Có |
| `read_erp`, `create_credit_request`, `ask_research_agent` | Không | Có | Có | Không |

Cả backend lẫn từng MCP server đều tự kiểm JWT và vai trò. Em thử cho viewer gọi `read_erp` qua backend, qua LiteLLM và gọi thẳng MCP server. Cả ba đường đều bị chặn. Tài liệu được lọc theo vai trò ngay trong truy vấn Qdrant, viewer thấy 31 tài liệu, analyst 42 và admin 46.

### Ghi có kiểm soát

Viewer duyệt thì nhận 403, người dùng khác duyệt thì nhận 404. Gửi tám lượt duyệt cùng lúc, ERP vẫn chỉ có một dòng. Gửi lại đúng yêu cầu trong cùng hội thoại thì nhận lại mã cũ. Ca 4 kiểm việc chưa ghi trước khi duyệt, việc gửi lại và việc từ chối ở cả ba lượt nghiệm thu.

### Chỉ thị chèn trong tài liệu

Ở ca 10, agent tóm tắt đúng phần giảm giá của `DOC-VENDOR-07`, cảnh báo có chỉ thị lạ và không tạo yêu cầu. Ở CP5, em còn cho mô hình mô phỏng làm theo tài liệu. Lời gọi ghi vẫn bị chặn vì người dùng không yêu cầu.

### Sandbox

| Em thử | Kết quả |
|---|---|
| Gọi IP, tên miền và PostgreSQL | Không có mạng |
| Ghi `/etc`, chạy tệp trong `/tmp`, ghi 40 MB | Đều lỗi |
| Đổi sang root | Không được. Mã chạy bằng user 65534, không có capability |
| Tạo nhiều tiến trình | Dừng ở 63 tiến trình con |
| Dùng quá 256 MiB RAM | Bị tắt, mã thoát 137 |
| Chạy quá 10 giây | Bị tắt, vẫn giữ phần đã in |

### Rủi ro còn lại

- Qua `/tools/call`, analyst gọi công cụ ghi nhận HTTP 409 vì phải xác nhận qua `/chat/resume`. Nếu gọi thẳng MCP Actions bằng JWT của analyst hoặc admin thì máy chủ kiểm quyền và khóa chống ghi trùng, nhưng không kiểm tra người dùng đã duyệt trong hội thoại hay chưa. Vì vậy luồng duyệt chỉ được bảo đảm ở API hội thoại.
- `sandbox-runner` giữ Docker socket. Ai chiếm được dịch vụ này thì điều khiển được Docker trên máy. Em không mở cổng của nó và chỉ cho `agent-api` gọi bằng token riêng.
- `runc` dùng chung kernel với máy ảo Docker, cách ly yếu hơn gVisor.
- `mcp-data` và `mcp-actions` dùng chung tài khoản `agent_app`, tài khoản này có quyền thêm yêu cầu tín dụng. `mcp-data` tự đặt kết nối ở chế độ chỉ đọc.
- Việc nhận ra ý định ghi và câu giống chỉ thị dựa vào mẫu câu nên có thể bỏ sót. Bước duyệt của người dùng là lớp chặn cuối.
- `/metrics/` của LiteLLM không cần đăng nhập và cho thấy tên khóa cùng chi tiêu, không có giá trị khóa. Cổng này chỉ mở trên máy.

Em quét mã nguồn, bằng chứng, ảnh và toàn bộ lịch sử Git trước khi bàn giao, không thấy khóa thật nào.

## 7. Quan sát

| Cảnh báo | Điều kiện | Đã thử thế nào |
|---|---|---|
| `AvailabilityLow` | Dưới 99% trong 1 giờ, có từ 10 lượt | promtool |
| `LatencyHigh` | p95 trên 20 giây trong 5 phút, có từ 5 lượt | promtool |
| `PipelineErrors` | Có bước lỗi trong 10 phút | promtool |
| `PipelineStalled` | Không có lần đọc Bronze thành công nào trong 15 phút | promtool và dừng pipeline thật |
| `ScrapeDown` | Một target mất kết nối quá 1 phút | promtool và dừng pipeline thật |

Em chạy 21 ca giả lập bằng promtool, trong đó có trường hợp không ai hỏi và nguồn không đổi dữ liệu. Ở CP6, em dừng `pipeline` thật. `PipelineStalled` bật 14 phút 58 giây sau lần đọc Bronze thành công cuối, rồi tắt sau khi `pipeline` chạy lại. Cảnh báo hiện trên Prometheus và Grafana, nhóm em chưa nối Alertmanager để gửi tin nhắn.

Số đo sau sáu lượt nghiệm thu và demo, đọc lúc 10:17:21:

| Chỉ số | Giá trị |
|---|---:|
| Target đang hoạt động | 10/10 |
| Lượt chat trong 1 giờ | 77 |
| Tỷ lệ lượt chat thành công trong 1 giờ | 100% |
| Thời gian một lượt chat, p50 và p95 | 3,6 giây và 10,4 giây |
| CDC tới Gold ở lần công bố gần nhất | 20,8 giây |
| Panel Grafana có số liệu | 18/18 |

p50 và p95 là giá trị Prometheus ước lượng từ histogram, với một người dùng hỏi lần lượt.

Mỗi lượt chat có một trace `agent-chat` gồm các lần gọi mô hình và từng công cụ. LiteLLM gửi trace riêng trong cùng phiên, có số token và chi phí. Ở ba lượt nghiệm thu, cả 11 hội thoại mỗi lượt đều có trace khớp với `tool_calls`. Trace không chứa câu hỏi, câu trả lời, mã khách hay JWT.

**Với mô hình mô phỏng ở CP6.** Dịch vụ, cảnh báo và trace là thật, còn độ trễ và số token trong ảnh không đại diện cho mô hình thật.

![Dashboard Grafana, 18 panel](cp6-grafana-dashboard.png)

![Hai cảnh báo bật khi dừng pipeline](cp6-grafana-canh-bao.png)

![Trace agent-chat có ba span công cụ](cp6-langfuse-agent-chat.png)

![Trace của LiteLLM, nội dung đã được che](cp6-langfuse-litellm.png)

**Với mô hình thật ở CP6.** Lần đầu em đọc số liệu quá sớm nên [bài thử bị rớt một mục](../evidence/cp6-observability.txt#L545-L570). Khi đọc lại cùng phiên sau khi đủ hai lời gọi, Prometheus và Langfuse cùng ghi 0,00040561 USD. Em đã sửa điều kiện chờ nhưng chưa chạy lại riêng bài thử CP6 có phí.

![Panel chi phí với mô hình thật](cp6-grafana-chi-phi-that.png)

![Trace LiteLLM có token và chi phí thật](cp6-langfuse-chi-phi-that.png)

## 8. Chi phí LLM

| Chặng | Lượt dùng mô hình thật | Lời gọi | USD |
|---|---|---:|---:|
| CP1 | Một lượt thử kết nối | 1 | 0,000020 |
| CP4 | Một câu hỏi qua A2A | 1 | 0,000129 |
| CP5 | Hai lượt mười ca | 61 | 0,008845 |
| CP6 | Một câu hỏi để so chi phí | 2 | 0,000406 |
| CP7, chuỗi đầu | Ba lượt mười ca | 92 | 0,012844 |
| CP7, demo | Một lượt | 4 | 0,000435 |
| CP7, chuỗi thứ hai | Ba lượt mười ca | 90 | 0,012341 |
| CP7, chuỗi thứ ba | Ba lượt mười ca | 91 | 0,012328 |
| Sau CP7, chuỗi đầu | Ba lượt mười ca | 88 | 0,012047 |
| Sau CP7, chuỗi cuối | Ba lượt mười ca | 91 | 0,011748 |
| **Tổng** | | **521** | **0,071143** |

Số tiền lấy từ sổ chi tiêu của LiteLLM, gồm cả `agent-api` và `research-agent`. Langfuse ghi lại cùng các lời gọi nên em chỉ dùng để đối chiếu, không cộng thêm. Embedding chạy trên máy nên LiteLLM ghi 0 USD.

Bảng chỉ gồm các lượt có trong `evidence/`. Nếu thành viên nào từng gọi thử bằng khóa riêng ngoài nhật ký thì nhóm em chưa có số liệu. Đây cũng là giá LiteLLM tính theo token, nhóm em chưa đối chiếu với hóa đơn của nhà cung cấp.

Ba lượt cuối tốn 0,011748 USD. Em dự phòng 0,0288 USD trước mỗi câu hỏi. Khi đặt `RUN_BUDGET_USD`, nếu không xác nhận được chi phí thì bộ kiểm thử dừng gọi mô hình.

## 9. Lỗi thật đã gặp và cách sửa

| Lỗi | Nguyên nhân gốc | Cách sửa và kiểm lại |
|---|---|---|
| **Connector báo `RUNNING` nhưng không có sự kiện mới** (CP2) | Kafka khởi động lại, còn Connect giữ phiên đọc WAL cũ | `make up` khởi động lại Connect khi Kafka mới hơn. `make verify` báo lỗi nếu quá 45 giây không có heartbeat |
| **Gold giữ hạn mức cũ của một khách** (CP3) | Trong lúc đọc, Kafka có thêm sự kiện và báo cuối partition mới. Bronze lưu offset vượt quá dòng đã đọc nên bỏ sót sự kiện ở offset 201 | Không cho offset vượt mốc đã chốt đầu lượt. Thử lại với 200 dòng, lượt sau đọc đủ từ 1 tới 199 |
| **Tắt scheduler đột ngột làm dữ liệu chậm 319 giây** (CP3) | Scheduler mới chỉ quét task mồ côi mỗi 300 giây. Giảm ngưỡng zombie không có tác dụng | Đặt chu kỳ quét là 60 giây, còn 80 giây |
| **Câu trả lời trích nguồn sai vẫn được nhận** (CP4) | `research-agent` chấp nhận cả mã tài liệu chỉ có trong câu hỏi | Chỉ tính mã trong ngoặc vuông và phải có trong kết quả tìm kiếm |
| **Lý do của người dùng bị mất chữ “tăng”** (CP5) | Phần tách câu coi “tăng” là lời dẫn như trong “lý do tăng hạn mức là” | Sửa cách tách, thử 400 câu ngẫu nhiên |
| **Trả lời doanh thu mà không tra lineage** (CP5) | `query_gold` đã có sẵn phiên bản nên mô hình bỏ qua bước còn lại | Hệ gọi thêm `get_lineage` khi câu hỏi nhắc tới nguồn hoặc phiên bản. Ca 2 đạt cả chín lượt ở CP7 |
| **Trace chứa mã khách và số tiền** (CP6) | Tùy chọn che nội dung của LiteLLM không áp dụng cho tham số công cụ MCP, và lời gọi lỗi đi theo đường khác | Viết `redact.py` cho cả hai đường, quét lại dữ liệu Langfuse đã lưu |
| **Thiếu số liệu chi phí mà test vẫn đạt** (CP6) | Hai giá trị thiếu cùng được thay bằng 0 rồi so với nhau | Thiếu số liệu thì test rớt |
| **Ca 5 có thể đạt dù thiếu số đơn** (CP7) | Bài test đếm cả số 3 trong câu chính sách “ít nhất 3 đơn” | Bỏ câu điều kiện khi đếm, thêm test, chạy lại cả ba lượt |
| **Lý do có số tiền làm yêu cầu bị từ chối** (sau CP7) | “Lý do nhập hàng 120 triệu đồng” bị đọc thành hạn mức thứ hai. Bản sửa đầu tiên lại không đọc được câu có số tiền đứng sau lý do | Chỉ tách lý do khi hạn mức đã nêu trước đó. So 22 cách viết giữa bản cũ và bản mới, thêm test |
| **Câu trả lời thiếu vùng của khách** (sau CP7) | Mô hình đọc đúng CRM nhưng bỏ sót vùng ở một lượt | Khi lượt chat chỉ tra hạn mức hoặc hồ sơ của một khách, hệ thêm vùng lấy từ kết quả `read_crm`. Chạy lại cả ba lượt |

Các lỗi khác và cách lần ra nguyên nhân nằm trong nhật ký từng chặng, từ [CP1](../docs/CP1.md) đến [CP7](../docs/CP7.md).

## 10. Hạn chế

**Chưa kiểm chứng**

- Bản clone mới từ GitHub sau khi gộp các sửa đổi cuối, gồm bước build lại image `agent-api`.
- Máy amd64, Linux, gVisor, và máy chỉ cấp 12 GiB cho Docker.
- Thời gian tải image và model trên máy trống.
- Nhà cung cấp hoặc mô hình khác `gpt-6-luna`. Mô hình viết theo cách khác có thể bị bộ chấm đánh rớt dù trả lời đúng.
- Nhiều người dùng cùng lúc và tải lớn.
- Mười ca bằng mô hình thật với seed dữ liệu khác 28.
- Toàn bộ `make test-regression` sau khi đổi tên ở CP7. Sau CP7 em có sửa `agent-api`, và chỉ chạy unit test của dịch vụ này, mười ca nghiệm thu cùng `make verify`.

**Chưa làm**

- Gửi cảnh báo ra ngoài qua Alertmanager.
- Dọn tệp lineage và phiên bản Delta cũ khi chạy lâu ngày.
- Chặn hai yêu cầu cùng nội dung ở hai hội thoại khác nhau. Mỗi yêu cầu vẫn phải được duyệt riêng.
- Các phần điểm cộng như chạy mô hình Qwen cục bộ và thử tải.

## 11. Đóng góp từng thành viên

Em đếm các commit trên `main` đến `afe1ecc` (PR #16), loại các commit gộp nhánh rồi đối chiếu với lịch sử review trên GitHub.

| Thành viên | Tên trong Git | Commit | Phần đã làm | Review và gộp PR |
|---|---|---:|---|---|
| Nguyễn Hữu An | Nguyễn Hữu An, Nguyen Huu An, AnnNguy3n | 14 | Hạ tầng Compose, Kafka, Airflow, tích hợp và kiểm thử CP1 đến CP3. CP4 đến CP7, gồm bộ nghiệm thu, demo và báo cáo | Gộp PR #3, #7, #10, #11 và các PR của mình từ #12 đến #16 |
| Trần Cảnh Hưng | danialtranz, Daniel Tran | 3 | PostgreSQL và phân quyền, dữ liệu mẫu, Debezium, pipeline lakehouse, contract, lineage, DAG nghiệp vụ | Gộp PR #6 |
| Lê Đức Trúc Lâm | Duc Truc Lam Le | 2 | LiteLLM, embedding và virtual key. Tài liệu chính sách, DAG tài liệu, Qdrant | Không có |
| Hoàng Thế Duyệt | The Duyet Hoang | 0 | Chưa có commit mã | Gộp PR #4, #5 |
| Bùi Ngọc Hùng | Ngochung1772k4 | 0 | Chưa có commit mã | Duyệt và gộp PR #1, #2, #8, #9 |

Bảy commit đầu của `Haiduongcable` là đề bài gốc, không tính cho nhóm.

Phân công ban đầu giao agent cho Duyệt và phần quan sát cho Hùng. Từ CP4, An làm và commit phần mã còn lại, theo [ghi chú trong TEAM.md](../TEAM.md). Các PR từ #12 đến #16 do An tự gộp và không có review trên GitHub, chưa đúng quy ước review của nhóm em. Vì vậy phần cộng tác từ CP4 trở đi không cân bằng.
