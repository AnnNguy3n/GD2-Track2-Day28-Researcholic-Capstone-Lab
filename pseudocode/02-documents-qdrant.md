# Pseudo code · tài liệu -> Qdrant

```
docs_bronze: đọc file tài liệu (JSON) ; nếu revision (hash nội dung) chưa có trong bronze -> nối vào bronze/documents, changed=true
docs_silver: bản mới nhất theo doc_id
docs_contract: mỗi tài liệu có id đúng dạng, title/content không rỗng, min_role ∈ {viewer,analyst,admin}, category hợp lệ
docs_embed:
    đảm bảo collection `docs` tồn tại: vector 384 chiều, cosine; payload index: doc_id, category, min_role
    với mỗi tài liệu: vec = embed(title + content)   # mô hình đa ngôn ngữ chạy cục bộ (ONNX), KHÔNG gọi API tính phí
    upsert point(id = số xác định từ doc_id, vector, payload = toàn bộ trường)
    xóa point của tài liệu không còn trong silver
```
Truy vấn: `embed(query)` -> search với `filter.must = [min_role ∈ vai_trò_được_phép(role), category?]`.
