# Tình trạng dự án

**Cập nhật:** 2026-12-20
**Giai đoạn hiện tại:** 1-7 đã code xong, chờ bạn chơi thử với API key thật và xem giao diện trên trình duyệt.

## Đổi định dạng trả lời (2026-12-21)
- **Bỏ JSON bao ngoài.** AI viết truyện bằng chữ thường (tối thiểu 500 từ), rồi dòng `===TRANG_THAI===` và các dòng `@nv Tên | traits=.. | chỉ số=giá trị`, `@sk 3 | địa điểm | tên, tên | câu sự kiện`, `@canh địa điểm | tên, tên`. `parse_state` đọc thành dict cùng dạng cũ nên `apply_*`, truy xuất, nén, hoàn tác không đổi.
- **Dự phòng:** thiếu dấu phân cách / khối hỏng thì `extract_state` gọi một lệnh nhỏ (JSON) trích thay đổi từ truyện vừa viết; lỗi thì bỏ qua, truyện vẫn hiện.
- `generationConfig` luôn có `maxOutputTokens` (mặc định 4096, đổi bằng `max_output_tokens` trong config.json); `thinking_level` (ví dụ "minimal") là tuỳ chọn trong config.json, chưa bật mặc định vì chưa thử với model thật.
- `RECENT_TURNS` 3 → 2 để giảm input khi mỗi lượt dài. Lượt nào có nhắc `TURN_REMINDER` ở cuối tin người chơi.
- **Chưa kiểm tra với Gemini thật:** model có tuân thủ ≥500 từ và luôn kèm khối trạng thái không (xem số lần gọi dự phòng khi chơi).

## Giai đoạn 5-7 (mới)
- **429/5xx tự thử lại** (tối đa `RETRY_TIMES`=3): 429 chờ đúng `retryDelay` Gemini báo (≤ `RETRY_WAIT_MAX`=45s); hết hạn mức ngày hoặc phải chờ lâu hơn thì báo lỗi ngay. Lệnh nén không tự thử lại.
- **Hoàn tác lượt cuối**: mỗi lượt lưu snapshot (nhân vật, cảnh, tóm tắt, cờ sự kiện) ở tin AI, giữ `SNAPSHOT_KEEP`=5 lượt gần nhất. `DELETE /api/stories/<id>/last` (xoá, hoặc "Sửa lời bạn" đưa chữ về ô soạn), `POST .../regenerate` (tạo lại). Lượt cũ hơn 5 thì chỉ xoá tin nhắn và sự kiện, giao diện có báo.
- **Giao diện**: panel phải (nhân vật có chỉ số và dấu "có mặt"; dòng thời gian sự kiện kèm tóm tắt), gõ chữ cho câu trả lời mới (bấm vào để hiện hết, tắt khi máy bật giảm chuyển động), nút Tạo lại / Sửa lời bạn / Xoá lượt, "Gửi lại" khi lỗi, panel thành ngăn kéo trên màn hình nhỏ.
- **Sửa tay**: thêm/sửa/xoá nhân vật và sự kiện (`/characters`, `/events`); sự kiện ghi tay có `turn` = 0.
- **Xuất/nhập**: `GET .../export` tải file JSON, `POST /api/stories/import` luôn tạo truyện mới.
- **Sửa luật chơi / xoá truyện**: `PATCH /api/stories/<id>` (tên, luật chơi; áp từ lượt kế tiếp), `DELETE /api/stories/<id>` (xoá cả tin nhắn, nhân vật, sự kiện). Nút ở chân panel phải. `FORMAT_PROMPT` có thêm quy tắc dùng lại đúng tên chỉ số đã có.
- **Chưa kiểm tra**: giao diện trên trình duyệt thật (chỉ kiểm tra cú pháp JS, thẻ HTML cân đối, và backend bằng `python test_app.py`).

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
Chơi thử với API key thật, ghi lại lỗi giao diện hoặc chỗ AI trả JSON lạ rồi sửa. Chưa làm: embedding.

- Đã thêm quy định cấu trúc narration vào `FORMAT_PROMPT` (cảnh, NPC xung quanh, phản ứng thế giới, dừng chờ người chơi). Độ dài và văn phong để prompt của từng truyện quyết định.

## Tách prompt (2026-12-23)
- `FORMAT_PROMPT` chỉ còn mô tả cách web hoạt động; độ dài, văn phong, bố cục, nhân vật do prompt từng truyện quyết định (bỏ yêu cầu 500 từ, cả trong `TURN_REMINDER`).
- System prompt: `FORMAT_PROMPT` → prompt truyện → tóm tắt. Chưa thử với Gemini thật.
- `TURN_REMINDER` cấm lặp lại lời/hành động người chơi.
- Bộ đếm 60 giây (cửa sổ trượt, lưu RAM, `/api/usage`): lượt gọi/15 và token vào/250k, cạnh dòng token của câu trả lời cuối; vàng từ 80%, đỏ khi chạm trần.

## Chuỗi nguyên nhân + embedding (2026-12-24)
- `events` thêm `cause_id`, `embedding` (DB cũ tự nâng cấp). AI ghi `| #số` cuối dòng `@sk`; truy xuất kéo theo tối đa 2 bước nguyên nhân, vẫn trong `EVENT_LIMIT`.
- Embedding `gemini-embedding-2` (768 chiều), 1 lệnh gọi mỗi lượt, tính bù 50 sự kiện cũ/lượt; lỗi thì chấm điểm như cũ. Tắt bằng `"embed_model": ""` trong config.json.
- Thêm khối `[Sự kiện vừa xảy ra]` để AI trỏ nguyên nhân. Sự kiện cũ chưa có liên kết; giao diện chưa hiện liên kết.
- Chưa thử với Gemini thật.

## Bản đồ sự kiện (2026-12-26)
- Tab "Bản đồ": `GET /api/stories/<id>/graph` + vis-network (CDN). Mũi tên = nguyên nhân, nét mờ = 2 sự kiện giống nghĩa nhất (vector đã lưu, không gọi API), màu = địa điểm; tối đa 300 sự kiện mới nhất. Bấm nút để sáng chuỗi nguyên nhân.
