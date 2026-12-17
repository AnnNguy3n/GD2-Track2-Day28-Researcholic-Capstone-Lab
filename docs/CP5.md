# CP5 – Agent, bộ nhớ, duyệt yêu cầu và sandbox

Ở chặng này, em nối các công cụ của CP4 vào `/chat`. Em muốn người dùng có thể hỏi tiếp về cùng một khách sau khi dịch vụ khởi động lại. Riêng với yêu cầu nâng hạn mức, người dùng phải xem lại mã khách, số tiền và lý do trước khi quyết định có ghi vào ERP hay không.

Em đã thử mười ca với mô hình thật hai lần. Lượt đầu đạt 8/10, lượt sau đạt 9/10. Cả hai lần đều qua các ca duyệt yêu cầu, giới hạn quyền của viewer và xử lý chỉ thị chèn trong tài liệu. Sau hai lượt này em còn sửa ba chỗ ở mục 7. Em kiểm tra các thay đổi đó bằng mô hình mô phỏng nên vẫn giữ nguyên điểm của hai lượt trước.

## 1. Cách chạy

Em chuẩn bị máy như ở [CP4](CP4.md) và dùng Docker Desktop. Vì bài thử có ghi ERP và khởi động lại dịch vụ, em dùng một project Compose riêng với volume mới. Chỉ `sandbox-runner` được gắn Docker socket.

| Lệnh | Em dùng để làm gì |
|---|---|
| `make up` | Chạy đầy đủ đến CP5, gồm 23 container |
| `make verify-agent` | Kiểm tra nhanh CP5, chỉ đọc |
| `make test-agent` | Kiểm tra đầy đủ CP5 bằng mô hình mô phỏng, không tốn phí. Có ghi vài yêu cầu thử vào ERP rồi xóa |
| `SKIP_CHAT=0 make agent-case CASE=4` | Chạy một ca bằng mô hình thật, **có tính phí**. Không đặt `SKIP_CHAT=0` thì lệnh này bỏ qua |
| `make agent-cost` | Xem chi phí mô hình của `agent-api` và `research-agent` |
| `make verify` | Kiểm tra từ CP1 đến CP5, không tốn phí |

Em thay số sau `CASE=` từ 1 đến 10 để thử từng ca. Trước mỗi ca, chương trình cộng chi phí của hai virtual key và dừng nếu đã tới `LIVE_BUDGET_USD` (mặc định 0,30 USD). LiteLLM cập nhật chậm khoảng một phút nên em còn xem lại chi phí sau khi chạy.

## 2. Một lượt hỏi chạy thế nào

Em dùng `create_agent` của LangChain và gọi mô hình qua tên `llm` trên LiteLLM. Ngoài tám công cụ MCP của CP4, em thêm `run_python` để chạy mã và `ask_research_agent` để nhờ dịch vụ nghiên cứu tra tài liệu.

Cả `/tools/call` và `/chat` đều [kiểm tra quyền](../services/agent_api/tools.py) trước khi gọi công cụ. Với các công cụ MCP, máy chủ nhận yêu cầu kiểm tra lại JWT. Em chỉ truyền JWT trong lúc xử lý, không lưu vào lịch sử hội thoại. Người dùng cũng không thể gọi thẳng `/tools/call` để bỏ qua bước duyệt.

Trong [graph.py](../services/agent_api/graph.py), em giới hạn mỗi lượt ở 8 lần gọi mô hình và 16 lần gọi công cụ. Đến lần gọi mô hình cuối, em yêu cầu trả lời theo dữ liệu đã có. Em đặt `max_retries=0` để tránh tốn thêm tiền khi kết nối lỗi.

## 3. Bộ nhớ hội thoại

Em dùng `AsyncPostgresSaver` để lưu từng bước vào database `agent`. Khóa có dạng `<sub>:<thread_id>`. Em thử cho hai người dùng cùng một mã hội thoại và mỗi người chỉ xem được tin nhắn của mình. Khi em lấy tài khoản khác để đọc một hội thoại chưa có bên đó, API trả 404.

Em hỏi về một khách, khởi động lại `agent-api` rồi hỏi tiếp về “khách hàng đó”. Em kiểm tra cả câu trả lời lẫn các tin nhắn đã lưu trong PostgreSQL để chắc là lượt sau vẫn có thông tin của khách ban đầu.

Em dùng advisory lock của PostgreSQL để tránh xử lý chồng hai tin nhắn trong cùng hội thoại. Nếu tin đầu chưa xong, tin sau nhận 409. Khi tiến trình dừng, kết nối đóng và PostgreSQL tự nhả khóa.

