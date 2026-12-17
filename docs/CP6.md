# CP6 – Quan sát hệ thống

Ở CP5, em đã xem được câu trả lời và danh sách công cụ mà agent gọi. Khi một lượt chat mất nhiều thời gian, em vẫn chưa biết người dùng phải chờ ở bước nào. Sang CP6, em dùng Prometheus để thu số liệu, Grafana để xem tình trạng các dịch vụ và Langfuse để xem lại từng bước của một lượt chat.

Em thử dừng pipeline để xem hệ thống mất bao lâu mới phát hiện lỗi và khi nào thì hết cảnh báo. Với phần hội thoại, em dùng mô hình mô phỏng để có thể lặp lại cùng tình huống. Em cũng hỏi mô hình thật một câu để đối chiếu chi phí ở mục 8.

## 1. Cách em chạy bài lab

| Lệnh | Em dùng để làm gì |
|---|---|
| `make up` | Chạy đầy đủ đến CP6, gồm 29 container |
| `make verify-observability` | Kiểm tra cấu hình, dịch vụ và các trường hợp dễ báo sai |
| `make test-slo` | Thử luật SLO bằng promtool với thời gian giả lập, không cần dựng hệ |
| `make test-observability` | Thử API, tạm đổi hạn mức một khách rồi trả lại, kiểm tra trace và các panel. Em dùng project thử riêng |
| `make test-observability-recovery` | Diễn tập dừng pipeline, khoảng 16 phút. Không chạy trên project chính `vin-day28` |
| `SKIP_CHAT=0 make test-observability-live` | Một lượt chat bằng mô hình thật, **có tính phí**. Không đặt `SKIP_CHAT=0` thì lệnh này bỏ qua |

Khi chỉ cần chạy đến CP5, em dùng `make up PROFILES="core data agents"`. Khi đó `agent-api` và LiteLLM tự tắt việc gửi trace.

Sau `make up`, em mở Grafana ở <http://127.0.0.1:28105/d/day28-overview>, Langfuse ở <http://127.0.0.1:28109> và Prometheus ở <http://127.0.0.1:28106>. Mật khẩu nằm ở `GRAFANA_ADMIN_PASSWORD` và `LANGFUSE_ADMIN_PASSWORD` trong `.env`. Nếu `.env` có từ CP5, `make up` chỉ thêm khóa còn thiếu và giữ nguyên khóa cũ.

Để chạy các bài test với mô hình mô phỏng, em dùng một project riêng:

```bash
export COMPOSE_PROJECT_NAME=an-cp6-thu COMPOSE_FILE=compose.yaml:tests/cp6/compose.simulated.yaml SKIP_CHAT=1
```

Sau khi đặt hai biến Compose và `SKIP_CHAT`, em chạy `make up` rồi `make test-observability`. Đổi tên project giúp tách volume nhưng các cổng trên máy vẫn có thể trùng. Em kiểm tra cổng trước khi chạy. Khi thử xong, em bỏ các biến này trong phiên terminal trước khi quay lại hệ chính.

## 2. Cách Prometheus lấy số liệu

[Prometheus](../config/prometheus/prometheus.yml) đọc mười target mỗi 10 giây, đúng danh sách trong [API-SPEC](API-SPEC.md).

- Prometheus chỉ giữ `METRICS_TOKEN`. Token này mở được `/metrics` nhưng không gọi được API nghiệp vụ. Trước đây `/metrics` của pipeline cần `PIPELINE_TOKEN`, là token chạy được cả các bước của DAG, nên em cho pipeline nhận thêm `METRICS_TOKEN` ở riêng đường dẫn này.
- Khóa chỉ đọc của Qdrant đọc được cả tài liệu dành cho admin. Em không đưa khóa đó cho Prometheus mà mở một cổng nội bộ chỉ có `/metrics`. Cổng 6333 vẫn đòi khóa như cũ.
- `sandbox-runner` chỉ có ở `sandbox-net`, nên Prometheus phải nối thêm vào mạng này.

## 3. SLO và cảnh báo

