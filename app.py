import json
import re
import sqlite3
import unicodedata
from pathlib import Path

import requests
from flask import Flask, g, jsonify, request, send_from_directory

BASE = Path(__file__).parent
DB_PATH = BASE / "roleplay.db"

RECENT_TURNS = 3      # số lượt gần nhất gửi nguyên văn cho AI
EVENT_LIMIT = 6       # số sự kiện cũ liên quan nhất gửi kèm mỗi lượt
ROSTER_LIMIT = 30     # số tên nhân vật "khác" gửi kèm (chỉ tên, không chỉ số)
COMPACT_AT = 12       # đủ bấy nhiêu sự kiện cũ chưa tóm tắt thì nén vào bản tóm tắt
KEEP_IMPORTANCE = 4   # sự kiện từ mức này trở lên vẫn được truy xuất dù đã tóm tắt
MAX_EVENTS_PER_TURN = 3

# Nối sau luật chơi của từng truyện (không lưu trong DB, nên sửa ở đây là áp dụng cho mọi truyện).
FORMAT_PROMPT = """

CÁCH LÀM VIỆC: mỗi lượt bạn nhận (1) bản tóm tắt truyện đến nay (nếu có, ở cuối hướng dẫn này), (vài lượt gần nhất là các tin trước đó), và trong tin của người chơi: [Cảnh hiện tại], [Nhân vật liên quan], [Nhân vật khác đã biết], [Sự kiện liên quan]. Đó là toàn bộ trí nhớ của bạn: dùng để giữ nhất quán, đừng nhắc lại nguyên văn các khối đó.

ĐỊNH DẠNG TRẢ LỜI: chỉ trả về một đối tượng JSON, đúng cấu trúc sau:
{"narration": "phần truyện kể tiếp", "state_changes": {"characters": [{"name": "tên nhân vật", "traits": "một dòng về tính cách/vai trò", "stats": {"tên chỉ số": giá trị}}], "events": [{"text": "một câu ngắn", "importance": 3, "location": "địa điểm", "characters": ["tên", "tên"]}], "scene": {"location": "địa điểm", "present": ["tên", "tên"]}}}

Quy tắc:
- narration là toàn bộ phần truyện hiển thị cho người chơi.
- characters chỉ liệt kê nhân vật MỚI xuất hiện (có tên) hoặc nhân vật có chỉ số/đặc điểm THAY ĐỔI trong lượt này. Nhân vật của người chơi cũng tính nếu chưa có. Với nhân vật đã có, chỉ ghi các chỉ số thay đổi, và ghi GIÁ TRỊ MỚI (không ghi lượng tăng/giảm). traits chỉ ghi khi cần đổi.
- events: ghi 0-2 sự kiện THỰC SỰ đáng nhớ vừa xảy ra (quyết định, phát hiện, đổi quan hệ, chiến đấu, lời hứa, vật phẩm quan trọng). Mỗi sự kiện một câu ngắn, đủ rõ để hiểu khi đọc lại sau này mà không cần truyện. importance: 1 vụn vặt, 3 bình thường, 5 bước ngoặt của cả truyện. Không có gì đáng nhớ thì để mảng rỗng.
- scene: chỉ ghi khi địa điểm hoặc những người có mặt thay đổi, và ở lượt đầu tiên. present luôn gồm cả nhân vật của người chơi.
- Dùng đúng tên trong danh sách nhân vật đã cho. Không có gì thay đổi thì dùng mảng rỗng hoặc bỏ qua khoá đó."""

SUMMARY_PROMPT = """Bạn là người ghi biên niên sử cho một truyện nhập vai. Hãy hợp nhất bản tóm tắt hiện tại với các sự kiện mới thành MỘT bản tóm tắt mới.
- Giữ mọi mốc quan trọng: quyết định lớn, quan hệ giữa các nhân vật, lời hứa, bí mật, vật phẩm quan trọng, mục tiêu đang theo đuổi.
- Bỏ chi tiết vụn vặt; nội dung cũ chỉ rút gọn khi cần để nhường chỗ.
- Văn xuôi tiếng Việt, theo thứ tự thời gian, không quá 250 từ.
- Chỉ trả về bản tóm tắt, không thêm lời dẫn."""

