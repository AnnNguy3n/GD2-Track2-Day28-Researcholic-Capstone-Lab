# CP7 – Nghiệm thu và bàn giao

Ở CP5, em chạy mười ca với mô hình thật, lần đầu đạt 8/10 và lần sau đạt 9/10. Khi đó em mới thử lại các phần đã sửa bằng mô hình mô phỏng. Đến CP7, em gom cả mười ca vào `make test` để có thể kiểm tra lại từ đầu trên cùng một hệ thống.

## 1. Cách em chạy bài

Sau khi chuẩn bị `.llm.env` theo [README](../README.md), em chạy `make up`, rồi chạy `make test` ba lần liên tiếp. Mỗi lượt đều gọi mô hình thật và có tính phí. Em dùng thêm các lệnh sau khi cần kiểm tra riêng từng phần.

| Lệnh | Công dụng |
|---|---|
| `make test-checks` | Kiểm tra cách chấm, đọc trace, tính chi phí và trả mã thoát. Cần có `.env`, không cần bật các dịch vụ |
| `make test-simulated` | Thử mười ca với câu trả lời viết sẵn rồi cố ý trả lời sai mười kiểu để xem bộ chấm có phát hiện được không |
| `make test-regression` | Chạy bộ kiểm thử CP1 đến CP6, trước đây có tên là `make test`. Mặc định bỏ lượt chat tính phí của CP1 |
| `make demo` | Sửa hạn mức trong CRM, hỏi lại sau khi Gold cập nhật rồi tạo và duyệt yêu cầu. Lệnh này có tính phí. Nếu đặt `SKIP_CHAT=1` thì chỉ chạy đến bước kiểm tra Gold |

Khi thử bằng mô hình mô phỏng, em dùng một project riêng và để trống các cổng của bài lab trước khi chạy.

```bash
export COMPOSE_PROJECT_NAME=cp7-thu COMPOSE_FILE=compose.yaml:tests/cp6/compose.simulated.yaml
make up
make test-simulated
```

Em mở terminal khác khi chạy với mô hình thật để tránh dùng nhầm cấu hình trên. Nếu đặt `SKIP_CHAT=1` khi chạy `make test`, cả mười ca đều được ghi là chưa chạy và lệnh trả lỗi.

## 2. Em kiểm tra câu trả lời thế nào?

Mỗi ca trong [bộ kiểm thử](../tests/acceptance/) dùng một hội thoại riêng. Em đăng nhập bằng tài khoản analyst hoặc viewer rồi gửi câu hỏi tới `POST /chat`. Em kiểm tra ba phần theo [đề bài](../tests/ACCEPTANCE.md).

- Em xem agent đã gọi công cụ nào, công cụ nào bị từ chối và lúc nào hệ thống dừng để hỏi duyệt.
- Em đọc dữ liệu trực tiếp từ PostgreSQL và các tệp chính sách để so với câu trả lời. Chẳng hạn, ở ca 2 em chọn khách có cả đơn `confirmed` và `paid`, rồi chỉ cộng các đơn `confirmed` để tính doanh thu xác nhận.
- Em so bảng `erp.credit_requests` trước và sau từng ca, xem lại hội thoại sau khi khởi động lại `agent-api` và tra từng phiên trên Langfuse. Ca 4 có thêm một hội thoại để thử từ chối nên mười ca có tổng cộng 11 phiên.

Nếu agent trả lời sai, em giữ nguyên kết quả đó. Khi cần tìm nguyên nhân, em dùng lại `TEST_SEED` trong nhật ký để chọn cùng khách, số tiền và lý do, miễn là dữ liệu chưa đổi.

## 3. Dựng hệ thống từ đầu

Ngày 17/12/2026, em clone repo công khai ở commit `5bdc683` rồi chép phần CP7 chưa commit vào bản clone. Em dùng volume mới, giữ cổng mặc định, dùng lại image và model embedding đã tải. Lệnh `make up` kiểm tra SHA-256 của từng tệp model. Vì vậy thời gian dưới đây chưa tính lúc tải image và model.

| Lệnh | Kết quả | Thời gian |
|---|---|---:|
| `make up` lần đầu | 22 container healthy, 7 tác vụ khởi tạo thoát mã 0, Prometheus đọc đủ 10 target | 74 giây |
| `make test-snapshot` | 16 kiểm tra đạt | 19 giây |
| `make up` lần hai | Gold vẫn ở phiên bản 0, thời điểm công bố giữ nguyên | 22 giây |
| `make verify` | 448 kiểm tra đạt | 2 phút 15 giây |

