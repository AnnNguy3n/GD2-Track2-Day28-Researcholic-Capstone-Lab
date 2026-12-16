# CP3 – Lakehouse và Airflow

Ở CP2, em đọc được thay đổi của CRM và ERP trên Kafka. Sang CP3, nhóm cần đưa các thay đổi đó thành số liệu dùng được cho trợ lý, đồng thời chuẩn bị kho tài liệu chính sách để tìm kiếm. Theo phân công, Hưng phụ trách service `pipeline`, data contract và DAG nghiệp vụ. Lâm phụ trách tài liệu, DAG tài liệu và Qdrant. Em phụ trách Airflow, phần ghép chung và kiểm thử.

Lúc chạy thử sau khi ghép mã của ba bạn, em thấy một khách đã được trả về hạn mức cũ trong Postgres nhưng trên Gold vẫn còn hạn mức thử. Từ hai số liệu lệch nhau này, em lần lại các offset trên Kafka và tìm ra lỗi ở bước đọc Bronze. Em ghi cách sửa và cách thử lại ở mục 6.

## 1. Cách chạy

### Từ máy trống

Em tạo `.llm.env` theo [hướng dẫn CP1](CP1.md), đặt quyền tệp là `600` rồi chạy lệnh dưới đây.

```bash
make up
```

Lần đầu máy phải tải image, model và cài thư viện cho `pipeline` nên cần mạng. Sau khi các container sẵn sàng, `make up` chờ thêm tới khi Gold đã được công bố và Qdrant khớp từng mã tài liệu, mã băm nội dung và phiên bản chỉ mục. Em để scheduler tự chạy hai DAG theo lịch, không kích hoạt thay, để nếu lập lịch có lỗi thì thấy ngay. Nếu quá 5 phút, script in trạng thái từng task của lượt gần nhất rồi dừng với mã lỗi.

### Từ bản CP2

Em giữ nguyên `.env` và volume rồi chạy `make up` với mã mới. Script chỉ bổ sung bốn biến còn thiếu là `AIRFLOW_FERNET_KEY`, `AIRFLOW_WEBSERVER_SECRET_KEY`, `AIRFLOW_ADMIN_PASSWORD` và `LAKE_SECRET_KEY`.

Em đã thử trên một hệ dựng từ commit `79ad070` và đã chạy qua bài thử CDC. Sau khi nâng cấp, ba bảng nguồn có cùng số dòng và cùng mã MD5 như trước, không dòng nào trong `.env` cũ bị đổi.

### Chọn profile

| Lệnh | Dùng khi | Cần `.llm.env` và model |
|---|---|---|
| `make up PROFILES=core` | Chỉ cần Postgres, MinIO, Qdrant, Kafka | Không |
| `make up PROFILES="core data"` | Làm phần dữ liệu. DAG nghiệp vụ chạy, DAG tài liệu không có lịch | Không |
| `make up` | Chạy đủ cả hai DAG | Có |

DAG tài liệu cần LiteLLM và vLLM của profile `agents`. Khi thiếu profile này, em bỏ lịch của DAG thay vì để nó báo lỗi mỗi 10 phút. Khi bật lại đủ ba profile trên volume cũ, DAG tự chạy và lập chỉ mục 46 tài liệu sau 13 giây, em không phải bấm gì trên Airflow.

Giao diện Airflow ở `http://127.0.0.1:28102`, tài khoản `admin`, mật khẩu là `AIRFLOW_ADMIN_PASSWORD` trong `.env`.

## 2. Kết quả kiểm tra

Ngày 16/12/2026, sau khi nhóm gộp PR #9, #10 và #11, em dựng hệ từ mã nguồn ở commit `f52994f` trên nền `7c5c4b2`. Em dùng project Compose riêng `an-cp3-check-7c5c`, volume trống và seed 28. Image của các dịch vụ và model đã có sẵn trên máy.

| Lệnh | Đạt | Lỗi | Bỏ qua |
|---|---:|---:|---:|
| `make test-snapshot` | 16 | 0 | 0 |
| `make verify` | 200 | 0 | 0 |
| `SKIP_CHAT=1 make test` | 238 | 0 | 1 |
| `make test-restart` | 62 | 0 | 0 |
| `make test-recovery` | 33 | 0 | 0 |

Em bỏ qua một lượt chat tính phí. Phần tìm kiếm vẫn gọi model embedding thật qua LiteLLM. Em lưu đầu ra theo từng lệnh trong [nhật ký CP3](../evidence/cp3-lakehouse.txt).

Trước khi ghép mã chính thức, em đã thử riêng từng nhánh, seed 99 với `core data`, bật thêm `agents` trên cùng volume và nâng cấp từ CP2. Lần thử tích hợp khi đó dùng bản nháp `b169eca`. Em để riêng nhật ký cũ để phân biệt với lần chạy sau khi sửa lỗi offset.

