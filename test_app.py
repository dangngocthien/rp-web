"""Kiểm tra backend bằng Gemini giả lập. Chạy: python test_app.py"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import app as A

tmp = Path(tempfile.mkdtemp())
A.DB_PATH = tmp / "test.db"
A.BASE = tmp  # config.json lấy từ thư mục tạm
A.init_db()
c = A.app.test_client()

calls, queue, summary_calls = [], [], []
fail_summary = False


class Resp:
    def __init__(self, ok=True, status_code=200, payload=None):
        self.ok, self.status_code, self.text = ok, status_code, ""
        self._payload = payload

    def json(self):
        return self._payload


def gemini_text(text, usage=(100, 130)):
    return Resp(payload={
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": usage[0], "totalTokenCount": usage[1]},
    })


def gemini_json(narration, **state):
    return gemini_text(json.dumps({"narration": narration, "state_changes": state}))


def fake_post(url, headers, json, timeout):
    calls.append((url, headers, json))
    if "generationConfig" not in json:  # lệnh gọi tóm tắt (không ép JSON)
        summary_calls.append(json)
        if fail_summary:
            return Resp(ok=False, status_code=429, payload={"error": {"message": "quota"}})
        return gemini_text(f"Tóm tắt giả #{len(summary_calls)}")
    return queue.pop(0)


A.requests.post = fake_post


def messages(sid):
    return c.get(f"/api/stories/{sid}/messages").get_json()


def characters(sid):
    return {ch["name"]: ch for ch in c.get(f"/api/stories/{sid}/characters").get_json()}


def memory(sid):
    return c.get(f"/api/stories/{sid}/memory").get_json()


def chat(sid, text="x"):
    return c.post(f"/api/stories/{sid}/chat", json={"text": text})


def play(sid, text="x", narration="ok", **state):
    queue.append(gemini_json(narration, **state))
    r = chat(sid, text)
    assert r.status_code == 200, r.get_json()
    return r


def last_chat():  # lệnh gọi chat gần nhất (bỏ qua lệnh gọi tóm tắt)
    return next(c_[2] for c_ in reversed(calls) if "generationConfig" in c_[2])


def block():  # tin cuối gửi cho AI: các khối ngữ cảnh + lời người chơi
    return last_chat()["contents"][-1]["parts"][0]["text"]


def system():
    return last_chat()["systemInstruction"]["parts"][0]["text"]


def new_story(title="Thử", prompt="luật"):
    return c.post("/api/stories", json={"title": title, "system_prompt": prompt}).get_json()["id"]


# ===== Giai đoạn 1-2 =====
sid = new_story()

# Chưa có config: báo rõ, không lưu gì
r = chat(sid, "xin chào")
assert r.status_code == 500 and "config.json" in r.get_json()["error"]
assert messages(sid) == []
(tmp / "config.json").write_text(json.dumps({"api_key": "k", "model": "gemini-3.5-flash-lite"}))

# Nhân vật mới được lưu, request đúng định dạng
r = play(sid, "xin chào", "Bạn bước vào quán.", characters=[
    {"name": "Lan", "traits": "chủ quán", "stats": {"hp": 10, "mood": "vui"}},
    {"name": "Bạn", "stats": {"hp": 20}},
])
assert r.get_json() == {"reply": "Bạn bước vào quán.", "tokens_in": 100, "tokens_out": 30}
url, headers, body = calls[-1]
assert url.endswith("gemini-3.5-flash-lite:generateContent") and headers["x-goog-api-key"] == "k"
assert body["generationConfig"]["responseMimeType"] == "application/json"
assert system().startswith("luật") and "narration" in system()
assert "[Nhân vật liên quan]\n(chưa có)" in block() and block().endswith("[Người chơi]\nxin chào")
chars = characters(sid)
assert set(chars) == {"Lan", "Bạn"}
assert chars["Lan"]["stats"] == {"hp": 10, "mood": "vui"} and chars["Lan"]["traits"] == "chủ quán"
msgs = messages(sid)
assert [m["role"] for m in msgs] == ["user", "model"] and msgs[0]["content"] == "xin chào"  # lịch sử lưu lời gốc
assert (msgs[1]["tokens_in"], msgs[1]["tokens_out"]) == (100, 30)

# Cập nhật gộp chỉ số; khớp tên không phân biệt hoa thường và dấu dựng sẵn/tổ hợp
play(sid, characters=[{"name": "lan", "stats": {"hp": 7}}])
assert "- Lan | chủ quán | " in block()
chars = characters(sid)
assert len(chars) == 2 and chars["Lan"]["stats"] == {"hp": 7, "mood": "vui"} and chars["Lan"]["traits"] == "chủ quán"
play(sid, characters=[{"name": "Ân", "stats": {"hp": 5}}])
play(sid, characters=[{"name": "A\u0302n".lower(), "stats": {"hp": 4}}])  # "ân" dạng tổ hợp
chars = characters(sid)
assert len(chars) == 3 and chars["Ân"]["stats"] == {"hp": 4}

# Mục nhân vật sai định dạng bị bỏ qua, truyện vẫn lưu
play(sid, characters=["x", {"name": " "}, {"stats": {}}, {"name": "Tuấn", "stats": "hỏng"}])
chars = characters(sid)
assert len(chars) == 4 and chars["Tuấn"]["stats"] == {}
queue.append(gemini_text(json.dumps({"narration": "Không có state.", "state_changes": "linh tinh"})))
assert chat(sid).get_json()["reply"] == "Không có state."

# JSON hỏng: thử lại một lần; hỏng hai lần thì báo lỗi và không lưu
n = len(messages(sid))
queue[:] = [gemini_text("không phải json"), gemini_json("Thử lại được.")]
assert chat(sid).get_json()["reply"] == "Thử lại được." and not queue
n += 2
assert len(messages(sid)) == n
queue[:] = [gemini_text("{hỏng"), gemini_text(json.dumps({"state_changes": {}}))]
assert chat(sid).status_code == 502 and len(messages(sid)) == n
queue.clear()

# Giới hạn lịch sử gửi cho AI
for i in range(8):
    play(sid, f"lượt {i}")
assert len(calls[-1][2]["contents"]) == A.RECENT_TURNS * 2 + 1
assert calls[-1][2]["contents"][0]["role"] == "user"

# Lỗi 429 và bị chặn: báo lỗi, không lưu
n = len(messages(sid))
queue[:] = [Resp(ok=False, status_code=429, payload={"error": {"message": "quota"}})]
assert chat(sid).status_code == 429 and not queue
queue[:] = [Resp(payload={"promptFeedback": {"blockReason": "SAFETY"}})]
assert chat(sid).status_code == 502
assert len(messages(sid)) == n
queue.clear()

# Sự kiện: kiểm tra đầu vào (tối đa 3 mỗi lượt, độ quan trọng sai thì về 3)
sid_ev = new_story()
play(sid_ev, events=["x", {"text": " "}])
assert memory(sid_ev)["events"] == []
play(sid_ev, events=[
    {"text": "a", "importance": True}, {"text": "b", "importance": 9},
    {"text": "c", "importance": 5, "location": "Hầm", "characters": ["Lan", " "]}, {"text": "d"},
])
ev = memory(sid_ev)["events"]
assert [(e["text"], e["importance"]) for e in ev] == [("a", 3), ("b", 3), ("c", 5)] and ev[2]["location"] == "Hầm"
assert {e["turn"] for e in ev} == {2}

# ===== Giai đoạn 3: chỉ gửi phần liên quan =====
s2 = new_story()
play(s2, "bắt đầu", characters=[
    {"name": "Bạn", "stats": {"hp": 20}}, {"name": "Lan", "traits": "chủ quán", "stats": {"hp": 10}},
    {"name": "Xa", "traits": "thương nhân", "stats": {"hp": 5}}, {"name": "Tu", "traits": "lính gác"},
], scene={"location": "Quán", "present": ["Bạn", "Lan"]},
    events=[{"text": "Bạn gặp Lan ở quán", "importance": 3, "location": "Quán", "characters": ["Bạn", "Lan"]}])
seen = {}
for t in range(2, 8):
    text = "Tôi hỏi thăm Xa" if t == 7 else "đi dạo"
    play(s2, text)
    seen[t] = block()
# Sự kiện chỉ vào prompt khi đã ra khỏi cửa sổ gần đây (lượt 1 xuất hiện từ lượt 5)
assert "(lượt 1)" not in seen[3] and "(lượt 1)" not in seen[4]
assert "(lượt 1) Bạn gặp Lan ở quán" in seen[5]
# Người có mặt thì kèm chỉ số; người khác chỉ có tên trong danh sách nhắc
assert "- Lan | chủ quán |" in seen[6] and "- Bạn |" in seen[6]
assert "- Xa |" not in seen[6] and "[Nhân vật khác đã biết] " in seen[6] and "Xa" in seen[6].split("[Nhân vật khác đã biết]")[1].split("\n")[0]
# Được nhắc tên trong lời người chơi thì vào danh sách liên quan; khớp theo từ nguyên, không khớp "Tu" trong "tuyệt"
assert "- Xa | thương nhân |" in seen[7]
play(s2, "thật tuyệt vời")
assert "- Tu |" not in block() and "Tu" in block().split("[Nhân vật khác đã biết]")[1].split("\n")[0]
# Scene cập nhật từng phần: đổi người có mặt, giữ địa điểm
play(s2, scene={"present": ["Bạn"]})
assert memory(s2)["scene"] == {"location": "Quán", "present": ["Bạn"]}
play(s2, scene="hỏng")
assert memory(s2)["scene"] == {"location": "Quán", "present": ["Bạn"]}
# Số token mỗi lượt được lưu
assert all(m["tokens_in"] == 100 for m in messages(s2) if m["role"] == "model")

# ===== Giai đoạn 4: nén ký ức, và prompt không phình =====
s3 = new_story()
sizes = {}
for t in range(1, 41):
    if t == 27:
        fail_summary = True  # lần nén này lỗi: lượt vẫn thành công, bản tóm tắt giữ nguyên
    if t == 28:
        fail_summary = False
    play(s3, "tiếp tục", characters=[{"name": f"NPC{t}", "stats": {"hp": t}}],
         events=[{"text": f"Sự kiện số {t}", "importance": 5 if t == 5 else 2}])
    sizes[t] = len(json.dumps(last_chat()))
    if t == 14:
        assert len(summary_calls) == 0 and memory(s3)["summary"] == ""
    if t == 15:  # đủ 12 sự kiện cũ (lượt 1-12) -> nén đúng một lần
        assert len(summary_calls) == 1 and memory(s3)["summary"] == "Tóm tắt giả #1"
        folded = [e["turn"] for e in memory(s3)["events"] if e["summarized"]]
        assert folded == list(range(1, 13))
        assert "Tóm tắt hiện tại:\n(trống)" in summary_calls[0]["contents"][0]["parts"][0]["text"]
        assert "Sự kiện số 1\n" in summary_calls[0]["contents"][0]["parts"][0]["text"]
    if t == 16:
        assert system().endswith("[Tóm tắt truyện đến nay]\nTóm tắt giả #1")
    if t == 20:
        assert len(summary_calls) == 1
        b = block()
        assert "(lượt 5) Sự kiện số 5" in b          # sự kiện quan trọng vẫn được truy xuất dù đã tóm tắt
        assert "(lượt 1)" not in b and "(lượt 2)" not in b  # sự kiện vụn đã nằm trong tóm tắt
    if t == 27:
        assert memory(s3)["summary"] == "Tóm tắt giả #1"
        assert not any(e["summarized"] for e in memory(s3)["events"] if e["turn"] >= 13)
        assert "Tóm tắt giả #1" in system()
    if t == 28:  # thử lại thành công ở lượt sau
        assert memory(s3)["summary"] == f"Tóm tắt giả #{len(summary_calls)}" and len(summary_calls) > 1
final = block()
assert final.count("\n- (lượt ") <= A.EVENT_LIMIT
focus_part = final.split("[Nhân vật liên quan]\n")[1].split("[Nhân vật khác đã biết]")[0]
assert len([l for l in focus_part.splitlines() if l.startswith("- NPC")]) <= A.RECENT_TURNS + 1
roster = final.split("[Nhân vật khác đã biết] ")[1].split("\n")[0].split(", ")
assert len(roster) == A.ROSTER_LIMIT
assert sizes[40] < sizes[20] * 1.3, (sizes[20], sizes[40])  # chơi thêm 20 lượt, prompt gần như phẳng
assert len(characters(s3)) == 40

# ===== Nâng cấp DB cũ (Giai đoạn 2) tại chỗ =====
old = tmp / "old.db"
con = sqlite3.connect(old)
con.executescript("""
    CREATE TABLE stories (id INTEGER PRIMARY KEY, title TEXT NOT NULL, system_prompt TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE messages (id INTEGER PRIMARY KEY, story_id INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE characters (id INTEGER PRIMARY KEY, story_id INTEGER NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL, traits TEXT NOT NULL DEFAULT '', stats_json TEXT NOT NULL DEFAULT '{}', UNIQUE (story_id, name_key));
    INSERT INTO stories (title) VALUES ('cũ');
    INSERT INTO messages (story_id, role, content) VALUES (1, 'user', 'a'), (1, 'model', 'b');
    INSERT INTO characters (story_id, name, name_key) VALUES (1, 'Lan', 'lan');
""")
con.commit(); con.close()
main_db, A.DB_PATH = A.DB_PATH, old
A.init_db(); A.init_db()  # chạy hai lần vẫn ổn
con = sqlite3.connect(old)
cols = lambda t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
assert {"summary", "scene_json"} <= set(cols("stories")) and "last_turn" in cols("characters")
assert {"tokens_in", "tokens_out"} <= set(cols("messages"))
assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
con.close()
play(1, "tiếp nữa")  # chơi tiếp trên DB cũ
assert len(messages(1)) == 4
A.DB_PATH = main_db

# ===== Trang chủ và kiểm tra đầu vào =====
assert c.get("/").status_code == 200
assert c.post("/api/stories", json={"title": " "}).status_code == 400
assert c.post("/api/stories/999/chat", json={"text": "x"}).status_code == 404
assert c.get("/api/stories/999/memory").status_code == 404
print("OK: tất cả kiểm tra đạt")
