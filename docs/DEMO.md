# Demo và câu hỏi vấn đáp

## Trước khi trình bày

Em chạy `make up` rồi xem `make status`. Hệ cần 22 dịch vụ thường trực hoạt động và 7 tác vụ khởi tạo thoát với mã 0. Em mở sẵn Grafana và Langfuse theo [bảng cổng](../README.md#cổng-và-tài-khoản), đăng nhập trước khi chia sẻ màn hình. Em không mở tệp chứa khóa khi trình bày.

## Một vòng từ CRM đến ERP

Em dùng `make demo` trên dữ liệu lab. Lệnh này gọi mô hình thật và có tính phí. Nếu chỉ muốn tập đoạn CRM đến Gold, em dùng `SKIP_CHAT=1 make demo`. Khi dừng ở Gold, chương trình trả mã 3 và Make báo lỗi vì chưa chạy đủ các bước.

1. Em chỉ ra mã khách, hạn mức và phiên bản Gold ban đầu trên terminal. Lệnh demo tăng hạn mức trong CRM thêm một triệu đồng.
2. Trong lúc chờ DAG, em giải thích cách Debezium đưa thay đổi sang Kafka. Pipeline chỉ công bố Gold sau khi Silver qua contract. Em so hạn mức và phiên bản trước, sau khi công bố.
3. Em đối chiếu câu trả lời của agent với hạn mức mới và phiên bản vừa thấy. Công cụ cần xuất hiện là `query_gold`.
4. Em chỉ ra lúc agent trả `approval_required`. ERP chưa có yêu cầu mới. Kịch bản tự gửi xác nhận bằng tài khoản analyst rồi đối chiếu mã trả về với đúng một dòng trong ERP. Hành động này tạo đề nghị, chưa cấp hạn mức mới cho khách.
5. Em mở hai đường dẫn phiên Langfuse ở cuối lượt, tìm span công cụ đọc và ghi. Trên Grafana, em chọn khoảng thời gian vừa chạy và xem độ trễ, phiên bản Gold cùng số lần gọi mô hình.
6. Em kiểm tra dòng dọn dữ liệu, hạn mức CRM đã trở về giá trị ban đầu và Gold đã công bố lại. Nếu demo bị gián đoạn, em kiểm tra dữ liệu trước khi chạy lại.

Nếu mạng gặp trục trặc, em dùng [nhật ký demo CP7](../evidence/cp7-demo.txt) và [ảnh quan sát](../submission/REPORT.md#7-quan-sát) để trình bày kết quả đã ghi, ghi rõ đây là lượt trước.

## Câu hỏi để nhóm cùng ôn

| Thành viên | Câu hỏi | Nơi kiểm tra |
|---|---|---|
| An | Vì sao có 29 container nhưng chỉ 22 dịch vụ thường trực? Chạy lại hệ có nạp đè dữ liệu không? | [Compose](../compose.yaml), [khởi động](../scripts/up.py) |
| Hưng | Khi một khách vượt trần, Gold đang phục vụ thay đổi thế nào? Phục hồi ra sao? | [CP3](CP3.md), [contract](../contracts/business.yaml) |
| Lâm | Nếu viewer bỏ qua backend thì lớp nào kiểm quyền? Qdrant lọc ở đâu? | [JWT](../libs/day28_common/auth.py), [MCP Knowledge](../services/mcp_knowledge/main.py) |
| Duyệt | Vì sao số tiền trong lý do không được dùng làm hạn mức? Khi từ chối thì ERP thay đổi gì? | [Ý định ghi](../services/agent_api/intent.py), [luồng duyệt](../services/agent_api/graph.py) |
| Hùng | Làm sao phân biệt pipeline đứng với nguồn chưa có thay đổi? Đối chiếu chi phí ở đâu? | [SLO](../config/prometheus/slo.yaml), [CP6](CP6.md) |