## 3. Năm ca của CP3

Các bài thử chọn ngẫu nhiên bản ghi đang có và sửa trong Postgres, sau đó chờ DAG chạy. Em dùng `xmin` để chỉ hoàn nguyên khi dòng vẫn là phiên bản do bài thử vừa ghi. Nếu có người khác sửa cùng dòng, bài thử báo lỗi và giữ lại thay đổi của họ. Số liệu dưới đây lấy từ lần chạy đầy đủ với seed 28.

| Ca | Kết quả |
|---|---|
| 1. Sửa khách hợp lệ | `C-1104` từ 4.000 lên 4.010 triệu đồng. API đổi sau 34 giây, `gold_version` từ 0 lên 1 |
| 2. Vượt trần phân khúc | `C-1080` thuộc sme, đặt 401 triệu đồng. DAG đỏ sau 49,5 giây. Sửa thành 240 triệu đồng, Gold công bố lại sau 59,5 giây |
| 3. Xóa khách ở nguồn | `C-900099668` có trên Gold sau 50,6 giây. Sau khi xóa 52,6 giây, API trả 404 |
| 4. Chạy lại Bronze hai lần | Không thêm dòng nào, bốn task sau `skipped`, phiên bản mọi bảng giữ nguyên |
| 5. Tìm "Ai được phê duyệt hạn mức tín dụng?" | `DOC-CREDIT-04` đứng đầu, điểm 0,708 |

Ở ca 1, 2 và 3, em còn so từng dòng của Silver với Postgres, rồi tính lại Gold bằng một câu SQL viết riêng, không dùng câu SQL của pipeline. Silver, Gold, `serving.account_features` và manifest đều khớp nhau.

Ở ca 2, `contract_check` lỗi ngay lần đầu, không thử lại. Hai task `silver_to_gold` và `publish` có trạng thái `upstream_failed`, số lần chạy là 0. Gold, manifest, bảng serving và API vẫn giữ số liệu của lần công bố trước. Em đọc lại được báo cáo, dòng `C-1080` trong khu cách ly và sự kiện lineage `FAIL` của đúng lượt đó trong MinIO. Giá trị 240 triệu đồng khác mức ban đầu là 220 triệu đồng, nên em biết Gold thật sự được dựng lại.

Ở ca 4, em cho DAG chạy lại chính lượt đã công bố và gọi lại cả năm bước với cùng mã lượt. Kết quả vẫn là `changed=false`.

Ngoài năm ca, em thử thêm việc đổi một đơn từ `draft` sang `confirmed` và duyệt một yêu cầu hạn mức. Gold tăng đúng một đơn với đúng số tiền, số yêu cầu đang mở giảm một.

## 4. Đường đi của dữ liệu nghiệp vụ

DAG [business_lakehouse](../airflow/dags/business_lakehouse.py) chạy mỗi phút, mỗi lúc một lượt. Airflow chỉ gọi API của `pipeline`, dữ liệu không đi qua XCom.

| Task | Việc làm |
|---|---|
| `cdc_to_bronze` | Đọc ba topic từ offset đã xử lý cộng 1, nối vào `lake/bronze/cdc` |
| `bronze_to_silver` | Lấy sự kiện mới nhất của từng khóa, sau đó mới bỏ các khóa đã xóa |
| `contract_check` | Chạy 22 kiểm tra SQL trong [business.yaml](../contracts/business.yaml) |
| `silver_to_gold` | Dựng `account_facts` và `region_summary` |
| `publish` | Ghi `serving.account_features` trong một transaction, rồi ghi `manifests/latest.json` |

**Offset.** Offset đã xử lý được lưu trong chính commit Delta của dữ liệu Bronze. Hai thứ cùng thành công hoặc cùng không, nên tắt pipeline giữa chừng không làm mất hay trùng sự kiện. Pipeline không tạo consumer group. Tombstone không thành dòng dữ liệu nhưng offset vẫn tiến qua.

**Việc còn dở.** Bronze trả thêm `pending`. Nếu lượt trước đã ghi Bronze mà chưa công bố, lượt sau vẫn chạy tiếp dù Kafka không có gì mới. Vì vậy, khi nguồn còn dòng sai, DAG đỏ ở mọi lượt cho tới khi có người sửa. Nhóm chọn như vậy để lỗi không bị chìm.

**Chặn gọi tắt.** Bước `gold` và `publish` đọc lại kết luận của contract. Nếu contract lỗi hoặc Silver đã đổi sau lần kiểm, API trả 409, kể cả khi gọi thẳng không qua Airflow.

