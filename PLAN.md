# Kế hoạch: web nhập vai với Gemini

## Mục tiêu
Chơi nhập vai dài hơi với AI mà không bị quên sự kiện, không bị "ngáo", và tốn ít token nhất có thể.
Ý chính: lưu mọi thứ trong database, mỗi lượt chỉ gửi cho AI phần liên quan, không gửi lại toàn bộ lịch sử.

## Công nghệ
| Phần | Lựa chọn |
|---|---|
| Backend | Python Flask |
| Dữ liệu | SQLite (một file, không cần bật server), thêm FTS5 khi cần tìm kiếm |
| Giao diện | HTML + Tailwind CSS + Alpine.js (không cần build/Node) |
| AI | Gemini API, model `gemini-3.5-flash-lite`, output JSON có cấu trúc từ Giai đoạn 2 |

## Kiến trúc bộ nhớ (đích đến của Giai đoạn 2-4)
1. **System prompt cố định**: luật chơi, văn phong, bối cảnh.
2. **Trạng thái hiện tại (JSON gọn)**: cảnh, địa điểm, nhiệm vụ, nhân vật đang có mặt kèm chỉ số.
3. **Nhật ký sự kiện**: mỗi sự kiện 1-2 câu, gắn thẻ nhân vật/địa điểm/độ quan trọng; mỗi lượt chỉ lấy 3-8 dòng liên quan.
4. **Tóm tắt phân cấp**: sự kiện cũ gộp thành tóm tắt chương, rồi arc.
Cộng thêm 2-4 lượt chat gần nhất nguyên văn.

AI chỉ trả về **phần thay đổi (delta)** của trạng thái, không bao giờ viết lại toàn bộ.

## Các giai đoạn
- [x] **1. Nền móng và chat cơ bản**: Flask, SQLite, nhiều truyện, giao diện chat, lưu lịch sử. Kiểm tra: chat được, tắt bật lại vẫn còn lịch sử.
- [x] **2. Trạng thái có cấu trúc**: Gemini trả JSON `narration` + `state_changes`; bảng `characters`; bộ áp thay đổi, xử lý JSON lỗi. Kiểm tra: AI tạo nhân vật mới thì có trong DB, chỉ số đổi đúng.
- [x] **3. Dựng prompt thông minh**: bảng `events`, truy xuất theo nhân vật/địa điểm/độ quan trọng/từ khoá (chưa dùng FTS5, xem STATUS), hiển thị token mỗi lượt. Kiểm tra: chơi 100+ lượt mà token input gần như phẳng.
- [x] **4. Nén ký ức**: đủ 12 sự kiện cũ thì gộp thành một bản tóm tắt chạy (rolling), giữ sự kiện quan trọng. Kiểm tra: sau nén AI vẫn nhớ các mốc quan trọng.
- [x] **5. Lỗi và giới hạn**: bắt 429/hết quota, tự chờ thử lại, nút gửi lại, xoá/sửa lượt gần nhất.
- [x] **6. Giao diện đẹp**: panel nhân vật và chỉ số, dòng thời gian sự kiện, hiệu ứng chữ, dùng tốt trên điện thoại.
- [x] **7. Tùy chọn**: xuất/nhập truyện, sửa tay nhân vật và sự kiện (embedding bỏ qua: chấm điểm bằng Python vẫn đủ, xem STATUS).

Thứ tự: 1 → 2 → 3 là lõi giải quyết vấn đề; các giai đoạn sau làm dần.

## Nguyên tắc làm việc
- Làm từng giai đoạn, chỉ code khi được yêu cầu.
- Mỗi giai đoạn có tiêu chí kiểm tra rõ ràng trước khi chuyển tiếp.
- Không thêm tính năng ngoài giai đoạn đang làm.