| Tên | Cách tính | Khi nào báo |
|---|---|---|
| `AvailabilityLow` | (`done` + `approval_required`) / tổng số lượt trong 1 giờ | Dưới 99% và có ít nhất 10 lượt |
| `LatencyHigh` | p95 thời gian một lượt chat trong 5 phút | Trên 20 giây và có ít nhất 5 lượt |
| `PipelineStalled` | Số lần bước bronze trả `ok` trong 15 phút | Bằng 0 |
| `PipelineErrors` | Số lần có bước `error` hoặc `failed` trong 10 phút | Lớn hơn 0 |
| `ScrapeDown` | `up == 0` | Kéo dài 1 phút |

Em tính cả `done` và `approval_required` vào số lượt thành công vì dừng lại hỏi người duyệt là đúng quy trình. Em tính `error` và `timeout` là lỗi. Những yêu cầu bị từ chối trước khi xử lý, chẳng hạn hội thoại đang bận, không đi vào mẫu số.

Lúc đầu em định dựa vào thời gian từ lần công bố Gold gần nhất. Nhưng nếu cả đêm không có ai sửa dữ liệu thì Gold vẫn giữ nguyên phiên bản dù pipeline chạy bình thường. Vì vậy em đếm số lần bước bronze trả `ok`. DAG gọi bước này mỗi phút, kể cả khi nguồn không đổi.

Khi pipeline tắt đủ lâu, Prometheus không còn mẫu để tính `increase()`. Em dùng `or vector(0)` để trường hợp đó vẫn được tính là không có lần chạy thành công. Để tránh báo nhầm lúc vừa khởi động, em kiểm tra xem đã có mẫu của Prometheus từ 15 phút trước chưa. Em không đặt thêm thời gian chờ vì cửa sổ tính đã dài 15 phút.

Em thử 21 ca trong [slo_test.yaml](../tests/cp6/slo_test.yaml), gồm dưới ngưỡng, đúng ngưỡng, ít lượt, chưa có lượt nào, bộ đếm về 0, tắt máy qua đêm và pipeline sống nhưng scheduler không gọi. Các ca này dùng thời gian giả lập của promtool.

## 4. Dashboard Grafana

Em lưu cấu hình kết nối Prometheus và [dashboard](../config/grafana/dashboards/day28-overview.json) trong repo. Khi mở Grafana sau `make up`, em có thể xem ngay 18 panel. Em chạy lại từng truy vấn qua Grafana để kiểm tra số liệu trong ảnh.

![Dashboard Grafana sau khi chạy bài test](../submission/cp6-grafana-dashboard.png)

Em thường xem hàng trên cùng trước để biết dịch vụ nào mất kết nối, có cảnh báo gì và Gold đang ở phiên bản nào. Nếu chat chậm, em so p95 của agent với p95 của LiteLLM rồi mở trace của lượt đó. Hai hàng cuối cho biết công cụ nào được gọi, vai trò nào bị từ chối, kết quả chạy Python và các bước của pipeline.

Sau lần nạp dữ liệu đầu tiên, ô CDC delay còn trống vì Gold được tạo từ snapshot. Khi em thay đổi hạn mức ở CRM và pipeline công bố bản mới, ô này mới có số liệu. Vì vậy em giữ thông báo “Chưa có dữ liệu” để phân biệt với độ trễ bằng 0.

## 5. Trace trên Langfuse

Mỗi lượt chat có một trace `agent-chat`. Bên trong có `CHAT` cho từng lần gọi mô hình và `TOOL <tên>` cho từng công cụ đã chạy. `sessionId` có dạng `<sub>:<thread_id>`, nên mở phần Sessions là thấy cả hội thoại.

![Trace agent-chat có ba span công cụ](../submission/cp6-langfuse-agent-chat.png)

LiteLLM gửi trace `litellm-acompletion` riêng cho mỗi lần gọi mô hình, cùng `sessionId`, có số token. Span `CHAT` và trace này giữ mã của nhau để em tra qua lại. Chi phí chỉ nằm ở trace của LiteLLM, nhờ vậy không bị cộng hai lần.

![Trace của LiteLLM, nội dung đã được che](../submission/cp6-langfuse-litellm.png)

