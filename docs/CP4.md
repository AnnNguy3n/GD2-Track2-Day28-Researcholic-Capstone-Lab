# CP4 – Gateway, MCP và A2A

Ở CP3, nhóm em đã đưa dữ liệu khách hàng lên Gold và lập chỉ mục tài liệu trong Qdrant. Sang CP4, em viết tám công cụ để đọc các dữ liệu này và tạo yêu cầu nâng hạn mức. Em thử gọi thẳng công cụ để xem khi bỏ qua backend, người dùng có đọc được dữ liệu ngoài quyền của mình không.

Theo [phân công mới](../TEAM.md), từ CP4 em phụ trách triển khai và commit. Các bạn vẫn review qua Pull Request.

## 1. Cách chạy

Em dùng máy tích hợp của nhóm, giữ thư mục `models` và chuẩn bị `.llm.env` như ở [CP1](CP1.md). Lệnh `make up` tự bổ sung `METRICS_TOKEN` nếu còn thiếu trong `.env`.

| Lệnh | Em dùng để làm gì |
|---|---|
| `make up PROFILES="core data"` | Chạy phần dữ liệu khi máy không đủ RAM cho cả hệ thống |
| `make up` | Chạy đầy đủ đến CP4, gồm cả năm dịch vụ mới |
| `make verify-gateway` | Kiểm tra quyền và đối chiếu dữ liệu, không ghi ERP |
| `SKIP_CHAT=1 make test-gateway` | Kiểm tra riêng CP4, có ghi dữ liệu thử và dùng mô hình giả lập cho phần sinh câu trả lời |
| `make verify` và `SKIP_CHAT=1 make test` | Kiểm tra từ CP1 đến CP4, bỏ qua lượt chat tính phí |
| `make test-a2a-live` | Gửi một câu hỏi tới mô hình thật, có tính phí. Nếu đặt `SKIP_CHAT=1` thì lệnh này bỏ qua |

Em dùng project Compose và volume riêng để chạy các bài có ghi dữ liệu. Bài thử tạo yêu cầu hạn mức xóa các dòng vừa thêm khi chạy xong, nhưng Kafka vẫn lưu sự kiện thêm và xóa. Nếu chỉ cần kiểm tra hệ đang dùng, em chạy `make verify-gateway`.

## 2. Kiểm tra quyền gọi công cụ

Em đăng nhập bằng tài khoản `viewer` rồi gọi `read_erp` theo ba cách.

| Đường gọi | Kết quả |
|---|---|
| Qua `POST /tools/call` của `agent-api` | HTTP 403. Bộ đếm ở `mcp-data` không tăng |
| Qua `/mcp` của LiteLLM | `mcp-data` từ chối, mã lỗi `forbidden` |
| Gọi thẳng `mcp-data` | Cũng nhận `forbidden` và không có dữ liệu ERP |

Khi đổi sang `analyst`, em đọc được đơn hàng. Em thử xen kẽ 16 lượt qua cùng một virtual key. Cả 8 lượt của viewer đều bị chặn, còn 8 lượt của analyst đều đọc được.

Em dùng chung [ma trận quyền](../libs/day28_common/auth.py) ở backend và từng MCP server. Mỗi bên tự kiểm tra chữ ký HS256, issuer, thời hạn và vai trò trong JWT. LiteLLM nhận virtual key để nhận diện ứng dụng. JWT của người dùng đi trong header `x-mcp-<server>-authorization` rồi được chuyển tới đúng MCP server. Trong bốn virtual key của nhóm, chỉ key của `agent-api` mở được phiên MCP.

Có lần em thấy HTTP 200 dù công cụ vừa từ chối người gọi. Em phải đọc thêm cờ `isError` trong kết quả MCP. Khi gateway không hoạt động, backend trả 502. Em cũng bỏ địa chỉ nội bộ khỏi thông báo lỗi trả về cho người dùng.

## 3. Tám công cụ

| Dịch vụ | Công cụ | Cách em kiểm tra |
|---|---|---|
| `mcp-data` | `describe_dataset`, `read_crm`, `read_erp`, `query_gold`, `get_lineage` | So với PostgreSQL và API của pipeline, kiểm tra cả `gold_version` |
| `mcp-knowledge` | `search_documents`, `get_document` | So kết quả giữa các vai trò và thử đọc tài liệu bị giới hạn |
| `mcp-actions` | `create_credit_request` | Đếm số dòng trong ERP sau khi gửi lại cùng yêu cầu |