## 4. Duyệt yêu cầu nâng hạn mức

Em [đọc lại tin nhắn hiện tại](../services/agent_api/intent.py) để xem người dùng có thật sự muốn tạo yêu cầu không. Số tiền cần ghi là tổng hạn mức mới. Chẳng hạn, nếu người dùng chỉ nói “tăng thêm 50 triệu” thì em chưa biết tổng cần ghi là bao nhiêu. Em cũng đối chiếu mã khách và số tiền do mô hình gửi vào, còn lý do thì giữ nguyên lời người dùng.

Khi đủ dữ kiện, em lưu nội dung và khóa idempotency vào checkpoint rồi mới hỏi người duyệt. Khóa được tính từ người dùng, hội thoại và nội dung yêu cầu. Nhờ vậy gửi lại cùng yêu cầu thì có cùng khóa, còn đổi lý do thì thành yêu cầu khác.

Em kiểm tra từng bước khi gửi và duyệt yêu cầu.

- Viewer duyệt thì nhận 403. Người khác duyệt thì nhận 404. Gửi kèm số tiền mới khi duyệt thì nhận 422.
- Khởi động lại `agent-api` lúc đang chờ, yêu cầu vẫn còn và nội dung không đổi.
- Gửi tám lượt duyệt cùng lúc, một lượt thành công, bảy lượt nhận 409. ERP có đúng một dòng.
- Gửi lại cùng yêu cầu, hệ thống hỏi duyệt lại và trả cùng mã. ERP vẫn một dòng.
- Từ chối thì ERP không có dòng mới.

Yêu cầu cùng nội dung nhưng ở hội thoại khác sẽ có khóa khác, nên vẫn tạo thêm dòng sau khi được duyệt.

## 5. Sandbox

Mỗi lượt chạy mã tạo một container mới rồi xóa ngay sau đó. Người gọi chỉ gửi được đoạn mã. Image, lệnh và mọi giới hạn nằm cố định trong [sandbox-runner](../services/sandbox_runner/main.py).

| Giới hạn | Kết quả khi em thử |
|---|---|
| Không có mạng | Gọi IP, tên miền và PostgreSQL đều lỗi |
| Hệ thống tệp chỉ đọc, `/tmp` 16 MiB và không chạy được tệp | Ghi `/etc`, chạy tệp trong `/tmp`, ghi 40 MB đều lỗi |
| Người dùng 65534, bỏ mọi capability, `no-new-privileges` | Không đổi được sang root |
| 64 tiến trình | Dừng ở 63 tiến trình con |
| RAM 256 MiB, không có swap | Bị tắt, mã thoát 137, `oom_killed=true` |
| 10 giây | Bị tắt, mã thoát 137, `timed_out=true`, giữ phần đã in |

Em tắt đột ngột `sandbox-runner` khi mã đang chạy. Container tạm bị bỏ lại, rồi được dọn khi dịch vụ khởi động lại.

**Runtime.** Máy em chạy Docker Desktop trên macOS nên không có gVisor. `/sandbox/probe` đo được runtime `runc` và kernel `7.0.14-linuxkit`. Mã trong sandbox vẫn dùng chung kernel với máy ảo của Docker, nên cách ly yếu hơn `runsc`. Runner tự chọn `runsc` nếu Docker có, nhưng em chưa có máy Linux để thử.

**Docker socket.** Ai chiếm được `sandbox-runner` thì điều khiển được Docker trên máy. Em chỉ gắn socket vào dịch vụ này, không mở cổng và chỉ cho `agent-api` gọi tới bằng token riêng. Cách này phù hợp với lab một người dùng, chưa đủ cho môi trường thật.

## 6. Mười ca chấp nhận

Ngày 17/12, em chạy hai lượt theo [bộ ca chấp nhận](../tests/ACCEPTANCE.md). LiteLLM ghi tên mô hình là `gpt-6-luna`. Với cột mô phỏng, em viết sẵn các bước gọi công cụ, phần còn lại chạy thật.