Để kiểm tra một lượt, em mở Tracing, lọc theo tên `agent-chat` rồi chọn lượt theo thời gian và session. Công cụ bị từ chối vì quyền không có span `TOOL`, vì nó chưa chạy. Tên của nó nằm ở `denied_tools`. Khi một yêu cầu phải chờ duyệt, lượt hỏi và lượt duyệt là hai trace trong cùng session.

**Cách em kiểm tra dữ liệu trong trace.** [tracing.py](../services/agent_api/tracing.py) chỉ gửi tên công cụ, tên tham số, thời gian, trạng thái, độ dài câu trả lời và vài giá trị không định danh như phiên bản Gold. Câu hỏi, câu trả lời, mã khách, JWT và lời nhắc hệ thống không được gửi. Bài test quét toàn bộ dữ liệu mà Langfuse lưu trong ClickHouse và MinIO ở lượt đó để kiểm tra lại. LiteLLM vẫn gửi phần khai báo công cụ, gồm tên và mô tả tham số.

Em thử dừng Langfuse rồi gửi ba câu hỏi. Cả ba lượt đều trả HTTP 200 vì agent gửi trace ở luồng nền. Khi mở lại Langfuse, em chỉ tìm thấy một trong ba trace. Lượt đầu tiên sau khi bật lại có trace ngay, không phải khởi động lại `agent-api`.

## 6. Diễn tập dừng pipeline

Em dừng riêng container `pipeline` trên project test, đọc trạng thái cảnh báo từ API của Prometheus mỗi 5 giây rồi bật lại.

| Giờ | Diễn biến |
|---|---|
| 08:07:02 | Lần bronze `ok` cuối mà Prometheus đọc được |
| 08:07:21 | Dừng pipeline |
| 08:07:31 | `ScrapeDown` chuyển sang pending |
| 08:08:31 | `ScrapeDown` firing |
| 08:22:00 | `PipelineStalled` firing, 14,97 phút sau lần `ok` cuối |
| 08:22:01 | Bật lại pipeline |
| 08:22:13 | `ScrapeDown` hết |
| 08:22:23 | `PipelineStalled` hết, 10/10 target up |

Từ lúc Prometheus thấy lần `ok` cuối đến lúc em thấy cảnh báo là 14 phút 58 giây. Em lấy mẫu mỗi 10 giây và kiểm tra cảnh báo mỗi 5 giây nên hai mốc này có thể lệch vài giây so với lúc sự kiện xảy ra.

Trong lúc pipeline tắt, chín target còn lại vẫn up và không có cảnh báo nào khác. Sau khi bật lại, DAG tự chạy theo lịch, em không phải chạy tay bước nào. Ảnh dưới chụp lại mốc 08:22:00. Các panel về Gold hiện “Chưa có dữ liệu” vì pipeline không còn trả số đo.

![Hai cảnh báo bật khi pipeline tắt](../submission/cp6-grafana-canh-bao.png)

## 7. Những lỗi em gặp và cách sửa

**Trace của LiteLLM chứa mã khách.** Em đã bật `turn_off_message_logging` nhưng tùy chọn này chỉ che câu hỏi và câu trả lời. Trace `litellm-call_mcp_tool` vẫn có đủ tham số, gồm mã khách, số tiền và lý do. Em viết [redact.py](../config/litellm/redact.py) để bỏ phần này trước khi gửi. Lần đầu em chỉ chặn được lời gọi thành công, vì LiteLLM dùng đường khác khi lời gọi lỗi. Em thêm một hàm nữa cho trường hợp lỗi.

**Trace của research agent lẫn vào trace chat.** Khi agent nhờ `research-agent`, một `litellm-acompletion` nằm chen trong `agent-chat`. LiteLLM lấy mã trace từ header `traceparent` khi không được đặt mã riêng. Em cho `research-agent` tạo mã riêng và chỉ ghi lại mã của lượt chat để tra ngược.

**Tham số trùng tên.** Công cụ `describe_dataset` có tham số `name`, trùng với tham số của hàm tạo span, nên lời gọi bị lỗi. Em gom tham số của công cụ vào một dict và thêm unit test.

**Một kiểm tra báo nhầm.** Bài test báo ClickHouse cho vào không cần mật khẩu. Thật ra `clickhouse-client` chạy trong chính container đó tự đọc mật khẩu từ biến môi trường. Em đổi sang gọi HTTP từ container khác, ClickHouse trả 401 và 403.

