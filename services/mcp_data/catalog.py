"""Mô tả các bộ dữ liệu cho describe_dataset. Chỉ là siêu dữ liệu, không có giá trị nào của khách hàng."""

CATALOG = {
    "crm.accounts": {
        "description": "Khách hàng: tên, vùng, phân khúc, trạng thái và hạn mức tín dụng hiện tại.",
        "tool": "read_crm",
        "columns": {
            "id": "mã khách, dạng C-<số>", "display_name": "tên công ty", "region": "vùng", "segment": "sme, mid hoặc enterprise",
            "status": "active, paused hoặc pending", "credit_vnd": "hạn mức tín dụng hiện tại, VND", "updated_at": "lần sửa gần nhất",
        },
    },
    "erp.orders": {
        "description": "Đơn hàng. confirmed là đã xác nhận nhưng chưa trả tiền, paid là đã thanh toán. Hai trạng thái không gộp vào nhau.",
        "tool": "read_erp, kind=orders",
        "columns": {
            "id": "mã đơn, dạng O-<số>", "account_id": "mã khách", "amount_vnd": "giá trị đơn, VND",
            "status": "draft, confirmed hoặc paid", "updated_at": "lần sửa gần nhất",
        },
    },
    "erp.credit_requests": {
        "description": "Yêu cầu nâng hạn mức. requested_vnd là tổng hạn mức mới, không phải phần tăng thêm.",
        "tool": "read_erp, kind=credit_requests",
        "columns": {
            "id": "mã yêu cầu, dạng R-<số>", "account_id": "mã khách", "requested_vnd": "tổng hạn mức mới đề nghị, VND",
            "reason": "lý do", "status": "submitted, approved hoặc rejected", "updated_at": "lần sửa gần nhất",
        },
    },
    "gold.account_facts": {
        "description": "Số liệu đã công bố của từng khách, tính từ Silver. Luôn kèm gold_version.",
        "tool": "query_gold, view=account_facts",
        "columns": {
            "account_id": "mã khách", "display_name": "tên công ty", "region": "vùng", "segment": "phân khúc", "status": "trạng thái khách",
            "credit_vnd": "hạn mức tại phiên bản này, VND", "confirmed_orders": "số đơn có trạng thái confirmed",
            "confirmed_total_vnd": "doanh thu xác nhận: tổng giá trị các đơn confirmed, không gồm đơn paid",
            "open_credit_requests": "số yêu cầu nâng hạn mức đang ở trạng thái submitted",
        },
    },
    "gold.region_summary": {
        "description": "Số liệu đã công bố, cộng theo vùng. Luôn kèm gold_version.",
        "tool": "query_gold, view=region_summary",
        "columns": {
            "region": "vùng", "accounts": "số khách", "credit_vnd": "tổng hạn mức, VND", "confirmed_orders": "số đơn confirmed",
            "confirmed_total_vnd": "tổng doanh thu xác nhận, VND", "open_credit_requests": "số yêu cầu đang ở trạng thái submitted",
        },
    },
    "documents": {
        "description": "Tài liệu chính sách nội bộ bằng tiếng Việt. Mỗi vai trò chỉ thấy tài liệu được phép.",
        "tool": "search_documents, get_document",
        "columns": {
            "doc_id": "mã tài liệu, dạng DOC-<nhóm>-<số>", "title": "tiêu đề", "category": "credit, order, data, ops, privacy, agent hoặc vendor",
            "min_role": "vai trò thấp nhất được đọc", "content": "nội dung",
        },
    },
}