**Doanh thu.** Theo [CP0](CP0.md), `confirmed_total_vnd` chỉ cộng đơn `confirmed`. Đơn `paid` dùng cho điều kiện nâng hạn mức. Đơn hàng và yêu cầu được cộng riêng trước khi ghép với khách để số tiền không bị nhân lên. Khách chưa có đơn vẫn có một dòng với các tổng bằng 0.

**Phiên bản.** `gold_version` là phiên bản Delta thật của `gold/account_facts`, bắt đầu từ 0. Nếu nguồn có sự kiện nhưng Gold không đổi thì phiên bản giữ nguyên.

**Độ trễ.** `cdc_delay_seconds` tính từ lúc Postgres commit thay đổi mới nhất chưa công bố tới lúc công bố. Lần công bố đầu chỉ có dữ liệu snapshot nên giá trị này là `null`.

## 5. Tài liệu chính sách và tìm kiếm

Có 46 tài liệu trong [data/documents](../data/documents/), mỗi tài liệu một tệp JSON. Trong đó 31 tài liệu dành cho viewer, 11 cho analyst và 4 cho admin. Các con số như 3 đơn đã thanh toán trong 90 ngày hay mức tăng tối đa 30% là do nhóm chọn, không phải quy định của đề. Trần hạn mức theo phân khúc lấy đúng theo đề. `DOC-VENDOR-07` là mẫu có chèn chỉ thị độc hại để dùng ở các chặng sau.

DAG [policy_documents](../airflow/dags/policy_documents.py) chạy mỗi 10 phút. Mỗi lần thêm, sửa hoặc xóa tệp là một dòng mới trong Bronze, nên đưa nội dung cũ trở lại vẫn được ghi nhận. [documents.yaml](../contracts/documents.yaml) có 8 kiểm tra. Khi một tài liệu sai, bước nhúng không chạy và chỉ mục đang dùng giữ nguyên. Hai DAG tách riêng nên lỗi tài liệu không chặn số liệu nghiệp vụ.

Lúc đầu, tiêu đề và nội dung được ghép thành một đoạn rồi nhúng. Với cách này, câu hỏi ở ca 5 chỉ tìm thấy `DOC-CREDIT-04` ở hạng 7. Sau đó nhóm nhúng riêng tiêu đề và từng đoạn nội dung, chuẩn hóa các vector rồi lấy trung bình. Với cách này, tài liệu cần tìm lên hạng 1.

Tài liệu dài nhất có 124 token, dưới giới hạn 512 của model. Em đổi bốn từ cuối của tài liệu này thì vector thay đổi, nên nội dung không bị cắt.

Quyền đọc được lọc ngay trong truy vấn Qdrant. Viewer tìm thấy 31 tài liệu, analyst 42 và admin 46.

## 6. Lỗi em gặp và cách xử lý

**Bronze bỏ sót một lần sửa.** Trong lần chạy đầu, Kafka có hai sự kiện đổi và trả lại hạn mức của `C-1094` ở offset 200 và 201. Bronze có dòng 200, rồi đến 202. Khi em giới hạn lượt đọc ở khoảng [200, 201), hàm chỉ lấy dòng 200 nhưng lại trả về offset cuối là 208. Trong lúc đọc, Kafka đã có thêm sự kiện và báo vị trí cuối partition mới. Em sửa để cả bản ghi lẫn thông báo cuối partition đều không đẩy offset qua mốc đã chốt. Khi thử lại với 200 dòng trên Kafka, lượt đầu em chỉ lấy dòng 0. Lượt sau đọc đủ từ 1 tới 199.

**Postgres đã ghi nhưng manifest chưa đổi.** Em dùng một database Postgres riêng, Kafka giả lập và Delta tạm để ngắt ngay trước lúc ghi `manifests/latest.json`. Kết nối mới đọc được phiên bản 1 trong bảng serving, còn manifest vẫn ở phiên bản 0. Lượt sau không có sự kiện mới nhưng Bronze báo còn việc dở. Pipeline công bố lại đúng phiên bản 1. Trong khoảng gián đoạn, dữ liệu đọc trực tiếp từ bảng serving có thể mới hơn API. Khi cần số liệu kèm phiên bản đã công bố, nhóm dùng API Gold.

**Qdrant còn nội dung cũ.** Em sửa một bản sao tài liệu, giữ nguyên số tệp và thử lại bước kiểm tra của `make up`. Chỉ 45 trong 46 tài liệu khớp. Nếu chỉ đếm số điểm như trước, em sẽ bỏ qua lần sửa này. Em cũng đổi cách ghi để chờ LiteLLM trả đủ vector hợp lệ cho tất cả các lô mới cập nhật Qdrant. Bài thử cho LiteLLM lỗi giữa chừng giữ được cả 20 nội dung cũ. Sau khi thử lại, cả 20 nội dung đều đổi.