**LiteLLM cũ không khởi động lại được.** Container LiteLLM tạo từ chặng trước đọc thẳng `config.yaml` trong repo. Sau khi em thêm `redact.py`, container đó báo thiếu tệp khi khởi động lại. Vì vậy máy đang chạy bản cũ phải chạy `make up` để tạo lại LiteLLM, không chỉ `docker restart`.

**Đọc trace quá sớm.** Ở lượt dùng mô hình thật, bài test báo chi phí trên Langfuse thấp hơn Prometheus. Langfuse ghi dần từng span, và em đọc khi mới có một trong hai lời gọi mô hình. Em sửa để chờ đến khi span gốc đã đóng và bước cuối là câu trả lời. Đọc lại đúng phiên đó thì hai bên khớp.

**Thiếu chi phí mà bài kiểm tra vẫn đạt.** Em thử bỏ số đo ở cả hai nguồn. Bài kiểm tra cũ thay hai giá trị thiếu bằng 0 rồi kết luận chúng bằng nhau. Em sửa [paid.py](../tests/cp6/paid.py) để lấy riêng số tiền của key `agent-api` trước và sau lượt hỏi. Nếu chưa có mẫu ban đầu, em gọi `read_crm` qua MCP để tạo mẫu mà không phải gửi câu hỏi cho mô hình. Sau khi có câu trả lời, em chờ mẫu mới của Prometheus và chi phí từng trace LiteLLM trong cùng phiên. Nếu hết thời gian chờ mà thiếu số liệu hoặc hai bên vẫn lệch quá mức cho phép thì bài kiểm tra rớt.

**Không đọc được ngân sách.** Trước khi gọi mô hình thật, em kiểm tra số dư của key trên Prometheus. Nếu chưa có mẫu, em tra lại trong PostgreSQL của LiteLLM theo mã băm của key. Nếu không xác minh được hoặc còn dưới 0,02 USD, bài kiểm tra dừng trước khi chat. Mốc 0,02 USD là ngưỡng em dùng để kiểm tra trước và sau lượt gọi. Nhà cung cấp vẫn có thể tính phí cao hơn. Em chạy riêng lượt này để các yêu cầu khác dùng chung key không làm lệch số đo.

**Grafana trả lỗi nhưng bài kiểm tra lại bỏ qua.** Em thử cho truy vấn CDC delay trả HTTP 500. Bài kiểm tra cũ báo chưa có lượt chat dù CDC không phụ thuộc vào chat. Em sửa để lỗi HTTP, lỗi truy vấn và số liệu không hợp lệ đều làm bài kiểm tra rớt. Chỉ khi hệ dùng mô hình thật và không có lượt chat trong 30 phút thì một số ô liên quan đến hội thoại mới được phép để trống. Em vẫn yêu cầu ít nhất 12 panel khác nhau có dữ liệu hợp lệ.

**Số token luôn bằng 0.** Mô hình mô phỏng của CP5 trả số token là 0 nên panel token không có gì để xem. Giờ nó trả số từ của nội dung. Đây không phải cách mô hình thật đếm token.

## 8. Kết quả chạy thử

Em chạy trên project `an-cp6-2d7a` với volume mới, seed 28, ngày 17/12.

| Lệnh | Kết quả | Thời gian |
|---|---|---:|
| `make up` | 29 container của hệ và một mô hình mô phỏng, 10/10 target | 65 giây |
| `make verify` | 447 đạt, không có lỗi | 2 phút 12 giây |
| `make test-slo` | 8 luật, 21 ca giả lập đạt | 2 giây |
| `make test-observability` | 87 kiểm tra nhanh và 92 kiểm tra tích hợp đạt | 3 phút 11 giây |
| `make test-observability-recovery` | 18 đạt | 15 phút 51 giây |
| `make test-agent` | 33 và 85 đạt | 2 phút 4 giây |
| `make test-gateway` | 127 và 38 đạt | 1 phút 39 giây |
| `make up PROFILES="core data agents"` | 23 container của hệ và mô hình mô phỏng, không gửi trace, `make verify-agent` đạt 33 | 34 giây |

