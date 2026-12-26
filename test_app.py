"""Kiểm tra backend bằng Gemini giả lập. Chạy: python test_app.py"""
import time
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

calls, queue, summary_calls, extract_calls = [], [], [], []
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
    """Dựng trả lời kiểu mới (truyện + khối trạng thái) từ dict trạng thái cũ, để giữ các test cũ."""
    lines = []
    for c in state.get("characters", []):
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"].strip():
            continue
        parts = [c["name"]] + ([f"traits={c['traits']}"] if c.get("traits") else [])
        if isinstance(c.get("stats"), dict):
            parts += [f"{k}={v}" for k, v in c["stats"].items()]
        lines.append("@nv " + " | ".join(parts))
    for e in state.get("events", []):
        if not isinstance(e, dict) or not isinstance(e.get("text"), str):
            continue
        lines.append(f"@sk {e.get('importance', 3)} | {e.get('location', '')} | {', '.join(e.get('characters', []))} | {e['text']}")
    sc = state.get("scene")
    if isinstance(sc, dict):
        lines.append(f"@canh {sc.get('location', '')} | {', '.join(sc.get('present', []))}")
    return gemini_text(narration + "\n===TRANG_THAI===\n" + "\n".join(lines))


embed_calls, embed_on = [], False


def fake_post(url, headers, json, timeout):
    if "batchEmbedContents" in url:
        if not embed_on:
            return Resp(ok=False, status_code=500)
        texts = [r["content"]["parts"][0]["text"] for r in json["requests"]]
        embed_calls.append(texts)
        # "giết" và "thù" cùng nghĩa trong bản giả lập
        vec = lambda t: [1.0, 0.0] if ("giết" in t or "thù" in t) else [0.0, 1.0]
        return Resp(payload={"embeddings": [{"values": vec(t)} for t in texts]})
    calls.append((url, headers, json))
    sys_text = json.get("systemInstruction", {}).get("parts", [{}])[0].get("text", "")
    if sys_text.startswith(A.EXTRACT_PROMPT[:30]):  # lệnh trích trạng thái dự phòng
        extract_calls.append(json)
        return gemini_text("{}")
    if sys_text.startswith(A.SUMMARY_PROMPT[:30]):  # lệnh gọi tóm tắt
        summary_calls.append(json)
        if fail_summary:
            return Resp(ok=False, status_code=429, payload={"error": {"message": "quota"}})
        return gemini_text(f"Tóm tắt giả #{len(summary_calls)}")
    return queue.pop(0)


A.requests.post = fake_post
sleeps = []
A._sleep = sleeps.append  # không chờ thật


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
    skip = (A.EXTRACT_PROMPT[:30], A.SUMMARY_PROMPT[:30])
    return next(c_[2] for c_ in reversed(calls)
                if not c_[2].get("systemInstruction", {}).get("parts", [{}])[0].get("text", "").startswith(skip))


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
assert body["generationConfig"]["maxOutputTokens"] == A.MAX_OUTPUT_TOKENS and "responseMimeType" not in body["generationConfig"]
assert system().index("===TRANG_THAI===") < system().index("[Luật chơi và phong cách của truyện]\nluật")
assert "[Nhân vật liên quan]\n(chưa có)" in block() and block().endswith("[Người chơi]\nxin chào" + A.TURN_REMINDER)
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
queue.append(gemini_text("Không có khối trạng thái."))
ne = len(extract_calls)
assert chat(sid).get_json()["reply"] == "Không có khối trạng thái." and len(extract_calls) == ne + 1  # dự phòng trích trạng thái
queue.append(gemini_json("Có khối."))
assert chat(sid).get_json()["reply"] == "Có khối." and len(extract_calls) == ne + 1  # có khối thì không gọi thêm

# Không có truyện (chỉ có khối trạng thái): thử lại một lần; hai lần thì báo lỗi và không lưu
n = len(messages(sid))
queue[:] = [gemini_text("===TRANG_THAI==="), gemini_json("Thử lại được.")]
assert chat(sid).get_json()["reply"] == "Thử lại được." and not queue
n += 2
assert len(messages(sid)) == n
queue[:] = [gemini_text("===TRANG_THAI===\n@canh a | b"), gemini_text("===TRANG_THAI===")]
assert chat(sid).status_code == 502 and len(messages(sid)) == n
queue.clear()

# Giới hạn lịch sử gửi cho AI
for i in range(8):
    play(sid, f"lượt {i}")