app = Flask(__name__, static_folder="static")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db:
        db.close()


# Cột thêm sau Giai đoạn 1-2, để DB cũ của bạn được nâng cấp tại chỗ.
NEW_COLUMNS = [
    ("stories", "summary", "TEXT NOT NULL DEFAULT ''"),
    ("stories", "scene_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("characters", "last_turn", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "tokens_in", "INTEGER"),
    ("messages", "tokens_out", "INTEGER"),
]


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS stories (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            system_prompt TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY,
            story_id INTEGER NOT NULL REFERENCES stories(id),
            role TEXT NOT NULL CHECK (role IN ('user', 'model')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS characters (
            id INTEGER PRIMARY KEY,
            story_id INTEGER NOT NULL REFERENCES stories(id),
            name TEXT NOT NULL,
            name_key TEXT NOT NULL,
            traits TEXT NOT NULL DEFAULT '',
            stats_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE (story_id, name_key)
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            story_id INTEGER NOT NULL REFERENCES stories(id),
            turn INTEGER NOT NULL,
            text TEXT NOT NULL,
            importance INTEGER NOT NULL DEFAULT 3,
            location TEXT NOT NULL DEFAULT '',
            char_keys TEXT NOT NULL DEFAULT '[]',
            summarized INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    for table, column, ddl in NEW_COLUMNS:
        if column not in [r[1] for r in db.execute(f"PRAGMA table_info({table})")]:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    db.commit()
    db.close()


class GeminiError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def load_config():
    path = BASE / "config.json"
    if not path.exists():
        raise GeminiError("Chưa có config.json. Sao chép config.example.json thành config.json và điền API key.", 500)
    return json.loads(path.read_text(encoding="utf-8"))


def call_gemini(system_prompt, history, json_mode=True):
    """Trả về (text, (token_vào, token_ra)); token là None nếu Gemini không báo."""
    cfg = load_config()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent"
    body = {"contents": [{"role": role, "parts": [{"text": text}]} for role, text in history]}
    if json_mode:
        body["generationConfig"] = {"responseMimeType": "application/json"}
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    try:
        r = requests.post(url, headers={"x-goog-api-key": cfg["api_key"]}, json=body, timeout=120)
    except requests.RequestException as e:
        raise GeminiError(f"Không kết nối được tới Gemini: {e}")
    if not r.ok:
        try:
            detail = r.json()["error"]["message"]
        except Exception:
            detail = r.text[:300]
        if r.status_code == 429:
            raise GeminiError(f"Gemini đang giới hạn lượt gọi (429). Chờ một lúc rồi gửi lại. {detail}", 429)
        raise GeminiError(f"Gemini trả lỗi {r.status_code}: {detail}")
    data = r.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError):
        text = ""
    if not text.strip():
        raise GeminiError("Gemini không trả về nội dung (có thể bị bộ lọc chặn). Thử diễn đạt lại.")
    usage = data.get("usageMetadata") or {}
    prompt, total = usage.get("promptTokenCount"), usage.get("totalTokenCount")
    # token ra = tổng - vào, để tính cả token "suy nghĩ" của model (cũng bị tính tiền).
    tokens = (prompt, total - prompt) if isinstance(prompt, int) and isinstance(total, int) else (None, None)
    return text, tokens


def parse_reply(raw):
    """Trả về (narration, state_changes). Ném ValueError nếu không dùng được."""
    data = json.loads(raw)  # JSONDecodeError là một ValueError
    narration = data.get("narration") if isinstance(data, dict) else None
    if not isinstance(narration, str) or not narration.strip():
        raise ValueError("thiếu narration")
    changes = data.get("state_changes")
    return narration.strip(), changes if isinstance(changes, dict) else {}


def generate(system_prompt, history):
    # JSON hỏng thì thử lại một lần; lỗi từ Gemini (429...) không thử lại ở đây.
    for _ in range(2):
        try:
            raw, tokens = call_gemini(system_prompt, history)
            narration, changes = parse_reply(raw)
            return narration, changes, tokens
        except ValueError:
            pass
    raise GeminiError("AI trả về dữ liệu sai định dạng hai lần liên tiếp. Thử gửi lại.")


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _name_key(name):
    return unicodedata.normalize("NFC", name.strip()).casefold()


def _words(text):
    return {w for w in re.findall(r"\w+", unicodedata.normalize("NFC", text).casefold()) if len(w) >= 4}


def _as_list(value):
    return value if isinstance(value, list) else []


def _names(value):
    return [n.strip() for n in _as_list(value) if isinstance(n, str) and n.strip()]


# ---------- Áp thay đổi từ AI vào DB (mục sai định dạng bị bỏ qua) ----------

def apply_characters(db, story_id, characters, turn):
    """Thêm nhân vật mới hoặc gộp thay đổi vào nhân vật đã có (khớp theo tên)."""
    for c in _as_list(characters):
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            continue
        name = unicodedata.normalize("NFC", c["name"].strip())
        if not name:
            continue
        traits = c["traits"].strip() if isinstance(c.get("traits"), str) else ""
        stats = c["stats"] if isinstance(c.get("stats"), dict) else {}
        stats = {k: v for k, v in stats.items() if v is not None}
        row = db.execute(
            "SELECT id, traits, stats_json FROM characters WHERE story_id = ? AND name_key = ?",
            (story_id, _name_key(name)),
        ).fetchone()
        if row:
            merged = {**json.loads(row["stats_json"]), **stats}
            db.execute(
                "UPDATE characters SET traits = ?, stats_json = ?, last_turn = ? WHERE id = ?",
                (traits or row["traits"], _dumps(merged), turn, row["id"]),
            )
        else:
            db.execute(
                "INSERT INTO characters (story_id, name, name_key, traits, stats_json, last_turn) VALUES (?, ?, ?, ?, ?, ?)",
                (story_id, name, _name_key(name), traits, _dumps(stats), turn),
            )


def apply_scene(db, story_id, scene, turn):
    if not isinstance(scene, dict):
        return
    current = json.loads(db.execute("SELECT scene_json FROM stories WHERE id = ?", (story_id,)).fetchone()[0])
    if isinstance(scene.get("location"), str) and scene["location"].strip():
        current["location"] = scene["location"].strip()
    if isinstance(scene.get("present"), list):
        current["present"] = _names(scene["present"])
    db.execute("UPDATE stories SET scene_json = ? WHERE id = ?", (_dumps(current), story_id))
    for name in current.get("present", []):
        db.execute(
            "UPDATE characters SET last_turn = ? WHERE story_id = ? AND name_key = ?",
            (turn, story_id, _name_key(name)),
        )


def apply_events(db, story_id, events, turn):
    for e in _as_list(events)[:MAX_EVENTS_PER_TURN]:
        if not isinstance(e, dict) or not isinstance(e.get("text"), str) or not e["text"].strip():
            continue
        imp = e.get("importance")
        imp = imp if type(imp) is int and 1 <= imp <= 5 else 3
        location = e["location"].strip() if isinstance(e.get("location"), str) else ""
        keys = [_name_key(n) for n in _names(e.get("characters"))]
        db.execute(
            "INSERT INTO events (story_id, turn, text, importance, location, char_keys) VALUES (?, ?, ?, ?, ?, ?)",
            (story_id, turn, e["text"].strip(), imp, location, _dumps(keys)),
        )


# ---------- Dựng prompt: chỉ gửi phần liên quan ----------

def retrieve_events(db, story_id, turn, focus_keys, location, text):
    """Sự kiện cũ (ngoài cửa sổ gần đây) liên quan nhất: độ quan trọng + trùng địa điểm/nhân vật/từ khoá."""
    rows = db.execute(
        "SELECT turn, text, importance, location, char_keys FROM events "
        "WHERE story_id = ? AND turn < ? AND (summarized = 0 OR importance >= ?)",
        (story_id, turn - RECENT_TURNS, KEEP_IMPORTANCE),
    ).fetchall()
    words = _words(text)
    scored = []
    for e in rows:
        score = e["importance"]
        if location and e["location"].casefold() == location.casefold():
            score += 3
        score += 2 * len(focus_keys & set(json.loads(e["char_keys"])))
        score += min(3, len(words & _words(e["text"])))
        scored.append((score, e["turn"], e))
    top = sorted(scored, key=lambda s: (-s[0], -s[1]))[:EVENT_LIMIT]
    return [e for _, _, e in sorted(top, key=lambda s: s[1])]


def build_context(db, story_id, story, text, turn):
    """Trả về (system_prompt, tin nhắn người chơi kèm các khối ngữ cảnh)."""
    scene = json.loads(story["scene_json"])
    location = scene.get("location", "")
    present = {_name_key(n) for n in scene.get("present", [])}
    text_key = unicodedata.normalize("NFC", text).casefold()

    def in_focus(c):
        key = _name_key(c["name"])
        mentioned = re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", text_key) is not None
        return key in present or mentioned or c["last_turn"] >= turn - RECENT_TURNS

    chars = db.execute(
        "SELECT name, traits, stats_json, last_turn FROM characters WHERE story_id = ? ORDER BY last_turn DESC, id",
        (story_id,),
    ).fetchall()
    focus = [c for c in chars if in_focus(c)]
    others = [c["name"] for c in chars if not in_focus(c)][:ROSTER_LIMIT]
    events = retrieve_events(db, story_id, turn, {_name_key(c["name"]) for c in focus}, location, text)

    lines = [f"[Cảnh hiện tại] {location or 'chưa xác định'}", "[Nhân vật liên quan]"]
    lines += [f"- {c['name']} | {c['traits']} | {c['stats_json']}" for c in focus] or ["(chưa có)"]
    if others:
        lines.append("[Nhân vật khác đã biết] " + ", ".join(others))
    if events:
        lines.append("[Sự kiện liên quan]")
        lines += [f"- (lượt {e['turn']}) {e['text']}" for e in events]
    lines += ["", "[Người chơi]", text]

    system_prompt = story["system_prompt"] + FORMAT_PROMPT
    if story["summary"]:
        system_prompt += f"\n\n[Tóm tắt truyện đến nay]\n{story['summary']}"
    return system_prompt, "\n".join(lines)


# ---------- Nén ký ức ----------

def maybe_compact(db, story_id, turn):
    """Đủ COMPACT_AT sự kiện cũ chưa tóm tắt thì gộp vào bản tóm tắt. Lỗi thì bỏ qua, lượt sau thử lại."""
    old = db.execute(
        "SELECT id, turn, text FROM events WHERE story_id = ? AND summarized = 0 AND turn < ? ORDER BY turn, id",
        (story_id, turn + 1 - RECENT_TURNS),
    ).fetchall()
    if len(old) < COMPACT_AT:
        return
    summary = db.execute("SELECT summary FROM stories WHERE id = ?", (story_id,)).fetchone()[0]
    lines = "\n".join(f"- (lượt {e['turn']}) {e['text']}" for e in old)
    prompt = f"Tóm tắt hiện tại:\n{summary or '(trống)'}\n\nSự kiện mới cần gộp:\n{lines}"
    try:
        new_summary, _ = call_gemini(SUMMARY_PROMPT, [("user", prompt)], json_mode=False)
    except GeminiError:
        return
    db.execute("UPDATE stories SET summary = ? WHERE id = ?", (new_summary.strip(), story_id))
    db.executemany("UPDATE events SET summarized = 1 WHERE id = ?", [(e["id"],) for e in old])
    db.commit()


# ---------- Các endpoint ----------

@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/stories")
def list_stories():
    rows = get_db().execute("SELECT id, title FROM stories ORDER BY id DESC").fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/stories")
def create_story():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify(error="Cần đặt tên truyện."), 400
    db = get_db()
    cur = db.execute(
        "INSERT INTO stories (title, system_prompt) VALUES (?, ?)",
        (title, (data.get("system_prompt") or "").strip()),
    )
    db.commit()
    return jsonify(id=cur.lastrowid, title=title), 201


@app.get("/api/stories/<int:story_id>/messages")
def get_messages(story_id):
    rows = get_db().execute(
        "SELECT role, content, tokens_in, tokens_out FROM messages WHERE story_id = ? ORDER BY id", (story_id,)
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/stories/<int:story_id>/chat")
def chat(story_id):
    db = get_db()
    story = db.execute(
        "SELECT system_prompt, summary, scene_json FROM stories WHERE id = ?", (story_id,)
    ).fetchone()
    if not story:
        return jsonify(error="Không tìm thấy truyện."), 404
    text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify(error="Tin nhắn trống."), 400

    turn = db.execute(
        "SELECT COUNT(*) FROM messages WHERE story_id = ? AND role = 'user'", (story_id,)
    ).fetchone()[0] + 1
    rows = db.execute(
        "SELECT role, content FROM messages WHERE story_id = ? ORDER BY id DESC LIMIT ?",
        (story_id, RECENT_TURNS * 2),
    ).fetchall()
    history = [(r["role"], r["content"]) for r in reversed(rows)]
    system_prompt, user_block = build_context(db, story_id, story, text, turn)
    history.append(("user", user_block))

    try:
        narration, changes, (tokens_in, tokens_out) = generate(system_prompt, history)
    except GeminiError as e:
        return jsonify(error=str(e)), e.status

    # Chỉ lưu khi AI đã trả lời thành công, để lượt lỗi không làm lệch lịch sử.
    db.execute("INSERT INTO messages (story_id, role, content) VALUES (?, 'user', ?)", (story_id, text))
    db.execute(
        "INSERT INTO messages (story_id, role, content, tokens_in, tokens_out) VALUES (?, 'model', ?, ?, ?)",
        (story_id, narration, tokens_in, tokens_out),
    )
    apply_characters(db, story_id, changes.get("characters"), turn)
    apply_scene(db, story_id, changes.get("scene"), turn)
    apply_events(db, story_id, changes.get("events"), turn)
    db.commit()
    maybe_compact(db, story_id, turn)
    return jsonify(reply=narration, tokens_in=tokens_in, tokens_out=tokens_out)


@app.get("/api/stories/<int:story_id>/characters")
def get_characters(story_id):
    rows = get_db().execute(
        "SELECT name, traits, stats_json FROM characters WHERE story_id = ? ORDER BY id", (story_id,)
    ).fetchall()
    return jsonify([{"name": r["name"], "traits": r["traits"], "stats": json.loads(r["stats_json"])} for r in rows])


@app.get("/api/stories/<int:story_id>/memory")
def get_memory(story_id):
    db = get_db()
    story = db.execute("SELECT summary, scene_json FROM stories WHERE id = ?", (story_id,)).fetchone()
    if not story:
        return jsonify(error="Không tìm thấy truyện."), 404
    events = db.execute(
        "SELECT turn, text, importance, location, summarized FROM events WHERE story_id = ? ORDER BY turn, id",
        (story_id,),
    ).fetchall()
    return jsonify(summary=story["summary"], scene=json.loads(story["scene_json"]), events=[dict(e) for e in events])


if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000, debug=True)