Em chạy `make verify` trước khi đặt lại tên dịch vụ trong trace. Các bài của CP4, CP5 và CP6 ở bảng trên chạy sau thay đổi đó.

### Một lượt với mô hình thật

Em dựng thêm project `an-cp6-live-7c1` với volume mới và hỏi hạn mức của một khách bằng tài khoản viewer. LiteLLM ghi tên mô hình là `gpt-6-luna`.

| Số đo | Kết quả |
|---|---|
| Trả lời | Gọi `read_crm`, đúng hạn mức trong PostgreSQL, 7,4 giây |
| Trace | Một `agent-chat` gồm CHAT, TOOL `read_crm`, CHAT và hai `litellm-acompletion` |
| Token | 5.351 vào, trong đó 2.601 lấy từ cache, và 72 ra |
| Chi phí trên Prometheus | 0,00040561 USD |
| Chi phí trên Langfuse | 0,000338925 + 0,000066685 = 0,00040561 USD |

Lúc chạy, bài test đạt 6 mục và rớt mục so chi phí, do đọc trace quá sớm như ở mục 7. Em sửa bài test rồi đọc lại phiên cũ, không gọi lại mô hình.

![Panel chi phí sau một lượt với mô hình thật](../submission/cp6-grafana-chi-phi-that.png)

![Trace LiteLLM có token và chi phí thật](../submission/cp6-langfuse-chi-phi-that.png)

Em lưu các lệnh và kết quả trong [nhật ký CP6](../evidence/cp6-observability.txt).

### Lần kiểm tra sau khi sửa

Em dùng project riêng `cp6check-7f404q` và chuyển bốn cổng đang bận sang cổng khác trong bản thử. Em giữ nguyên hệ thống đang chạy trên máy. Lần này em chỉ mô phỏng nhà cung cấp mô hình khi chạy tích hợp. Prometheus, Grafana, Langfuse và các dịch vụ trong bài đều chạy thật.

- Với `SKIP_CHAT=1 make test-observability`, em kiểm tra được 87 mục ở phần đầu và 93 mục ở phần tích hợp. Tất cả đều đạt. Grafana có số liệu ở cả 18 panel. Sau khi em trả hạn mức của khách về giá trị ban đầu, Gold đã công bố lại ở phiên bản 2.
- Em thêm [10 bài kiểm tra](../tests/cp6/test_checks.py) vào cùng một nhóm trong `make verify-observability`. Khi chạy lại riêng phần này, em có 88 mục đạt. Có thể chạy riêng 10 bài bằng `.venv/bin/python -B tests/cp6/test_checks.py -v`.
- Em thử bỏ mẫu ngân sách để kiểm tra cách đọc dự phòng từ PostgreSQL. Sau đó em gửi một câu hỏi tra hạn mức. Prometheus và Langfuse cùng ghi nhận 0 USD vì mô hình mô phỏng không tính phí. Em còn thử bỏ hẳn số đo chi phí bằng unit test để chắc rằng chương trình không coi dữ liệu thiếu là 0 USD.

Em ghi kết quả ở mục 15 trong nhật ký. Lần này em không dừng pipeline để diễn tập lại vì các thay đổi chỉ nằm ở phần kiểm thử.

## 9. Phần còn lại

- Em mới gọi mô hình thật một lượt và chưa chạy lại bài test có phí sau khi sửa điều kiện chờ. Một lượt chưa đủ để nói về p95 của mô hình thật.
- p95 và số token ở ảnh dashboard mục 4 là của mô hình mô phỏng.
- Cảnh báo hiện trên Prometheus và Grafana. Em chưa nối Alertmanager nên chưa gửi được tin nhắn cho ai.
- `AvailabilityLow`, `LatencyHigh` và `PipelineErrors` mới được thử bằng promtool. Em chỉ làm hỏng hệ thật cho `ScrapeDown` và `PipelineStalled`.
- Em chưa thử nâng cấp từ volume của CP5, chưa thử trên Linux và chưa chạy lại các bài ghi dữ liệu của CP1 đến CP3.
- Ở CP7, em cần chạy ba lượt `make test` bằng mô hình thật, dựng lại từ bản clone mới và kiểm tra trace của các ca chấp nhận.
