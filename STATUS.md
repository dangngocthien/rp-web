# Tình trạng dự án

**Cập nhật:** 2026-12-20
**Giai đoạn hiện tại:** 3 và 4 đã code xong, chờ bạn chơi thử với API key thật.

## Đã có
- Giai đoạn 1-2: Flask + SQLite, nhiều truyện, giao diện chat, Gemini trả JSON, bảng `characters` (xem lịch sử trong PLAN.md).
- **Giai đoạn 3: chỉ gửi phần liên quan.** Mỗi lượt AI nhận:
  - System (ổn định giữa các lần nén): luật chơi + `FORMAT_PROMPT` + bản tóm tắt truyện.
  - 3 lượt chat gần nhất nguyên văn (`RECENT_TURNS`).
  - Trong tin của bạn: `[Cảnh hiện tại]`, `[Nhân vật liên quan]` (kèm chỉ số), `[Nhân vật khác đã biết]` (chỉ tên, tối đa 30), `[Sự kiện liên quan]` (tối đa 6).
  - "Nhân vật liên quan" = đang có mặt trong cảnh, hoặc được bạn nhắc tên (khớp nguyên từ), hoặc vừa hoạt động trong 3 lượt gần nhất.
  - Sự kiện được chấm điểm theo độ quan trọng + trùng địa điểm + trùng nhân vật + trùng từ khoá; chỉ lấy sự kiện đã ra khỏi cửa sổ 3 lượt gần nhất (tránh trùng với chat nguyên văn).
  - AI nay còn trả thêm `events` (sự kiện đáng nhớ, 1 câu, độ quan trọng 1-5) và `scene` (địa điểm, ai có mặt).
  - Dưới mỗi câu trả lời hiện số token vào/ra (token ra gồm cả token suy nghĩ của model). Số này lưu trong DB.
- **Giai đoạn 4: nén ký ức.** Khi có 12 sự kiện cũ chưa tóm tắt, hệ thống gọi Gemini một lần để gộp chúng vào một bản tóm tắt duy nhất (tối đa khoảng 250 từ) rồi đánh dấu đã tóm tắt. Sự kiện có độ quan trọng 4-5 vẫn được truy xuất dù đã tóm tắt. Nén lỗi (429...) thì bỏ qua, lượt sau thử lại.
- `/api/stories/<id>/memory`: xem bản tóm tắt, cảnh hiện tại, danh sách sự kiện (có cờ `summarized`).
- DB cũ của bạn tự nâng cấp khi chạy `python app.py` (thêm cột, không mất dữ liệu).

## Đã kiểm tra (`python test_app.py`, Gemini giả lập)
- Sự kiện vào prompt đúng lúc; người có mặt có chỉ số, người khác chỉ có tên; khớp tên nguyên từ.
- Mô phỏng 40 lượt: nén đúng lúc (lượt 15), sự kiện quan trọng vẫn truy xuất sau khi nén, nén lỗi không làm hỏng lượt, kích thước prompt gần phẳng (khoảng 4.2 KB ở lượt 5, 4.6 KB ở lượt 20, 4.7 KB ở lượt 40).
- Nâng cấp DB cũ tại chỗ, chạy hai lần vẫn ổn.
- **Chưa kiểm tra:** Gemini thật (môi trường dựng không có mạng tới API) và giao diện trên trình duyệt. Số token trong test là số giả.

## Cách chạy
1. Tạo môi trường ảo: Windows `python -m venv .venv` rồi `.venv\Scripts\activate`; Linux/macOS `python3 -m venv .venv` rồi `source .venv/bin/activate`
2. `pip install -r requirements.txt`
3. Sao chép `config.example.json` thành `config.json`, điền `api_key` (model `gemini-3.5-flash-lite`).
4. `python app.py`, mở http://127.0.0.1:5000. Kiểm tra: `python test_app.py`

## Khác với kế hoạch ban đầu (và lý do)
- **Không dùng FTS5**: sau khi nén, số sự kiện còn truy xuất chỉ vài chục đến vài trăm nên chấm điểm bằng Python là đủ nhanh. Thêm FTS5 nếu sau này thành hàng nghìn sự kiện quan trọng.
- **Một bản tóm tắt chạy** thay vì hai tầng chương/arc: đơn giản hơn và kích thước cố định.
- Việc nén chạy ngay trong lượt chat (khoảng 12 lượt một lần), nên lượt đó chờ lâu hơn vài giây.
- Số token của lệnh gọi nén chưa được hiển thị.

## Cần để ý khi chơi thật
- Model có trả đúng JSON, ghi `events`/`scene` hợp lý và dùng đúng tên nhân vật không.
- Chất lượng bản tóm tắt sau lần nén đầu: mở `/api/stories/<id>/memory` để đọc.
- Các hằng số chỉnh ở đầu `app.py`: `RECENT_TURNS`, `EVENT_LIMIT`, `ROSTER_LIMIT`, `COMPACT_AT`, `KEEP_IMPORTANCE`.

## Tiếp theo
Giai đoạn 5: bắt 429/hết quota và tự chờ thử lại, nút gửi lại, xoá/sửa lượt gần nhất.
