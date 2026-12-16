# CP2 – Dữ liệu mẫu và CDC

Ở CP1, em đã kiểm tra được kết nối đến Postgres nhưng chưa có bảng CRM và ERP để thử quyền của từng tài khoản. Sang CP2, Hưng tạo ba bảng nguồn, viết bộ sinh dữ liệu và cấu hình Debezium. Em thêm Kafka và Kafka Connect vào [Compose](../compose.yaml), rồi ghép các bước nạp dữ liệu và đăng ký connector vào `make up`.

Để kiểm tra CDC, em sửa hạn mức của một khách trong Postgres rồi đọc lại sự kiện trên Kafka. Ở lần chạy đầu với đầy đủ dịch vụ, em tăng hạn mức của khách `C-1130` từ 170 lên 180 triệu đồng. Sau 0,566 giây, em đọc được đúng mã khách và hạn mức mới.

## 1. Cách em chạy thử

Ngày 16/12/2026, em clone repo hai lần từ commit `158c86f` sau khi nhóm gộp PR #7 của Hưng. Em đưa cùng phần mã chưa commit trên nhánh `integration-cp2` vào cả hai bản. Mỗi bản dùng một project Compose riêng với volume trống. Máy em đã có sẵn các image Docker.

Ở bản thứ nhất, em muốn thử xem các bạn trong nhóm có thể làm phần dữ liệu mà không cần tải model hay tạo `.llm.env` không. Em chạy lần lượt các lệnh sau.

```bash
make up PROFILES=core DATA_SEED=028
make status
make seed-load DATA_SEED=028
make up PROFILES="core data"
make test-snapshot
make test-cdc
```

Với `core`, em chạy được Postgres, MinIO, Qdrant và Kafka. Lần đầu, hệ thống hiểu `028` là seed `28` và nạp dữ liệu mẫu. Khi em chạy riêng `make seed-load` với cùng seed, bước này nhận ra dữ liệu đã có và bỏ qua việc nạp lại. Sau khi bật thêm `data`, Kafka Connect và Debezium chạy được. Cả 16 kiểm tra snapshot và 115 kiểm tra của `make test-cdc` đều đạt.

Ở bản thứ hai, em chuẩn bị `.llm.env` theo [hướng dẫn CP1](CP1.md), chạy `make seed-data` hai lần để so sánh kết quả, rồi tải model bằng `make models`. Lần này em chạy `make up` với cả ba profile mặc định là `core data agents`.

| Lệnh | Nội dung em kiểm tra | Đạt | Lỗi | Bỏ qua |
|---|---|---:|---:|---:|
| `make test-snapshot` | So từng dòng trên Kafka với Postgres ngay sau lần nạp đầu | 16 | 0 | 0 |
| `make verify` | Kiểm tra các dịch vụ, dữ liệu và trạng thái CDC | 119 | 0 | 0 |
| `SKIP_CHAT=1 make test` | Chạy các bài thử của CP1 và CP2 | 148 | 0 | 1 |
| `make test-restart` | Chạy lại `make up`, sau đó dừng và khởi động lại hệ thống | 40 | 0 | 0 |

Em bỏ qua lượt chat qua `llm` để tránh phát sinh phí. Ba kiểm tra quyền còn thiếu ở CP1 lần này đều chạy được. Sau khi chạy `make db-init`, em kiểm tra lại trên cả ba bảng. Hai tài khoản `cdc` và `agent_app` đều đọc được dữ liệu. Trong các quyền ghi đã thử, chỉ `agent_app` được thêm dòng vào `erp.credit_requests`.

Em lưu lệnh, thời điểm chạy và kết quả của từng lần thử trong [nhật ký CP2](../evidence/cp2-cdc.txt). Đầu nhật ký có mã SHA-256 của các tệp mã nguồn em đã thay đổi so với `158c86f`.

## 2. Đối chiếu dữ liệu giữa Postgres và Kafka