assert len(calls[-1][2]["contents"]) == A.RECENT_TURNS * 2 + 1
assert calls[-1][2]["contents"][0]["role"] == "user"

# Lỗi 429 và bị chặn: báo lỗi, không lưu
n = len(messages(sid))
queue[:] = [Resp(ok=False, status_code=429, payload={"error": {"message": "quota", "details": [{"retryDelay": "120s"}]}})]
assert chat(sid).status_code == 429 and not queue and not sleeps  # chờ quá lâu thì không tự chờ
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
# Sự kiện chỉ vào prompt khi đã ra khỏi cửa sổ gần đây (lượt 1 xuất hiện từ lượt RECENT_TURNS + 2)
first = A.RECENT_TURNS + 2
assert all("[Sự kiện liên quan]" not in seen[t] and "[Sự kiện vừa xảy ra]" in seen[t] for t in range(2, first))
assert "(lượt 1) Bạn gặp Lan ở quán" in seen[first].split("[Sự kiện liên quan]")[1]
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
c1, c2 = A.COMPACT_AT + A.RECENT_TURNS, 2 * A.COMPACT_AT + A.RECENT_TURNS  # lượt nén lần 1 và lần 2
for t in range(1, 41):
    if t == c2:
        fail_summary = True  # lần nén này lỗi: lượt vẫn thành công, bản tóm tắt giữ nguyên
    if t == c2 + 1:
        fail_summary = False
    play(s3, "tiếp tục", characters=[{"name": f"NPC{t}", "stats": {"hp": t}}],
         events=[{"text": f"Sự kiện số {t}", "importance": 5 if t == 5 else 2}])
    sizes[t] = len(json.dumps(last_chat()))
    if t == c1 - 1:
        assert len(summary_calls) == 0 and memory(s3)["summary"] == ""
    if t == c1:  # đủ 12 sự kiện cũ (lượt 1-12) -> nén đúng một lần
        assert len(summary_calls) == 1 and memory(s3)["summary"] == "Tóm tắt giả #1"
        folded = [e["turn"] for e in memory(s3)["events"] if e["summarized"]]
        assert folded == list(range(1, 13))
        assert "Tóm tắt hiện tại:\n(trống)" in summary_calls[0]["contents"][0]["parts"][0]["text"]
        assert "Sự kiện số 1\n" in summary_calls[0]["contents"][0]["parts"][0]["text"]
    if t == c1 + 1:
        assert system().endswith("[Tóm tắt truyện đến nay]\nTóm tắt giả #1")
    if t == 20:
        assert len(summary_calls) == 1
        b = block()
        assert "(lượt 5) Sự kiện số 5" in b          # sự kiện quan trọng vẫn được truy xuất dù đã tóm tắt
        assert "(lượt 1)" not in b and "(lượt 2)" not in b  # sự kiện vụn đã nằm trong tóm tắt
    if t == c2:
        assert memory(s3)["summary"] == "Tóm tắt giả #1"
        assert not any(e["summarized"] for e in memory(s3)["events"] if e["turn"] >= 13)
        assert "Tóm tắt giả #1" in system()
    if t == c2 + 1:  # thử lại thành công ở lượt sau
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

# ===== Giai đoạn 5: thử lại, xoá và tạo lại lượt cuối =====
def err(status, message="x", delay=None):
    e = {"message": message}
    if delay:
        e["details"] = [{"retryDelay": delay}]
    return Resp(ok=False, status_code=status, payload={"error": e})

s5 = new_story()
queue[:] = [err(429, delay="7s"), err(503), gemini_json("sau khi chờ")]
sleeps.clear()
r = chat(s5, "mở đầu")
assert r.status_code == 200 and r.get_json()["reply"] == "sau khi chờ" and not queue
assert sleeps == [8.0, 4], sleeps  # 429 chờ 7s + 1s; 503 ở lần thử thứ hai chờ 4s
queue[:] = [err(429, "quota exceeded PerDay limit")]
assert chat(s5, "x").status_code == 429 and not queue  # hết hạn mức ngày: không chờ vô ích
queue[:] = [err(429, delay="5s")] * (A.RETRY_TIMES + 1)
assert chat(s5, "x").status_code == 429 and not queue  # thử hết số lần thì báo lỗi
assert len(messages(s5)) == 2

# Xoá lượt cuối hoàn tác chính xác: nhân vật, cảnh, sự kiện
play(s5, "lượt 2", narration="b", characters=[{"name": "Lan", "stats": {"hp": 10}}],
     scene={"location": "Chợ", "present": ["Lan"]}, events=[{"text": "Gặp Lan", "importance": 3}])