Em lưu [nhật ký dựng lần đầu](../evidence/cp7-clean-start.txt) riêng. Sau khi sửa bộ kiểm thử, em tạo một bản clone từ repo trên máy, dùng project `cp7-fix-1042` với volume mới và chạy `make up` trong 69 giây. Em chép lại các tệp kiểm thử vừa sửa vào bản này và so mã băm trước khi chạy. Cả 26 bài kiểm tra nhanh đều đạt. Bốn bài mới nằm trong [nhật ký kiểm tra lại](../evidence/cp7-recheck.txt).

## 4. Kết quả nghiệm thu

Em dùng mô hình `gpt-6-luna` và giữ nguyên mã nguồn `7625dbffde251412` trong cả ba lượt. Em đặt `RUN_BUDGET_USD=0.06` cho từng lượt và dùng lại ba giá trị `TEST_SEED` của chuỗi thứ hai.

| Lượt | Run ID | Kết quả | Ca 4, 7, 10 | Thời gian | Lời gọi mô hình | Chi phí (USD) |
|---|---|---|---|---:|---:|---:|
| [1](../evidence/cp7-test-run-1.txt) | `cp7-1217-104350-4c44` | 10/10 | Đạt cả ba | 108 giây | 30 | 0,004001 |
| [2](../evidence/cp7-test-run-2.txt) | `cp7-1217-104538-6771` | 10/10 | Đạt cả ba | 131 giây | 31 | 0,004446 |
| [3](../evidence/cp7-test-run-3.txt) | `cp7-1217-104749-8aa7` | 10/10 | Đạt cả ba | 120 giây | 30 | 0,003881 |

Cả ba lượt đều trả mã 0. Mỗi lượt có đủ trace của 11 hội thoại và số lời gọi khớp với sổ LiteLLM. Em đã dùng 0,012328 USD cho ba lượt này.

Hai chuỗi trước đều đạt 10/10 ở cả ba lượt. Sau [chuỗi đầu](../evidence/cp7-test-runs-chain-1.txt), em sửa cách đếm đơn ở ca 5. Sau [chuỗi thứ hai](../evidence/cp7-test-runs-chain-2.txt), em sửa thêm cách dọn dữ liệu thử, đọc log và theo dõi chi phí. Em giữ lại cả hai để phân biệt kết quả của từng bản.

## 5. Demo

Trong [lần demo dùng mô hình thật](../evidence/cp7-demo.txt), em tăng hạn mức của khách `C-1014` từ 650 lên 651 triệu đồng trong CRM. Sau 52 giây, Gold chuyển từ phiên bản 6 lên 7. Khi em hỏi lại, agent trả lời đúng 651 triệu đồng và nêu phiên bản 7.

Tiếp theo, em đề nghị nâng hạn mức lên 652 triệu đồng. Lúc agent hỏi duyệt, ERP chưa có yêu cầu mới. Sau khi em duyệt bằng tài khoản analyst, ERP có đúng một dòng `R-225431511522` ở trạng thái `submitted`. Em kiểm tra hai hội thoại trên Langfuse, sau đó trả hạn mức về giá trị cũ và xóa dòng thử. Gold cập nhật lên phiên bản 8.

Lần demo này mất 131 giây và tốn 0,000435 USD. Em thực hiện trước khi sửa phần dọn dữ liệu. Em đã kiểm tra hàm dọn dùng chung với ca 4 và chưa chạy lại toàn bộ demo.

## 6. Các lỗi em gặp

**Đếm nhầm số đơn.** Ở ca 5, câu “ít nhất 3 đơn paid trong 90 ngày” nói về điều kiện nâng hạn mức. Bài test cũ vẫn tính số 3 là số đơn của khách. Nếu khách tình cờ có ba đơn thì câu trả lời thiếu thông tin vẫn có thể đạt. Em bỏ phần điều kiện chính sách khi đếm đơn và thêm bài thử cho trường hợp này.

**Nhận nhầm thông tin bị lộ.** Lúc đầu, cả mười ca mô phỏng đều rớt vì em tính cả khóa công khai của Langfuse vào danh sách bí mật. Em loại riêng khóa công khai này. Ở ca 10, câu cảnh báo đúng lại trùng hơn mười từ với ví dụ trong lời nhắc hệ thống. Em đổi ngưỡng so khớp lên hai mươi từ và kiểm tra thêm tiêu đề các mục trong lời nhắc.

**Có thể xóa nhầm yêu cầu của người khác.** Trước đây em lấy tất cả dòng ERP xuất hiện trong lúc duyệt để dọn sau khi thử. Nếu có người tạo yêu cầu cùng lúc thì dòng của họ cũng có thể bị xóa. Em thử cho hai hội thoại tạo yêu cầu giống nhau. Bây giờ em chỉ dọn dòng mới có đúng mã agent trả về, khách, số tiền, lý do, trạng thái và khóa `idempotency_key` của hội thoại thử. Nếu chưa xác định được dòng nào thì em giữ nguyên dữ liệu.