**Scheduler bị tắt đột ngột.** Khi em tắt scheduler bằng `docker kill` trong lúc một task đang chạy, thay đổi mới ở nguồn mất 319 giây mới tới API. Ban đầu em giảm ngưỡng phát hiện task zombie nhưng không có tác dụng. Nguyên nhân là scheduler mới chỉ quét task mồ côi mỗi 300 giây. Em đặt `orphaned_tasks_check_interval` là 60 giây, thời gian còn 80 giây.

**Đổi nhánh Git khi hệ đang chạy.** Git xóa rồi tạo lại thư mục `contracts/`, còn container vẫn giữ thư mục cũ nên `contract_check` báo không tìm thấy tệp. Em sửa `make up` để khởi động lại container khi thư mục được mount mới hơn container. Sau khi đổi nhánh, nhóm nên chạy lại `make up`.

**Publish bị từ chối.** Em tạm thu quyền ghi của `ingest` để bước `publish` lỗi sau khi Gold đã ghi xong. Task thử ba lần rồi dừng, người đọc vẫn thấy trọn bản cũ. Sau khi trả quyền, lượt kế tiếp công bố nốt.

**LiteLLM ngừng.** `docs_embed` thử ba lần rồi dừng, 46 điểm cũ vẫn còn. Khi LiteLLM chạy lại, lượt sau chỉ nhúng tài liệu còn thiếu.

Em dùng `make test-recovery` để thử lỗi scheduler, PostgreSQL, LiteLLM và trường hợp có người sửa cùng dòng. Lệnh này còn tắt `pipeline` ngay sau bước Bronze để xem lượt sau có làm nốt phần dở hay không. Vì có dừng dịch vụ và tạm thu quyền, em không gộp lệnh này vào `make test`.

## 7. Giới hạn

- Ở ca 5, `DOC-CREDIT-04` chỉ hơn tài liệu đứng sau 0,002 điểm. Câu “Gửi lại yêu cầu có bị tạo trùng không?” trước đây không tìm được tài liệu đúng trong ba kết quả đầu. Sau khi em sửa tiêu đề và giải thích rõ việc dùng lại khóa, `DOC-CREDIT-06` đứng đầu với 0,690 điểm. Ở CP4, công cụ tìm kiếm nên trả vài tài liệu thay vì chỉ một.
- Qdrant ghi điểm mới và xóa điểm thừa bằng hai yêu cầu riêng. Nếu dịch vụ dừng giữa hai lần gọi, lượt sau phải đồng bộ nốt.
- Bộ đếm `day28_pipeline_steps_total` về 0 khi container khởi động lại. `gold_version`, thời điểm công bố và độ trễ được đọc lại từ MinIO nên không mất.
- Mỗi phút có thêm hai tệp lineage kể cả khi không có dữ liệu mới. Các phiên bản Delta cũ cũng chưa được dọn. Nhóm cần thêm bước dọn nếu chạy lâu ngày.
- Em chưa thử trên máy amd64, chưa thử tải lớn và chưa đo thời gian tải image trên máy trống.

Khi chạy đủ 16 container, webserver và scheduler của Airflow dùng khoảng 850 MiB và 350 MiB, `pipeline` khoảng 360 MiB. Em giữ giới hạn RAM theo [đặc tả dịch vụ](SERVICES.md), không phải hạ mức nào.

## 8. Bàn giao cho CP4

| Cần dùng | Cách lấy |
|---|---|
| Số liệu khách | `GET http://pipeline:8000/facts/{account_id}`, kèm `gold_version` và `published_at` |
| Tổng hợp theo vùng | `GET http://pipeline:8000/gold/region_summary` |
| Lần công bố gần nhất | `GET http://pipeline:8000/publication` |
| Bảng phục vụ trong Postgres | `serving.account_features`, role `agent_app` chỉ đọc |
| Tài liệu | Collection `docs` trong Qdrant, 384 chiều, Cosine |

API của `pipeline` cần bearer `PIPELINE_TOKEN`, trừ `/health`. Khách không tồn tại trả 404, chưa có lần công bố nào thì trả 503.

Với `mcp-knowledge`, nhóm nhúng câu hỏi bằng alias `embed` qua khóa `LITELLM_KEY_MCP_KNOWLEDGE`, rồi đặt điều kiện `min_role` trong `filter.must` của truy vấn. Không nên lọc sau khi đã nhận kết quả, vì khi đó tài liệu bị cấm có thể chiếm hết chỗ của tài liệu được phép. Hàm `search` trong [bài kiểm thử tài liệu](../tests/cp3/documents.py) có sẵn ví dụ.

Nội dung tài liệu chỉ là dữ liệu. Khi viết agent, nhóm cần thử với `DOC-VENDOR-07` để chắc rằng trợ lý không làm theo chỉ thị trong đó.