play(s5, "lượt 3", narration="c", characters=[{"name": "Lan", "stats": {"hp": 4}}, {"name": "Minh"}],
     scene={"location": "Rừng", "present": ["Lan", "Minh"]}, events=[{"text": "Vào rừng", "importance": 3}])
assert characters(s5)["Lan"]["stats"] == {"hp": 4} and "Minh" in characters(s5)
r = c.delete(f"/api/stories/{s5}/last")
assert r.get_json() == {"text": "lượt 3", "exact": True}
assert characters(s5)["Lan"]["stats"] == {"hp": 10} and "Minh" not in characters(s5)
assert memory(s5)["scene"]["location"] == "Chợ"
assert [e["text"] for e in memory(s5)["events"]] == ["Gặp Lan"]
assert len(messages(s5)) == 4

# Tạo lại lượt cuối hiện có ("lượt 2"): cùng lời người chơi, kết quả mới thay thế lượt cũ
queue[:] = [gemini_json("b mới", characters=[{"name": "Lan", "stats": {"hp": 7}}])]
r = c.post(f"/api/stories/{s5}/regenerate")
assert r.status_code == 200 and r.get_json()["reply"] == "b mới"
assert [m["content"] for m in messages(s5)][-2:] == ["lượt 2", "b mới"] and len(messages(s5)) == 4
assert characters(s5)["Lan"]["stats"] == {"hp": 7}
assert [e["text"] for e in memory(s5)["events"]] == []  # sự kiện của lượt cũ đã bị gỡ
# AI lỗi khi tạo lại: lượt cũ đã gỡ, trả lời người chơi về để gửi lại
queue[:] = [err(500), err(500), err(500), err(500)]
r = c.post(f"/api/stories/{s5}/regenerate")
assert r.status_code == 502 and r.get_json()["text"] == "lượt 2" and len(messages(s5)) == 2
assert "Lan" not in characters(s5)
# Chỉ giữ SNAPSHOT_KEEP lượt có thể hoàn tác chính xác
s6 = new_story()
for i in range(A.SNAPSHOT_KEEP + 2):
    play(s6, f"t{i}")
exacts = []
for _ in range(A.SNAPSHOT_KEEP + 2):
    exacts.append(c.delete(f"/api/stories/{s6}/last").get_json()["exact"])
assert exacts == [True] * A.SNAPSHOT_KEEP + [False] * 2 and messages(s6) == []
assert c.delete(f"/api/stories/{s6}/last").status_code == 404
assert c.post(f"/api/stories/{s6}/regenerate").status_code == 404
# Nén rồi hoàn tác lượt kích hoạt nén: bản tóm tắt và cờ summarized trở về như cũ
s7 = new_story()
n_sum = len(summary_calls)
for i in range(A.RECENT_TURNS + A.COMPACT_AT + 1):
    play(s7, f"u{i}", events=[{"text": f"sk {i}", "importance": 2}])
    if len(summary_calls) > n_sum:
        break
assert memory(s7)["summary"].startswith("Tóm tắt giả")
c.delete(f"/api/stories/{s7}/last")
assert memory(s7)["summary"] == "" and not any(e["summarized"] for e in memory(s7)["events"])

# ===== Giai đoạn 7: sửa tay, xuất/nhập =====
s8 = new_story("Truyện xuất")
play(s8, "một", narration="m1", characters=[{"name": "Lan", "traits": "thợ rèn", "stats": {"hp": 9}}],
     scene={"location": "Làng", "present": ["Lan"]}, events=[{"text": "Lan mở lò", "importance": 4, "location": "Làng", "characters": ["Lan"]}])