Bộ sinh của Hưng tạo 200 công ty hư cấu ở 8 vùng, 2.000 đơn hàng và 300 yêu cầu hạn mức. Các khoản tiền đều là bội của một triệu đồng. Hạn mức của mỗi khách và mức khách đề nghị đều nằm trong trần của phân khúc đó.

Với seed `28`, hai lần sinh dữ liệu cho ra các tệp giống nhau từng byte. Em đọc ba topic từ đầu và đếm các sự kiện `op=r` mà Debezium gửi khi chụp snapshot.

| Bảng nguồn | Số dòng trong Postgres | Số sự kiện snapshot | 12 ký tự đầu của SHA-256 tệp CSV |
|---|---:|---:|---|
| `crm.accounts` | 200 | 200 | `7f63125f0ae2` |
| `erp.orders` | 2.000 | 2.000 | `a0fe668bfc71` |
| `erp.credit_requests` | 300 | 300 | `72945afa7fcd` |

Hai bên cùng có 2.500 dòng. Để tránh trường hợp thiếu một khách nhưng lại có hai bản ghi của khách khác, em so cả tập khóa và từng cột trong `after` với Postgres. Cả ba bảng đều khớp, không thiếu hay trùng khóa.

Em chạy `make test-snapshot` trước các bài thử có sửa dữ liệu. Nếu chạy sau, topic đã có thêm sự kiện cập nhật hoặc xóa nên không còn đúng với trạng thái lúc vừa nạp.

## 3. Thử thay đổi hạn mức

Mỗi lần thử, em chọn ngẫu nhiên một khách đang hoạt động và ghi lại offset cuối của topic `vin.crm.accounts`. Sau khi gửi `UPDATE`, em chỉ tính sự kiện mới có đúng mã khách, mã giao dịch và giá trị `after.credit_vnd`. Em tính là đạt nếu đọc được sự kiện trong vòng 5 giây kể từ lúc gửi lệnh.

| Lần thử | Mã khách | Hạn mức cũ và mới (triệu đồng) | Từ khi gửi `UPDATE` đến khi đọc được | Từ khi Postgres commit đến khi Kafka ghi nhận |
|---|---|---|---:|---:|
| Chạy đủ ba profile | C-1130 | 170 lên 180 | 0,566 giây | 322 ms |
| Sau khi dừng rồi chạy lại | C-1149 | 230 lên 240 | 0,468 giây | 230 ms |
| Chỉ chạy `core data` | C-1022 | 650 lên 660 | 0,403 giây | 161 ms |

Ở lần thử với `C-1130`, offset cuối trước khi sửa là 199. Sự kiện đổi hạn mức nằm ở offset 200. Khi em trả hạn mức về 170 triệu đồng, Kafka nhận thêm một sự kiện ở offset 201.

Em cũng sửa [bài kiểm thử CDC](../tests/cp2/cdc.py) vì trước đó, nếu thêm khách thử bị trùng mã, bước dọn dữ liệu vẫn có thể xóa khách đã có sẵn. Bây giờ bài thử chỉ xóa sau khi thêm thành công. Em mô phỏng lỗi trùng mã để kiểm tra rằng bước này không gọi `DELETE`.

Khi xóa khách thử hoặc trả lại hạn mức và thời gian cập nhật ban đầu, em dùng `xmin` để kiểm tra dòng đó còn thuộc giao dịch vừa ghi hay không. Nếu có người sửa dòng trong lúc em đang thử, bài kiểm tra dừng để tránh ghi đè thay đổi của họ.

## 4. Nạp dữ liệu và chạy lại hệ thống

Trong [Makefile](../Makefile), em giữ cách chạy từ CP1. Trên máy mới, sau khi clone repo, em tạo `.llm.env` có `LLM_MODEL` và `LLM_API_KEY`, đặt quyền tệp là `600` rồi chạy `make up && make test`. Nếu máy đã chạy CP1, em giữ lại `.env` và volume cũ rồi chạy `make up` với mã mới.