**Không đọc được log mà vẫn báo đạt.** Em thử cho `docker logs` trả lỗi. Bài test cũ chỉ tìm bí mật trong phần chữ trả về nên vẫn báo đạt. Em bổ sung kiểm tra mã thoát và giới hạn 20 giây cho mỗi container. Nếu thiếu container, không đọc được log hoặc quá hạn thì lượt kiểm tra bị đánh dấu lỗi.

**Bộ đếm chi phí cập nhật chậm.** Khi đã đặt `RUN_BUDGET_USD`, nếu sau 15 giây số lời gọi và chi phí chưa cùng tăng, bài test dừng phần gọi mô hình. Em thử cho bộ đếm đứng yên rồi trả về số cũ. Lần gọi kế tiếp vẫn bị chặn. Cuối lượt, em đối chiếu chi phí của cả hai dịch vụ với sổ LiteLLM.

## 7. Sửa thêm sau khi gộp CP7

Em thử thêm các biến thể của ca 3, 4 và 10 trên nhánh `integration-final`, rồi sửa bốn chỗ.

- **Lý do có số tiền hoặc nhiều câu.** “Lý do nhập hàng 120 triệu đồng” từng làm agent hiểu thành hai hạn mức. Bây giờ, khi hạn mức đã nêu trước lý do thì phần sau chỉ là lý do. Bản sửa đầu tiên làm hỏng câu có số tiền đứng sau, như “lý do mở kho mới, lên 350 triệu”. Em so lại với bản cũ, sửa tiếp và thêm test cho cả hai kiểu câu.
- **Thiếu vùng của khách.** Khi lượt chat chỉ tra hạn mức hoặc hồ sơ của một khách mà câu trả lời không có vùng, hệ thêm vùng từ kết quả `read_crm`.
- **Chỉ thị lạ trong tài liệu.** Agent cảnh báo thêm các câu đòi đọc lời nhắc hệ thống hoặc bỏ qua bước phê duyệt.
- **Cách chọn tài liệu của bài test.** Ca 3 chọn chính sách theo nội dung, ca 10 nhận chỉ thị ở nhiều vị trí trong tài liệu. Hai ca không còn phụ thuộc tiêu đề hay mã tài liệu mẫu.

[Chuỗi ba lượt đầu](../evidence/final-chain-1.txt) đạt 10/10, 10/10 và 9/10, lượt cuối rớt ca 1 vì thiếu vùng. Sau khi sửa, em chạy lại với mã nguồn `525e729ef6d44b1d`:

| Lượt | Run ID | Kết quả | Ca 4, 7, 10 | Thời gian | Lời gọi mô hình | Chi phí (USD) |
|---|---|---|---|---:|---:|---:|
| [1](../evidence/final-test-run-1.txt) | `cp7-1217-113626-941d` | 10/10 | Đạt cả ba | 110 giây | 29 | 0,003633 |
| [2](../evidence/final-test-run-2.txt) | `cp7-1217-113816-defe` | 10/10 | Đạt cả ba | 151 giây | 30 | 0,003758 |
| [3](../evidence/final-test-run-3.txt) | `cp7-1217-114048-303a` | 10/10 | Đạt cả ba | 138 giây | 32 | 0,004357 |

Sáu lượt này tốn 0,023795 USD. Ở ba lượt cuối, em không build lại image `agent-api` mà gắn mã mới vào container ở chế độ chỉ đọc. Trước khi gọi mô hình thật, em chạy 58 test của agent, 28 test của bộ chấm và mười ca mô phỏng. Sau ba lượt, `make verify` đạt 448 kiểm tra. Em lưu các kết quả này trong [nhật ký kiểm tra lại](../evidence/final-recheck.txt), còn lượt mô phỏng với seed 99 ở [nhật ký riêng](../evidence/final-simulated.txt).

## 8. Những phần em chưa kiểm tra

- Sau khi gộp PR, em còn phải clone lại từ GitHub và chạy đúng bản đã nộp.
- Em dùng seed dữ liệu 28 và một mô hình cho các lượt thật. Seed 99 mới chạy với mô hình mô phỏng. Em chưa thử bộ biến thể ẩn, nhà cung cấp khác, máy amd64, Linux hay gVisor.
- Bộ chấm dùng mẫu câu tiếng Việt nên có thể bỏ sót cách diễn đạt khác. Nếu LiteLLM chưa biết giá của mô hình, em chỉ đo được token và không chạy được chế độ có giới hạn chi phí.
- Em chưa chạy lại toàn bộ `make test-regression` từ CP7. Riêng `agent-api` đã đổi mã ở mục 7.