lan = characters(s8)["Lan"]
assert "id" in lan
r = c.patch(f"/api/stories/{s8}/characters/{lan['id']}", json={"name": "Lan Anh", "stats": {"hp": 12, "mp": 3}})
assert r.status_code == 200 and r.get_json()["stats"] == {"hp": 12, "mp": 3} and r.get_json()["traits"] == "thợ rèn"
assert "Lan" not in characters(s8) and "Lan Anh" in characters(s8)
r = c.post(f"/api/stories/{s8}/characters", json={"name": "Minh", "traits": "lính", "stats": {"hp": None, "vàng": 5}})
assert r.status_code == 201 and r.get_json()["stats"] == {"vàng": 5}
assert c.post(f"/api/stories/{s8}/characters", json={"name": " minh "}).status_code == 409
assert c.patch(f"/api/stories/{s8}/characters/{r.get_json()['id']}", json={"name": "LAN ANH"}).status_code == 409
assert c.post(f"/api/stories/{s8}/characters", json={"name": " "}).status_code == 400
assert c.patch(f"/api/stories/999/characters/{lan['id']}", json={}).status_code == 404  # sai truyện
ev_id = memory(s8)["events"][0]["id"]
r = c.patch(f"/api/stories/{s8}/events/{ev_id}", json={"text": "Lan Anh mở lò rèn", "importance": 9})
assert r.get_json()["text"] == "Lan Anh mở lò rèn" and r.get_json()["importance"] == 3 and r.get_json()["location"] == "Làng"
r = c.post(f"/api/stories/{s8}/events", json={"text": "Lời thề cũ", "importance": 5, "characters": ["Minh"]})
manual = r.get_json()["id"]
assert c.post(f"/api/stories/{s8}/events", json={"text": " "}).status_code == 400
assert any(e["id"] == manual and e["turn"] == 0 for e in memory(s8)["events"])
play(s8, "hai", narration="m2", events=[{"text": "Có chuyện khác"}])
c.delete(f"/api/stories/{s8}/last")  # hoàn tác lượt 2 không xoá sự kiện ghi tay
assert any(e["id"] == manual for e in memory(s8)["events"])

exp = c.get(f"/api/stories/{s8}/export")
assert exp.status_code == 200 and "attachment" in exp.headers["Content-Disposition"]
dump = json.loads(exp.get_data(as_text=True))
assert dump["version"] == 1 and len(dump["messages"]) == 2 and len(dump["characters"]) == 2
imp = c.post("/api/stories/import", json=dump)
assert imp.status_code == 201
s9 = imp.get_json()["id"]
assert s9 != s8 and messages(s9) == messages(s8) and characters(s9).keys() == characters(s8).keys()
assert characters(s9)["Lan Anh"]["stats"] == {"hp": 12, "mp": 3}
m8, m9 = memory(s8), memory(s9)
assert m9["scene"] == m8["scene"] and m9["summary"] == m8["summary"]
assert [(e["turn"], e["text"], e["importance"]) for e in m9["events"]] == [(e["turn"], e["text"], e["importance"]) for e in m8["events"]]
play(s9, "tiếp trên bản nhập")  # chơi tiếp được
assert len(messages(s9)) == 4
for bad in ({}, {"version": 2, "title": "x"}, {"version": 1, "title": " "}):
    assert c.post("/api/stories/import", json=bad).status_code == 400
assert c.post("/api/stories/import", json={"version": 1, "title": "Rác", "messages": [1, {"role": "bot", "content": "x"}],
                                            "characters": ["a", {"name": ""}], "events": [{"text": ""}, 5]}).status_code == 201
assert c.delete(f"/api/stories/{s8}/characters/{lan['id']}").status_code == 204
assert c.delete(f"/api/stories/{s8}/characters/{lan['id']}").status_code == 404
assert c.delete(f"/api/stories/{s8}/events/{manual}").status_code == 204
assert c.delete(f"/api/stories/{s8}/events/{manual}").status_code == 404

# ===== Sửa luật chơi, xoá truyện, quy tắc tên chỉ số =====
s10 = new_story("Cũ", "luật cũ")
play(s10, "a", characters=[{"name": "Lan", "stats": {"hp": 1}}], events=[{"text": "sk"}])
assert "luật cũ" in system() and "dùng lại ĐÚNG tên chỉ số" in system()
r = c.patch(f"/api/stories/{s10}", json={"title": " Mới ", "system_prompt": " luật mới "})
assert r.status_code == 200 and r.get_json()["title"] == "Mới" and r.get_json()["system_prompt"] == "luật mới"
play(s10, "b")
assert "luật mới" in system() and "luật cũ" not in system()
assert next(s for s in c.get("/api/stories").get_json() if s["id"] == s10)["title"] == "Mới"
assert c.patch(f"/api/stories/{s10}", json={"title": " "}).status_code == 400
assert c.patch(f"/api/stories/{s10}", json={"title": "Chỉ đổi tên"}).get_json()["system_prompt"] == "luật mới"
assert c.patch("/api/stories/999", json={"title": "x"}).status_code == 404
assert c.delete(f"/api/stories/{s10}").status_code == 204
assert s10 not in [s["id"] for s in c.get("/api/stories").get_json()]
assert messages(s10) == [] and characters(s10) == {} and c.get(f"/api/stories/{s10}/memory").status_code == 404
assert c.delete(f"/api/stories/{s10}").status_code == 404
assert len(messages(s9)) == 4  # truyện khác không bị ảnh hưởng