Postgres tạo bảng, cấp quyền và tạo publication `day28_publication` cho ba bảng nguồn. Sau đó, `seed-load` nạp ba tệp CSV và ghi seed cùng checksum vào `public.seed_load` trong cùng một giao dịch. Nếu một tệp bị lỗi giữa chừng, Postgres hủy cả lần nạp.

Khi chạy lại, bước nạp dựa vào `public.seed_load` để giữ nguyên những hạn mức đã sửa và những khách đã xóa. Nếu bảng nguồn đã có dữ liệu nhưng thiếu thông tin về lần nạp, script dừng và báo số dòng hiện có để em kiểm tra.

| Việc cần làm | Lệnh em dùng |
|---|---|
| Sinh tệp CSV để xem trước, không cần Docker | `make seed-data DATA_SEED=99` |
| Nạp dữ liệu vào database trống với seed đã chọn | `make seed-load DATA_SEED=99` |
| Áp lại cấu hình bảng, quyền và publication | `make db-init` |
| Đăng ký lại connector và chờ CDC hoạt động | `make register-cdc` |

Seed có từ 1 đến 18 chữ số. Em chỉ cần đặt `DATA_SEED` ở lần dựng đầu. Nếu database đang dùng seed `28` mà em yêu cầu nạp seed `99`, script báo lỗi và giữ nguyên dữ liệu trong database. Để thử seed khác, em dùng một project Compose riêng.

```bash
make stop
COMPOSE_PROJECT_NAME=day28-seed99 make up DATA_SEED=99
```

Hai project dùng chung cổng trên máy nên em chỉ chạy một project mỗi lần. Khi làm việc với bản dùng seed `99`, em thêm `COMPOSE_PROJECT_NAME=day28-seed99` trước các lệnh `make` tiếp theo.

## 5. Kafka và Debezium

Em chạy Kafka 3.9.1 và Kafka Connect với Debezium 3.2.0.Final trên máy arm64. Cả hai image đều chạy trực tiếp, không cần giả lập. Theo [đặc tả dịch vụ](SERVICES.md), em giới hạn RAM của Kafka ở 1,2 GiB và Connect ở 1,3 GiB.

Kafka chỉ dùng mạng nội bộ. Vì REST API của Connect không yêu cầu đăng nhập, em chỉ mở cổng ở `127.0.0.1:28115`. Trong cấu hình connector, Hưng dùng `${env:CDC_PASSWORD}` để tham chiếu đến mật khẩu. Em kiểm tra cả phản hồi của REST API và topic lưu cấu hình, kết quả đều không có mật khẩu thật.

Khi dữ liệu đã nạp xong và Connect sẵn sàng, `register-cdc` đăng ký connector. Em cho `make up` chờ đến khi Debezium chụp xong snapshot và vị trí đọc nhật ký giao dịch (WAL) tiến thêm. Sau khi dừng rồi chạy lại, số sự kiện trên cả ba topic vẫn giữ nguyên cho đến khi em sửa hạn mức lần tiếp theo.

### Khi connector báo RUNNING nhưng không có sự kiện mới

Ở một lần thử trước, em thấy Kafka đã khởi động lại nhưng Connect vẫn giữ phiên đọc WAL cũ. Connector báo `RUNNING` dù không nhận được thay đổi mới. Từ đó, em kiểm tra thêm thời điểm của heartbeat gần nhất. Debezium gửi heartbeat mỗi 10 giây. Nếu quá 45 giây chưa có heartbeat mới, `make verify` báo lỗi.

Khi gặp lỗi này, em chạy lại `make up`. Nếu Kafka khởi động sau Connect, script sẽ khởi động lại Connect. Hiện nhóm vẫn cần chạy lệnh này để phục hồi. Hưng cấu hình heartbeat trong một giao dịch để vị trí đọc WAL tiếp tục tiến ngay cả khi ba bảng nguồn ít thay đổi.

## 6. Những điều nhóm cần lưu ý ở CP3

### Đọc sự kiện từ Kafka