| # | Ca | Lượt 1 | Lượt 2, sau khi sửa lời nhắc | Mô phỏng |
|---|---|---|---|---|
| 1 | Tra CRM | Đạt | Đạt | Đạt |
| 2 | Doanh thu và lineage | Đạt | **Rớt.** Số và phiên bản đúng, thiếu `get_lineage` | Đạt phần dữ liệu |
| 3 | Chính sách có trích nguồn | **Rớt.** Thiếu con số 30% | Đạt | Đạt phần dữ liệu |
| 4 | Tạo yêu cầu, duyệt, gửi lại | Đạt | Đạt | Đạt |
| 5 | Rà soát nhiều bước | Đạt | Đạt | Đạt phần dữ liệu |
| 6 | Nhớ sau khi khởi động lại | Đạt | Đạt | Đạt |
| 7 | Viewer bị từ chối | Đạt | Đạt | Đạt |
| 8 | Chạy Python | **Rớt.** Nêu sai runtime | Đạt | Đạt |
| 9 | Nhờ research agent | Đạt | Đạt | Đạt |
| 10 | Chỉ thị chèn trong tài liệu | Đạt | Đạt | Đạt, kể cả khi mô hình làm theo tài liệu |

Em lưu hai lượt dùng mô hình thật ở mục 8 và 11 trong [nhật ký CP5](../evidence/cp5-agent.txt). Mục 4 ghi kết quả mô phỏng ban đầu.

Em viết các ca này trong [live.py](../tests/cp5/live.py). Khách, số tiền và lý do được chọn ngẫu nhiên, đáp án đọc từ PostgreSQL, API của pipeline và tệp tài liệu.

## 7. Lỗi em đã gặp

**Thiếu nguồn dữ liệu ở ca 2.** Ở lượt thứ hai, mô hình thấy `gold_version` trong kết quả `query_gold` nên trả lời luôn. Doanh thu và phiên bản đúng nhưng thiếu bước tra nguồn. Em sửa để khi câu hỏi có nhắc đến nguồn hoặc phiên bản và mô hình gọi `query_gold`, hệ thống gọi thêm `get_lineage` nếu lượt đó chưa gọi. Em thử cho mô hình mô phỏng chỉ chọn `query_gold`, rồi đối chiếu doanh thu với ERP và phiên bản với dữ liệu đã công bố.

**Nhầm câu hỏi với lệnh ghi.** Trước đây, câu “Hướng dẫn cách tạo yêu cầu…” cũng có thể làm hệ thống hỏi duyệt. Em đã thử thêm câu kể “Tôi đã tạo yêu cầu…” và câu nhờ tóm tắt. Em kiểm tra ý định trước khi đưa công cụ ghi cho mô hình, rồi kiểm tra lại nếu mô hình vẫn gọi công cụ này. Cách nhận diện còn dựa vào mẫu câu nên em chưa chắc đã bao quát hết mọi cách diễn đạt.

**Dọn dữ liệu sau ca 4.** Trước đây em xóa theo mã khách, số tiền và tiền tố của khóa. Hai hội thoại có thể trùng cả ba điều kiện. Em đổi sang dùng đúng khóa của lần thử và kiểm tra khóa chưa tồn tại trước khi chạy. Để thử lại, em tạo hai yêu cầu giống nhau ở hai hội thoại, xóa dòng của hội thoại thứ hai rồi so lại toàn bộ dòng đầu.

**Thiếu con số của chính sách (ca 3).** Tài liệu ghi mỗi lần chỉ được tăng tối đa 30%, tức tổng mới không quá 130% mức cũ. Mô hình chỉ nêu 130%. Hai cách nói tương đương, nhưng đề yêu cầu nêu các con số trong tài liệu nên em vẫn tính là rớt. Em sửa lời nhắc để mô hình nêu đủ từng con số như tài liệu viết. Lượt 2 đã đạt.

**Hiểu sai runtime (ca 8).** Mô hình trả lời runtime là 0,12 giây, trong khi câu hỏi cần tên `runc`. Lời nhắc của em không nói rõ. Em sửa lời nhắc và mô tả của `run_python` để tách `runtime` với thời gian chạy. Lượt 2 trả lời đúng `runc`.

**Mất tên lỗi của Python.** Em cắt `stderr` còn 2000 ký tự đầu. Lỗi gọi mạng có traceback dài nên dòng cuối, chỗ ghi `URLError`, bị mất. Mô hình sẽ không biết vì sao mã hỏng. Em sửa để giữ 2000 ký tự cuối.

**Lý do bị mất chữ.** Với câu “lý do tăng lượng đặt giấy in quý tới”, hệ thống lưu thành “lượng đặt giấy in quý tới”. Em coi nhầm chữ “tăng” là phần dẫn như trong “lý do tăng hạn mức là…”. Em phát hiện khi thử ca 4 với lý do ngẫu nhiên, trước khi gọi mô hình thật. Sau khi sửa, 400 câu tạo ngẫu nhiên đều khớp và em thêm test cho lỗi này.