Em giữ tài khoản PostgreSQL `agent_app` đã tạo từ CP1. Ở `mcp-data`, em chỉ dùng các câu SELECT có tham số và đặt kết nối ở chế độ chỉ đọc. Khi em kiểm tra ngay trong container, PostgreSQL trả về `transaction_read_only=on`. Vì `mcp-actions` cũng dùng `agent_app`, bản thân tài khoản này vẫn có quyền INSERT vào `erp.credit_requests`.

Với tài liệu, em nhúng câu hỏi qua alias `embed` rồi đưa điều kiện `min_role` vào `filter.must` của Qdrant. Em thử đặt `top_k=1`. Cùng một câu hỏi, admin thấy `DOC-AGENT-05` đứng đầu, còn viewer nhận được một tài liệu khác đúng quyền. Nếu lấy một kết quả rồi mới lọc thì viewer sẽ nhận danh sách rỗng. Khi tra theo mã, tài liệu không tồn tại và tài liệu bị giới hạn đều trả 404.

[Đặc tả](API-SPEC.md) không xếp `research` vào ba mức quyền đọc tài liệu. Em chọn mức viewer để câu trả lời của `research-agent` không chứa tài liệu dành riêng cho analyst hoặc admin.

## 4. Gửi lại yêu cầu nâng hạn mức

Em hiểu `requested_vnd` là tổng hạn mức mới khách đề nghị. Mỗi yêu cầu có một `idempotency_key`. Em dùng khóa này để tạo mã có dạng `R-` kèm 12 chữ số, ví dụ `R-820103218375`. Như vậy mã mới nằm ngoài dải dữ liệu mẫu từ `R-1001` đến `R-1300`.

Em dùng `INSERT … ON CONFLICT DO NOTHING`. Nếu không thêm được dòng, em tìm theo khóa rồi đối chiếu mã khách, số tiền và lý do trước khi trả lại kết quả cũ.

- Gửi hai lần cùng nội dung và cùng khóa, em nhận cùng một mã và đếm được một dòng.
- Gửi 12 lần đồng thời, chỉ một lượt tạo mới. 11 lượt còn lại nhận lại mã đã có.
- Đổi nội dung nhưng giữ khóa thì công cụ báo `conflict`. Khách không tồn tại hoặc số tiền ngoài khoảng cho phép đều không tạo dòng mới.

Em thử thêm một yêu cầu cho `C-1034` ở lần chạy đầu. Sau 62 giây, Gold tăng từ phiên bản 0 lên 1 và số yêu cầu đang mở của khách tăng từ 1 lên 2.

Các ca ghi dùng client MCP của bài kiểm thử với JWT analyst qua LiteLLM. Riêng `/tools/call` của backend trả 409 `approval_required` nếu analyst muốn tạo yêu cầu. Em để bước xác nhận trong hội thoại sang CP5.

## 5. Hỏi chính sách qua A2A

Em đọc được agent card tại `/.well-known/agent-card.json` mà không cần đăng nhập. Khi gửi tác vụ qua `POST /`, em phải dùng `A2A_TOKEN`. Kể cả JWT admin cũng không thay được token này.

Khi nhận câu hỏi, `research-agent` báo `working`, tự cấp JWT vai trò research có hiệu lực 120 giây rồi tìm bốn tài liệu. Sau khi có câu trả lời, tác vụ trả hai phần `answer` và `sources` rồi chuyển sang `completed`. Em thử cho mô hình trả lỗi, trả chậm và bịa nguồn. Các tác vụ này đều chuyển sang `failed`.

Ở lần chạy ngày 16/12, em hỏi mô hình thật “Trần hạn mức tín dụng của từng phân khúc là bao nhiêu?”. Sau 4,44 giây, em nhận được trần SME 400 triệu, mid 2 tỷ và enterprise 10 tỷ đồng. Câu trả lời trích [DOC-CREDIT-03](../data/documents/DOC-CREDIT-03.json). LiteLLM ghi 809 token đầu vào, 96 token đầu ra và chi phí 0,0001289 USD.

### Hai lỗi em sửa sau khi kiểm tra lại

**Nguồn trích dẫn.** Trước đây em cho phép nhắc lại mã tài liệu có trong câu hỏi. Vì vậy nếu câu trả lời trích cả một mã sai đã có trong câu hỏi và một nguồn đúng, tác vụ vẫn hoàn tất. Em sửa [phần kiểm tra nguồn](../services/research_agent/main.py) để chỉ tính mã trong ngoặc vuông và đối chiếu từng mã với kết quả tìm kiếm. Nếu câu trả lời chỉ nhắc đến mã tài liệu mà không đặt trong ngoặc vuông, em không tính mã đó là nguồn. Danh sách nguồn giữ thứ tự trích lần đầu và bỏ mã lặp. Em cũng kiểm tra giới hạn năm câu, kể cả khi số tiền có dấu chấm phân cách hàng nghìn.