# ===== Trang chủ và kiểm tra đầu vào =====
assert c.get("/").status_code == 200
assert c.post("/api/stories", json={"title": " "}).status_code == 400
assert c.post("/api/stories/999/chat", json={"text": "x"}).status_code == 404
assert c.get("/api/stories/999/memory").status_code == 404
# Chuỗi nguyên nhân + embedding
assert A.parse_state("@sk 3 | rừng | A, B | trốn đi | #12")["events"][0] == {
    "text": "trốn đi", "importance": 3, "location": "rừng", "characters": ["A", "B"], "cause": 12}
sid = new_story("nhân quả")
db = sqlite3.connect(A.DB_PATH)
db.row_factory = sqlite3.Row
add = lambda turn, text, imp, cause=None: db.execute(
    "INSERT INTO events (story_id, turn, text, importance, cause_id) VALUES (?, ?, ?, ?, ?)",
    (sid, turn, text, imp, cause)).lastrowid
root = add(1, "giết đệ tử", 1)
hunt = add(2, "bị truy đuổi", 1, root)
hide = add(3, "trốn vào rừng", 4, hunt)
for n in range(10):
    add(4 + n, f"chuyện vặt {n}", 2)
lone = add(1, "giết con sói", 1)
db.commit()
got = [e["id"] for e in A.retrieve_events(db, sid, 50, set(), "", "rời rừng")]
assert {root, hunt, hide} <= set(got) and len(got) <= A.EVENT_LIMIT and got.index(root) < got.index(hide), got
assert lone not in [e["id"] for e in A.retrieve_events(db, sid, 50, set(), "", "thù")]  # embedding đang lỗi
embed_on = True
assert lone in [e["id"] for e in A.retrieve_events(db, sid, 50, set(), "", "thù")]
assert len(embed_calls) == 1 and len(embed_calls[0]) == 15
A.retrieve_events(db, sid, 50, set(), "", "x")
assert len(embed_calls[-1]) == 1  # vector đã lưu, không tính lại
data = c.get(f"/api/stories/{sid}/export").get_json()
copy = c.post("/api/stories/import", json=data).get_json()["id"]
ev = {e["text"]: e for e in memory(copy)["events"]}
assert ev["bị truy đuổi"]["cause_id"] == ev["giết đệ tử"]["id"]
assert c.delete(f"/api/stories/{sid}/events/{root}").status_code == 204
assert {e["id"]: e for e in memory(sid)["events"]}[hunt]["cause_id"] is None
db.close()
embed_on = False

# Bản đồ sự kiện: dây nguyên nhân + giống nghĩa, không gọi API
gsid = new_story()
db = A.sqlite3.connect(A.DB_PATH)
def add(text, vec, cause=None):
    blob = A.array("f", vec).tobytes() if vec else None
    cur = db.execute("INSERT INTO events (story_id, turn, text, importance, location, char_keys, cause_id, embedding) VALUES (?, 1, ?, 3, '', '[]', ?, ?)",
                     (gsid, text, cause, blob))
    return cur.lastrowid
a = add("a", [1, 0]); b = add("b", [1, 0], a); d = add("d", [0, 1]); e = add("e", None, d)
db.commit()
db.close()
before = len(embed_calls)
graph = c.get(f"/api/stories/{gsid}/graph").get_json()
pairs = [(x["type"], frozenset((x["from"], x["to"]))) for x in graph["edges"]]
assert len(graph["nodes"]) == 4 and ("cause", frozenset((a, b))) in pairs and ("cause", frozenset((d, e))) in pairs, graph
assert ("similar", frozenset((a, b))) not in pairs and ("similar", frozenset((a, d))) in pairs, graph
assert len({p for _, p in pairs}) == len(pairs) and len(embed_calls) == before
assert c.get("/api/stories/999999/graph").status_code == 404

print("OK: tất cả kiểm tra đạt")

# Bộ đếm 60 giây: lệnh cũ hơn 60 giây bị bỏ
appmod_usage = __import__("app")
appmod_usage.USAGE[:] = [[time.monotonic() - 61, 5, 1], [time.monotonic(), 7, 2]]
assert [u["tokens_in"] for u in appmod_usage.app.test_client().get("/api/usage").get_json()] == [7]
print("OK: bộ đếm 60 giây")