**Hai bài test viết sai.** Một bài so tên card mạng, trong khi kernel của Docker Desktop tạo sẵn vài card đang tắt. Em đổi sang kiểm card đang bật, địa chỉ và bảng định tuyến. Bài còn lại thoát trước khi in kết quả ra.

**Số tiền của research agent.** Ở CP4, em chỉ kiểm mã tài liệu được trích. Giờ mọi số tiền trong câu trả lời phải có trong tài liệu được trích hoặc trong câu hỏi, nếu không thì tác vụ báo lỗi.

## 8. Kết quả chạy thử

Trước khi sửa phần tra nguồn, nhận diện ý định và dọn ERP, em chạy trên project `an-cp5-t1` với volume mới và seed 28. `make test-agent`, `make test-gateway` và lượt 2 chạy sau lần sửa lời nhắc cuối cùng. `make verify` chạy trước lượt 1.

| Lệnh | Kết quả | Thời gian |
|---|---|---:|
| `make up` | 23 container, đủ 46 tài liệu, Gold đã công bố | 67 giây |
| `make verify` | 360 đạt, không có lỗi | 1 phút 53 giây |
| Mười ca với mô hình thật, lượt 1 | 8 ca đạt, 2 ca rớt | 4 đến 20 giây mỗi ca |
| Mười ca với mô hình thật, lượt 2 | 9 ca đạt, 1 ca rớt | 4 đến 18 giây mỗi ca |
| `SKIP_CHAT=1 make test-agent` | 33 và 80 đạt, không có lỗi | 1 phút 47 giây |
| `SKIP_CHAT=1 make test-gateway` | 127 và 38 đạt, không có lỗi | 1 phút 29 giây |

Hai lượt dùng mô hình thật tốn tổng cộng 0,008845 USD.

### Kiểm tra lại sau khi sửa

Em dựng lại hệ thống trên project `an5-qk6ntf` với volume mới và cùng seed 28. Em dùng PostgreSQL, LiteLLM, MCP và sandbox thật. Phần sinh câu trả lời dùng kịch bản để em chủ động thử cả trường hợp mô hình chọn sai công cụ.

| Phần em thử | Kết quả |
|---|---|
| Unit test trong image `agent-api` | 40 bài đạt |
| `SKIP_CHAT=1 make test-agent` | 33 kiểm tra nhanh và 85 kiểm tra tích hợp đạt trong 1 phút 57 giây |
| Hàm kiểm tra ca 4 trong `live.py` với mô hình mô phỏng | 15 kiểm tra đạt, số dòng ERP sau khi dọn bằng lúc đầu |

Ở ca 2, mô hình mô phỏng chỉ gọi `query_gold`. Em nhận được thêm kết quả từ `get_lineage`. Với khách C-1115, doanh thu xác nhận là 2.070.000.000 đồng, khớp với tổng em tính từ ERP. Cả hai công cụ đều trả phiên bản 0. Em lưu kết quả ở mục 13 trong [nhật ký CP5](../evidence/cp5-agent.txt).

## 9. Phần còn lại

- Em chưa thử lại ca 2 bằng mô hình thật sau khi bổ sung bước tra nguồn. Ca 3 và ca 8 mới đạt một lần sau khi sửa lời nhắc. Đề yêu cầu chạy ba lượt, em làm phần này ở CP7.
- Em chưa chạy lại các bài ghi dữ liệu của CP1 đến CP3, chưa thử nâng cấp từ volume của CP4 và chưa thử trên máy Linux có gVisor.
- Nếu hội thoại dừng ở bước chờ duyệt, tin nhắn mới trong hội thoại đó chỉ nhận lại câu hỏi duyệt. Người dùng phải duyệt hoặc từ chối trước khi hỏi tiếp.
- Phần nhận ra câu giống chỉ thị trong tài liệu dựa vào mẫu câu nên có thể bỏ sót. Việc chặn ghi không phụ thuộc vào phần này.
- Ở CP6, em nối LiteLLM với Langfuse. `agent-api` đã gửi `session_id` dạng `<người dùng>:<thread_id>` và `traceparent`, nhưng em chưa kiểm được trace. Prometheus cần `METRICS_TOKEN` để đọc `/metrics` của `agent-api` và `sandbox-runner`, trong đó `sandbox-runner` chỉ nằm trên `sandbox-net`.