**Đối chiếu số tiền.** Bài kiểm tra cũ tìm số tiền ở bất kỳ vị trí nào sau tên phân khúc. Em thử câu sai “SME 10 tỷ đồng, MID 400 triệu đồng, Enterprise 2 tỷ đồng, 10 tỷ đồng” mà cả ba mục vẫn đạt. Em sửa [hàm đối chiếu](../tests/cp4/credit_caps.py) để dừng ở tên phân khúc tiếp theo và yêu cầu mỗi phân khúc có đúng một số tiền. Em kiểm lại câu trả lời thật đã lưu và câu sai trên. Câu cũ vẫn khớp cả ba mức, còn câu sai bị phát hiện ở cả ba mục.

## 6. Kết quả chạy thử

Lần kiểm tra lại ngày 16/12/2026, em dùng seed 28 trên project `an-cp4-g7fkek`. Ban đầu Docker không ghi được trạng thái build, sau đó cổng 28103 vẫn do MinIO của hệ cũ giữ. Em cấp quyền cho Buildx và tạm dừng ba container trùng cổng. Em dựng phần dữ liệu trước rồi bật thêm profile `agents` trên cùng volume. Gold vẫn ở phiên bản 0 và Qdrant có đủ 46 tài liệu.

| Lệnh | Kết quả | Thời gian |
|---|---|---:|
| `make up PROFILES="core data"` | 13 container, Gold đã công bố | 59 giây theo script |
| `make up` | 21 container, gồm cả các tác vụ khởi tạo đã chạy xong | 57 giây |
| `make verify` | 325 đạt, không có lỗi | 1 phút 47 giây |
| `SKIP_CHAT=1 make test` | 276 đạt, bỏ qua một lượt chat thật của CP1 | 13 phút 53 giây |

Trong 276 mục đạt, CP1 có 77, CP2 có 71, CP3 có 90 và CP4 có 38. Bộ kiểm thử CP4 gộp 46 unit test thành bảy nhóm, nên em không cộng riêng 46 lần nữa. Phần mất nhiều thời gian nhất là đợi các lượt Airflow chạy theo lịch để kiểm tra cập nhật, chặn dữ liệu sai và khôi phục Gold.

Ở lượt này, em dùng [mô hình giả lập](../tests/cp4/stub_llm.py) để sinh câu trả lời từ tài liệu tìm được. Phần gọi qua A2A, MCP, embedding và Qdrant đều chạy thật. LiteLLM ghi hai yêu cầu chat bị chặn khi em kiểm tra quyền và ngân sách của CP1. Cả hai đều dùng 0 token. Tổng chi phí lượt kiểm tra lại là 0 USD.

Em lưu kết quả ở [nhật ký CP4](../evidence/cp4-gateway.txt). Mục 1 đến 7 là lần chạy trước khi sửa, gồm cả lần gọi mô hình thật. Mục 8 đến 10 là lần kiểm tra lại. Ở lần trước, em đo 20 lượt cho mỗi công cụ qua backend. Thời gian trung vị của `read_crm` là 298 ms, `query_gold` là 303 ms và `search_documents` là 337 ms.

## 7. Phần em cần làm tiếp ở CP5

- Khi nối hội thoại, em lấy danh tính từ `auth.verify(token)` và gọi công cụ qua [gateway.call](../services/agent_api/gateway.py). Em cần kiểm tra lại quyền lúc người dùng duyệt và lưu khóa vào checkpoint trước khi hỏi xác nhận. Khi gửi lại cùng yêu cầu trong hội thoại, em dùng lại khóa đó.
- Từ container `agent-api`, em sẽ gọi `http://research-agent:8000/` thay cho địa chỉ localhost trên agent card. Khi thêm các biến cho A2A, bộ nhớ và sandbox, em cần cập nhật bảng `HOLDS` trong [bài kiểm tra quyền](../tests/cp4/readonly.py). Hiện `ask_research_agent` và `run_python` vẫn trả 501 cho người có quyền.
- Em mới thử một câu với mô hình thật ở lần trước. Bài kiểm tra nguồn xác nhận mã tài liệu có trong kết quả tìm kiếm, chưa xác nhận từng nhận định có đúng với nội dung tài liệu hay không. Em còn phải thử câu hỏi thiếu dữ kiện và chỉ thị chèn trong `DOC-VENDOR-07` khi nối chat.
- Em chưa thử nâng cấp toàn bộ từ volume CP3 cũ. Lần chuyển profile ở trên dùng dữ liệu mới sinh. Trong lần dựng trước, Docker từng báo thiếu `.work/seed-data` ngay sau khi tạo lại thư mục. Chạy lại thì được, em chưa xác định được nguyên nhân.