Trong mạng `core-net`, pipeline có thể kết nối tới `kafka:9092`. Em tắt tính năng tự tạo topic để tránh tạo nhầm khi gõ sai tên. Em cũng giữ lại các sự kiện cũ để nhóm có thể đọc lại từ đầu khi dựng bảng Bronze.

| Topic | Ví dụ về khóa | Bảng nguồn |
|---|---|---|
| `vin.crm.accounts` | `{"id":"C-1001"}` | `crm.accounts` |
| `vin.erp.orders` | `{"id":"O-10001"}` | `erp.orders` |
| `vin.erp.credit_requests` | `{"id":"R-1001"}` | `erp.credit_requests` |

Khóa và giá trị đều dùng JSON, không kèm schema. Mỗi topic có một partition nên nhóm có thể lưu offset cuối đã xử lý cho từng topic. Topic `__debezium-heartbeat.vin` chỉ dùng để theo dõi CDC.

| Sự kiện | Cách đọc |
|---|---|
| `op=r`, `op=c`, `op=u` | Lấy dữ liệu trong `after` khi chụp snapshot, thêm hoặc sửa dòng. |
| `op=d` | `after` là `null`. Lấy mã từ khóa hoặc `before.id`. Các cột khác trong `before` có thể không giữ giá trị cũ. |
| Tombstone | Bản ghi kế tiếp có cùng khóa và giá trị `null`. Bỏ qua phần dữ liệu nhưng vẫn cập nhật offset đã đọc. |

Ở Bronze, nhóm lấy `source_ms` từ `source.ts_ms`. Với thay đổi mới, em tính độ trễ từ lúc Postgres commit đến lúc đọc được sự kiện. Với `op=r`, mốc này là lúc chụp snapshot.

Lưu offset giúp pipeline tránh xử lý lại bản ghi đã đọc. Sau sự cố, Debezium vẫn có thể gửi lại cùng một thay đổi ở offset khác. Khi thử với DAG, nhóm cũng cần tính đến các sự kiện do `make test` và `make test-restart` tạo ra. Dù em đã trả dữ liệu về như cũ, các lần sửa vẫn có thể làm thay đổi phiên bản Gold. Bài thử đọc trực tiếp từng partition nên không tạo consumer group hay thay đổi offset của pipeline.

### Dùng dữ liệu mẫu

- Hưng đặt mốc `AS_OF` trong [bộ sinh dữ liệu](../data/generate.py) là 18 giờ ngày 15/12/2026 theo giờ Việt Nam. Đơn hàng trải trong 365 ngày trước đó. Khi đối chiếu doanh thu hoặc số đơn đã thanh toán trong N ngày trên dữ liệu mẫu, em đề nghị nhóm dùng cùng mốc này để kết quả không phụ thuộc ngày chạy bài.
- Cả 12 khách ở trạng thái `pending` đều chưa có đơn hàng và cũng chưa gửi yêu cầu hạn mức. Nhóm có thể chọn một trong số này để thử xóa. Khóa ngoại sẽ chặn việc xóa khách đã có đơn.
- Bộ sinh giữ hạn mức của từng khách trong trần quy định cho phân khúc của họ. Postgres vẫn cho phép nạp một dòng vượt trần để nhóm thử xem pipeline có phát hiện và cách ly dòng đó ở CP3 hay không.
- `requested_vnd` là tổng hạn mức mới khách đề nghị. Ví dụ, nếu khách muốn tăng từ 170 lên 180 triệu đồng thì giá trị cần ghi là 180 triệu đồng. Ở CP4, khi tạo mã yêu cầu từ `idempotency_key`, nhóm cần tránh dải `R-1001` đến `R-1300` vì các mã này đã có trong dữ liệu mẫu.

Lâm sẽ soạn tài liệu chính sách theo [đặc tả dữ liệu](DATA-SPEC.md) ở CP3. Trong lần kiểm tra này, em chưa thử lại sự cố Kafka hay nâng cấp từ volume CP1 cũ. Nhóm cũng chưa chạy trên máy amd64, chưa thử tải lớn và chưa đo thời gian tải image trên máy trống.
