import json
import re
import sqlite3
import time
from array import array
from operator import mul
import unicodedata
from pathlib import Path
from urllib.parse import quote

import requests
from flask import Flask, Response, g, jsonify, request, send_from_directory

BASE = Path(__file__).parent
DB_PATH = BASE / "roleplay.db"

RECENT_TURNS = 2      # số lượt gần nhất gửi nguyên văn cho AI (truyện dài thì mỗi lượt rất tốn input)
EVENT_LIMIT = 6       # số sự kiện cũ liên quan nhất gửi kèm mỗi lượt
ROSTER_LIMIT = 30     # số tên nhân vật "khác" gửi kèm (chỉ tên, không chỉ số)
COMPACT_AT = 12       # đủ bấy nhiêu sự kiện cũ chưa tóm tắt thì nén vào bản tóm tắt
KEEP_IMPORTANCE = 4   # sự kiện từ mức này trở lên vẫn được truy xuất dù đã tóm tắt
MAX_EVENTS_PER_TURN = 3
EMBED_MODEL = "gemini-embedding-2"   # đổi/tắt bằng "embed_model" trong config.json ("" = tắt)
EMBED_DIM = 768
GRAPH_MAX = 300        # bản đồ chỉ vẽ bấy nhiêu sự kiện mới nhất (so từng cặp bằng Python)
GRAPH_NEIGHBORS = 2    # mỗi sự kiện nối với bấy nhiêu sự kiện giống nghĩa nhất
EMBED_BATCH = 50       # số sự kiện cũ tối đa được tính bù vector mỗi lượt
SIM_WEIGHT = 6         # điểm cộng tối đa cho độ giống nghĩa
CAUSE_DEPTH = 2        # lần ngược tối đa mấy bước nguyên nhân
MAX_OUTPUT_TOKENS = 4096   # trần token ra mỗi lượt (đổi bằng "max_output_tokens" trong config.json)
STATE_MARK = re.compile(r"^[ \t]*={2,}[ \t]*TRANG_THAI[ \t]*={2,}[ \t]*$", re.M)
RETRY_WAIT_MAX = 45   # 429: chờ tối đa bấy nhiêu giây mỗi lần; yêu cầu chờ lâu hơn thì báo lỗi luôn
RETRY_TIMES = 3       # số lần thử lại tối đa cho 429 và lỗi 5xx
USAGE = []            # [lúc gọi, token vào, token ra] của các lệnh gọi Gemini trong 60 giây (chỉ lưu RAM)
_sleep = time.sleep   # tách riêng để test thay bằng hàm không chờ
SNAPSHOT_KEEP = 5     # số lượt gần nhất có thể hoàn tác chính xác (xoá/tạo lại)

# Chỉ mô tả cách web hoạt động; luật chơi của truyện nối phía sau (không lưu trong DB).
FORMAT_PROMPT = """

CÁCH LÀM VIỆC: mỗi lượt bạn nhận (1) bản tóm tắt truyện đến nay (nếu có, ở cuối hướng dẫn này), (vài lượt gần nhất là các tin trước đó), và trong tin của người chơi: [Cảnh hiện tại], [Nhân vật liên quan], [Nhân vật khác đã biết], [Sự kiện liên quan], [Sự kiện vừa xảy ra]. Đó là toàn bộ trí nhớ của bạn: dùng để giữ nhất quán, đừng nhắc lại nguyên văn các khối đó.

ĐỊNH DẠNG TRẢ LỜI (KHÔNG dùng JSON): viết phần truyện bằng chữ thường, tự do, rồi một dòng đúng như sau, rồi khối trạng thái:
===TRANG_THAI===
@nv Tên nhân vật | traits=một dòng tính cách/vai trò | tên chỉ số=giá trị | tên chỉ số=giá trị
@sk 3 | địa điểm | tên, tên | một câu ngắn về sự kiện (số đầu là độ quan trọng 1-5) | #12
@canh địa điểm | tên, tên
Mỗi dòng @ là một mục; dòng nào không có gì để ghi thì bỏ hẳn dòng đó. Khối trạng thái luôn ở CUỐI, không viết gì sau nó, và không viết lại truyện trong đó. Lượt nào không có thay đổi gì vẫn phải có dòng ===TRANG_THAI=== (để trống phía dưới).

Quy tắc:
- Phần truyện (trước dòng ===TRANG_THAI===) là toàn bộ phần hiển thị cho người chơi. Cách kể, văn phong, độ dài, bố cục và nhân vật hoàn toàn theo luật chơi của truyện ở phần sau. Khối trạng thái phải thật ngắn.
- @nv chỉ liệt kê nhân vật MỚI xuất hiện (có tên) hoặc nhân vật có chỉ số/đặc điểm THAY ĐỔI trong lượt này. Nhân vật của người chơi cũng tính nếu chưa có. Với nhân vật đã có, chỉ ghi các chỉ số thay đổi, và ghi GIÁ TRỊ MỚI (không ghi lượng tăng/giảm). traits chỉ ghi khi cần đổi.
- Chỉ số: nhân vật đã có chỉ số nào thì dùng lại ĐÚNG tên chỉ số đó (giữ nguyên cách viết), không đặt tên khác cho cùng một thứ. Chỉ thêm chỉ số mới khi thật sự cần.
- @sk: ghi 0-2 sự kiện THỰC SỰ đáng nhớ vừa xảy ra (quyết định, phát hiện, đổi quan hệ, chiến đấu, lời hứa, vật phẩm quan trọng). Mỗi sự kiện một câu ngắn, đủ rõ để hiểu khi đọc lại sau này mà không cần truyện. Độ quan trọng: 1 vụn vặt, 3 bình thường, 5 bước ngoặt của cả truyện. Không có gì đáng nhớ thì không ghi dòng @sk.
- Nguyên nhân: nếu sự kiện mới xảy ra DO một sự kiện đã cho (có số #), thêm " | #số" ở cuối dòng @sk. Không rõ thì bỏ phần này, đừng đoán.
- @canh: chỉ ghi khi địa điểm hoặc những người có mặt thay đổi, và ở lượt đầu tiên. Danh sách người có mặt luôn gồm cả nhân vật của người chơi.
- Dùng đúng tên trong danh sách nhân vật đã cho. Không có gì thay đổi thì bỏ dòng đó.

CHỈ SỐ VÀ TRẠNG THÁI (áp dụng cho mọi truyện):
- Mọi thứ thuộc về trạng thái của nhân vật (chỉ số, cấp độ/cảnh giới, mức độ, tiền, vật phẩm đang giữ, mục tiêu hiện tại, quan hệ...) CHỈ được lưu ở các dòng @nv (dạng tên chỉ số=giá trị). Phần truyện là chữ để đọc, không phải nơi lưu trạng thái.
- Nếu luật chơi yêu cầu in bảng trạng thái hoặc thông tin ở đầu/cuối lượt, đặt bảng đó trong phần truyện như chữ để người chơi đọc. Số liệu trong bảng phải khớp với các dòng @nv của lượt này. Bảng không thay cho dòng @nv.
- Lượt nào có chỉ số đổi thì ghi giá trị mới vào dòng @nv. Không để truyện nói một đằng, @nv một nẻo.
- Giá trị chỉ số là số hoặc chuỗi ngắn (dưới khoảng 60 ký tự). Mô tả dài đưa vào traits hoặc @sk. Giá trị không được chứa ký tự |."""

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
    ("messages", "snapshot", "TEXT"),  # trạng thái trước lượt này, chỉ giữ ở lượt cuối để hoàn tác
    ("events", "cause_id", "INTEGER"),
    ("events", "embedding", "BLOB"),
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


def _retry_delay(err):
    """Số giây Gemini yêu cầu chờ (trường retryDelay dạng "12s"); mặc định 10."""
    for d in err.get("details") or []:
        m = re.fullmatch(r"([\d.]+)s", str(d.get("retryDelay", "")))
        if m:
            return float(m.group(1)) + 1
    return 10


def recent_usage():
    now = time.monotonic()
    USAGE[:] = [u for u in USAGE if now - u[0] < 60]
    return [{"age": now - t, "tokens_in": i, "tokens_out": o} for t, i, o in USAGE]


def call_gemini(system_prompt, history, json_mode=True, retry=True):
    """Trả về (text, (token_vào, token_ra)); token là None nếu Gemini không báo.
    retry=True: 429 (chờ ngắn) và lỗi 5xx được tự thử lại vài lần."""
    cfg = load_config()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent"
    body = {"contents": [{"role": role, "parts": [{"text": text}]} for role, text in history]}
    gen = {"maxOutputTokens": int(cfg.get("max_output_tokens", MAX_OUTPUT_TOKENS))}
    if cfg.get("thinking_level"):  # tuỳ chọn, ví dụ "minimal": bớt token suy nghĩ để dành cho chữ
        gen["thinkingConfig"] = {"thinkingLevel": cfg["thinking_level"]}
    if json_mode:
        gen["responseMimeType"] = "application/json"
    body["generationConfig"] = gen
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    for attempt in range(RETRY_TIMES + 1):
        call = [time.monotonic(), 0, 0]  # mỗi lần gửi, kể cả thử lại, tính một lượt
        USAGE.append(call)
        try:
            r = requests.post(url, headers={"x-goog-api-key": cfg["api_key"]}, json=body, timeout=120)
        except requests.RequestException as e:
            raise GeminiError(f"Không kết nối được tới Gemini: {e}")
        if r.ok:
            break
        try:
            err = r.json()["error"]
            detail = err["message"]
        except Exception:
            err, detail = {}, r.text[:300]
        last_try = attempt == RETRY_TIMES or not retry
        if r.status_code == 429:
            wait = _retry_delay(err)
            if "PerDay" in detail or "per day" in detail.lower():
                raise GeminiError(f"Đã hết hạn mức trong ngày của Gemini (429). Thử lại vào ngày mai hoặc đổi API key. {detail}", 429)
            if last_try or wait > RETRY_WAIT_MAX:
                raise GeminiError(f"Gemini đang giới hạn lượt gọi (429), cần chờ khoảng {int(wait)} giây. Bấm gửi lại sau đó. {detail}", 429)
            _sleep(wait)
        elif r.status_code >= 500 and not last_try:
            _sleep(2 * (attempt + 1))
        else:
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
    call[1:] = [tokens[0] or 0, tokens[1] or 0]
    return text, tokens


def embed_texts(texts):
    """Vector đã chuẩn hoá cho từng câu; None nếu tắt hoặc lỗi (khi đó chấm điểm như cũ)."""
    try:
        cfg = load_config()
        model = cfg.get("embed_model", EMBED_MODEL)
        if not model:
            return None
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents",
            headers={"x-goog-api-key": cfg["api_key"]},
            json={"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": t}]},
                                "outputDimensionality": EMBED_DIM} for t in texts]},
            timeout=15,
        )
        if not r.ok:
            print(f"Embedding lỗi {r.status_code}: {r.text[:200]}")
            return None
        out = []
        for e in r.json()["embeddings"]:
            norm = sum(x * x for x in e["values"]) ** 0.5 or 1
            out.append(array("f", (x / norm for x in e["values"])))
        return out if len(out) == len(texts) else None
    except (GeminiError, requests.RequestException, KeyError, ValueError, TypeError) as e:
        print(f"Embedding lỗi: {e}")
        return None


def _num(v):
    for conv in (int, float):
        try:
            return conv(v)
        except ValueError:
            pass
    return v


def _bar_split(text, n):
    return [x.strip() for x in text.split("|", n - 1)]


def parse_state(block):
    """Đọc khối trạng thái (các dòng @nv / @sk / @canh) thành dict cùng dạng JSON cũ. Dòng sai bị bỏ qua."""
    chars, events, scene = [], [], None
    for line in block.splitlines():
        line = line.strip().lstrip("`").strip()
        if line.startswith("@nv "):
            parts = [x.strip() for x in line[4:].split("|")]
            if not parts[0]:
                continue
            c, stats = {"name": parts[0]}, {}
            for part in parts[1:]:
                k, eq, v = part.partition("=")
                k, v = k.strip(), v.strip()
                if not eq or not k or not v:
                    continue
                if k.lower() == "traits":
                    c["traits"] = v
                else:
                    stats[k] = _num(v)
            if stats:
                c["stats"] = stats
            chars.append(c)
        elif line.startswith("@sk "):
            body, cause = line[4:], None
            m = re.search(r"\|\s*#(\d+)\s*$", body)
            if m:
                body, cause = body[:m.start()], int(m.group(1))
            parts = _bar_split(body, 4)
            if len(parts) == 4 and parts[3]:
                imp = parts[0] if parts[0].isdigit() else 3
                events.append({"text": parts[3], "importance": int(imp), "location": parts[1],
                               "characters": [n.strip() for n in parts[2].split(",") if n.strip()], "cause": cause})
        elif line.startswith("@canh "):
            parts = _bar_split(line[6:], 2)
            scene = {"location": parts[0], "present": [n.strip() for n in parts[1].split(",") if n.strip()] if len(parts) > 1 else []}
    out = {}
    if chars:
        out["characters"] = chars
    if events:
        out["events"] = events
    if scene:
        out["scene"] = scene
    return out


def parse_reply(raw):
    """Trả về (narration, state_changes, có_khối_trạng_thái). Ném ValueError nếu không có truyện."""
    m = STATE_MARK.search(raw)
    story, block = (raw[:m.start()], raw[m.end():]) if m else (raw, "")
    story = story.strip()
    if not story:
        raise ValueError("thiếu truyện")
    return story, parse_state(block), bool(m)


TURN_REMINDER = "\n\n[Nhắc: KHÔNG lặp hay thuật lại lời, hành động của người chơi; viết tiếp từ phản ứng sau đó theo luật chơi, rồi dòng ===TRANG_THAI=== và các dòng @nv/@sk/@canh.]"

EXTRACT_PROMPT = """Đọc đoạn truyện và trạng thái đã biết, rồi chỉ trả về JSON các thay đổi xảy ra trong đoạn truyện:
{"characters": [{"name": "tên", "traits": "một dòng, chỉ khi mới/đổi", "stats": {"tên chỉ số": giá trị mới}}], "events": [{"text": "một câu ngắn", "importance": 3, "location": "địa điểm", "characters": ["tên"], "cause": số # của sự kiện nguyên nhân hoặc null}], "scene": {"location": "địa điểm", "present": ["tên"]}}
Chỉ ghi nhân vật mới hoặc có chỉ số/đặc điểm thay đổi; dùng đúng tên và tên chỉ số đã biết; 0-2 sự kiện thật sự đáng nhớ; scene chỉ khi đổi. Không có gì thì dùng {}."""


def extract_state(story, context):
    """Dự phòng khi AI quên khối trạng thái: một lệnh nhỏ trích thay đổi từ truyện vừa viết. Lỗi thì bỏ qua."""
    try:
        raw, _ = call_gemini(EXTRACT_PROMPT, [("user", f"{context}\n\n[Truyện vừa viết]\n{story}")], retry=False)
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (GeminiError, ValueError):
        return {}


def generate(system_prompt, history):
    # Hết truyện (rỗng) thì thử lại một lần; lỗi từ Gemini (429...) không thử lại ở đây.
    for _ in range(2):
        try:
            raw, tokens = call_gemini(system_prompt, history, json_mode=False)
            story, changes, has_state = parse_reply(raw)
            return story, changes, has_state, tokens
        except ValueError:
            pass
    raise GeminiError("AI trả về nội dung rỗng hai lần liên tiếp. Thử gửi lại.")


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
        cause = e.get("cause")
        if type(cause) is not int or not db.execute(
                "SELECT 1 FROM events WHERE id = ? AND story_id = ?", (cause, story_id)).fetchone():
            cause = None
        db.execute(
            "INSERT INTO events (story_id, turn, text, importance, location, char_keys, cause_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (story_id, turn, e["text"].strip(), imp, location, _dumps(keys), cause),
        )


# ---------- Dựng prompt: chỉ gửi phần liên quan ----------

def similarities(db, story_id, query):
    """{id sự kiện: độ giống nghĩa 0..1 so với câu hỏi}. Gộp luôn việc tính vector còn thiếu vào một lần gọi."""
    missing = db.execute(
        "SELECT id, text FROM events WHERE story_id = ? AND embedding IS NULL ORDER BY id DESC LIMIT ?",
        (story_id, EMBED_BATCH),
    ).fetchall()
    has_any = db.execute("SELECT 1 FROM events WHERE story_id = ?", (story_id,)).fetchone()
    if not has_any:
        return {}
    vectors = embed_texts([f"task: search result | query: {query}"]
                          + [f"title: none | text: {e['text']}" for e in missing])
    if not vectors:
        return {}
    db.executemany("UPDATE events SET embedding = ? WHERE id = ?",
                   [(v.tobytes(), e["id"]) for e, v in zip(missing, vectors[1:])])
    db.commit()
    sims = {
        r["id"]: sum(x * y for x, y in zip(vectors[0], array("f", r["embedding"])))
        for r in db.execute("SELECT id, embedding FROM events WHERE story_id = ? AND embedding IS NOT NULL", (story_id,))
    }
    if not sims:
        return {}
    low, high = min(sims.values()), max(sims.values())
    return {i: (v - low) / (high - low) if high > low else 0 for i, v in sims.items()}


def retrieve_events(db, story_id, turn, focus_keys, location, text):
    """Sự kiện cũ liên quan nhất (quan trọng + địa điểm/nhân vật/từ khoá/nghĩa), kèm chuỗi nguyên nhân."""
    sims = similarities(db, story_id, f"{location}. {text}" if location else text)
    rows = db.execute(
        "SELECT id, turn, text, importance, location, char_keys, summarized, cause_id FROM events WHERE story_id = ?",
        (story_id,),
    ).fetchall()
    by_id = {e["id"]: e for e in rows}
    old = lambda e: e["turn"] < turn - RECENT_TURNS
    words = _words(text)
    scored = []
    for e in rows:
        if not old(e) or (e["summarized"] and e["importance"] < KEEP_IMPORTANCE):
            continue
        score = e["importance"] + SIM_WEIGHT * sims.get(e["id"], 0)
        if location and e["location"].casefold() == location.casefold():
            score += 3
        score += 2 * len(focus_keys & set(json.loads(e["char_keys"])))
        score += min(3, len(words & _words(e["text"])))
        scored.append((score, e["turn"], e))
    picked = {}
    for _, _, e in sorted(scored, key=lambda s: (-s[0], -s[1])):
        # nguyên nhân được kéo theo kể cả khi đã tóm tắt hoặc ít quan trọng
        for _step in range(CAUSE_DEPTH + 1):
            if e is None or not old(e) or len(picked) >= EVENT_LIMIT:
                break
            picked[e["id"]] = e
            e = by_id.get(e["cause_id"])
    return sorted(picked.values(), key=lambda e: (e["turn"], e["id"]))


def _event_line(e):
    cause = f" (do #{e['cause_id']})" if e["cause_id"] else ""
    return f"- #{e['id']} (lượt {e['turn']}) {e['text']}{cause}"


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
        lines += [_event_line(e) for e in events]
    recent = db.execute(  # để AI trỏ được nguyên nhân tới chuyện vừa xảy ra
        "SELECT id, turn, text, cause_id FROM events WHERE story_id = ? AND turn >= ? AND turn > 0 ORDER BY id DESC LIMIT ?",
        (story_id, turn - RECENT_TURNS, EVENT_LIMIT),
    ).fetchall()
    if recent:
        lines.append("[Sự kiện vừa xảy ra]")
        lines += [_event_line(e) for e in reversed(recent)]
    lines += ["", "[Người chơi]", text]

    system_prompt = FORMAT_PROMPT.strip() + "\n\n[Luật chơi và phong cách của truyện]\n" + story["system_prompt"]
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
        new_summary, _ = call_gemini(SUMMARY_PROMPT, [("user", prompt)], json_mode=False, retry=False)
    except GeminiError:
        return
    db.execute("UPDATE stories SET summary = ? WHERE id = ?", (new_summary.strip(), story_id))
    db.executemany("UPDATE events SET summarized = 1 WHERE id = ?", [(e["id"],) for e in old])
    db.commit()


# ---------- Các endpoint ----------

@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/usage")
def usage():
    return jsonify(recent_usage())


@app.get("/api/stories")
def list_stories():
    rows = get_db().execute("SELECT id, title, system_prompt FROM stories ORDER BY id DESC").fetchall()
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


@app.patch("/api/stories/<int:story_id>")
def edit_story(story_id):
    """Sửa tên và luật chơi của truyện đã tạo; có hiệu lực từ lượt chat kế tiếp."""
    db = get_db()
    row = db.execute("SELECT title, system_prompt FROM stories WHERE id = ?", (story_id,)).fetchone()
    if not row:
        return jsonify(error="Không tìm thấy truyện."), 404
    data = request.get_json(silent=True) or {}
    title = data["title"].strip() if isinstance(data.get("title"), str) else row["title"]
    if not title:
        return jsonify(error="Cần đặt tên truyện."), 400
    prompt = data["system_prompt"].strip() if isinstance(data.get("system_prompt"), str) else row["system_prompt"]
    db.execute("UPDATE stories SET title = ?, system_prompt = ? WHERE id = ?", (title, prompt, story_id))
    db.commit()
    return jsonify(id=story_id, title=title, system_prompt=prompt)


@app.delete("/api/stories/<int:story_id>")
def delete_story(story_id):
    db = get_db()
    if not db.execute("SELECT 1 FROM stories WHERE id = ?", (story_id,)).fetchone():
        return jsonify(error="Không tìm thấy truyện."), 404
    for table in ("messages", "characters", "events"):
        db.execute(f"DELETE FROM {table} WHERE story_id = ?", (story_id,))
    db.execute("DELETE FROM stories WHERE id = ?", (story_id,))
    db.commit()
    return "", 204


@app.get("/api/stories/<int:story_id>/messages")
def get_messages(story_id):
    rows = get_db().execute(
        "SELECT role, content, tokens_in, tokens_out FROM messages WHERE story_id = ? ORDER BY id", (story_id,)
    ).fetchall()
    return jsonify([dict(r) for r in rows])


def take_snapshot(db, story_id):
    """Trạng thái trước một lượt, để hoàn tác chính xác (nhân vật, cảnh, tóm tắt, sự kiện chưa tóm tắt)."""
    story = db.execute("SELECT summary, scene_json FROM stories WHERE id = ?", (story_id,)).fetchone()
    chars = db.execute(
        "SELECT name, name_key, traits, stats_json, last_turn FROM characters WHERE story_id = ?", (story_id,)
    ).fetchall()
    pending = db.execute("SELECT id FROM events WHERE story_id = ? AND summarized = 0", (story_id,)).fetchall()
    return _dumps({
        "summary": story["summary"], "scene": story["scene_json"],
        "characters": [dict(r) for r in chars], "pending": [r["id"] for r in pending],
    })


def undo_last_turn(db, story_id):
    """Xoá lượt cuối (tin người chơi + trả lời AI) và trả trạng thái về như trước lượt đó.
    Trả về (lời người chơi, có hoàn tác chính xác không), hoặc None nếu không có lượt nào."""
    rows = db.execute(
        "SELECT id, role, content, snapshot FROM messages WHERE story_id = ? ORDER BY id DESC LIMIT 2", (story_id,)
    ).fetchall()
    if len(rows) < 2 or rows[0]["role"] != "model" or rows[1]["role"] != "user":
        return None
    model, user = rows
    turn = db.execute("SELECT COUNT(*) FROM messages WHERE story_id = ? AND role = 'user'", (story_id,)).fetchone()[0]
    db.execute(
        "UPDATE events SET cause_id = NULL WHERE story_id = ? AND cause_id IN "
        "(SELECT id FROM events WHERE story_id = ? AND turn = ?)", (story_id, story_id, turn))
    db.execute("DELETE FROM events WHERE story_id = ? AND turn = ?", (story_id, turn))
    snap = json.loads(model["snapshot"]) if model["snapshot"] else None
    if snap:
        db.execute("UPDATE stories SET summary = ?, scene_json = ? WHERE id = ?", (snap["summary"], snap["scene"], story_id))
        db.execute("DELETE FROM characters WHERE story_id = ?", (story_id,))
        db.executemany(
            "INSERT INTO characters (story_id, name, name_key, traits, stats_json, last_turn) VALUES (?, ?, ?, ?, ?, ?)",
            [(story_id, c["name"], c["name_key"], c["traits"], c["stats_json"], c["last_turn"]) for c in snap["characters"]],
        )
        db.executemany("UPDATE events SET summarized = 0 WHERE id = ?", [(i,) for i in snap["pending"]])
    db.execute("DELETE FROM messages WHERE id IN (?, ?)", (model["id"], user["id"]))
    db.commit()
    return user["content"], bool(snap)


def run_turn(db, story_id, text):
    """Chạy một lượt chơi. Trả về (dữ liệu trả cho giao diện, mã HTTP)."""
    story = db.execute(
        "SELECT system_prompt, summary, scene_json FROM stories WHERE id = ?", (story_id,)
    ).fetchone()
    if not story:
        return {"error": "Không tìm thấy truyện."}, 404
    turn = db.execute(
        "SELECT COUNT(*) FROM messages WHERE story_id = ? AND role = 'user'", (story_id,)
    ).fetchone()[0] + 1
    rows = db.execute(
        "SELECT role, content FROM messages WHERE story_id = ? ORDER BY id DESC LIMIT ?",
        (story_id, RECENT_TURNS * 2),
    ).fetchall()
    history = [(r["role"], r["content"]) for r in reversed(rows)]
    system_prompt, user_block = build_context(db, story_id, story, text, turn)
    history.append(("user", user_block + TURN_REMINDER))

    try:
        narration, changes, has_state, (tokens_in, tokens_out) = generate(system_prompt, history)
    except GeminiError as e:
        return {"error": str(e)}, e.status
    if not has_state:  # AI quên/hỏng khối trạng thái: trích bằng lệnh nhỏ để DB không bị bỏ sót
        changes = extract_state(narration, user_block)

    # Chỉ lưu khi AI đã trả lời thành công, để lượt lỗi không làm lệch lịch sử.
    snapshot = take_snapshot(db, story_id)
    db.execute("INSERT INTO messages (story_id, role, content) VALUES (?, 'user', ?)", (story_id, text))
    db.execute(
        "INSERT INTO messages (story_id, role, content, tokens_in, tokens_out, snapshot) VALUES (?, 'model', ?, ?, ?, ?)",
        (story_id, narration, tokens_in, tokens_out, snapshot),
    )
    db.execute(  # chỉ giữ snapshot của SNAPSHOT_KEEP lượt gần nhất
        "UPDATE messages SET snapshot = NULL WHERE story_id = ? AND role = 'model' AND id NOT IN "
        "(SELECT id FROM messages WHERE story_id = ? AND role = 'model' ORDER BY id DESC LIMIT ?)",
        (story_id, story_id, SNAPSHOT_KEEP),
    )
    apply_characters(db, story_id, changes.get("characters"), turn)
    apply_scene(db, story_id, changes.get("scene"), turn)
    apply_events(db, story_id, changes.get("events"), turn)
    db.commit()
    maybe_compact(db, story_id, turn)
    return {"reply": narration, "tokens_in": tokens_in, "tokens_out": tokens_out}, 200


@app.post("/api/stories/<int:story_id>/chat")
def chat(story_id):
    text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify(error="Tin nhắn trống."), 400
    payload, status = run_turn(get_db(), story_id, text)
    return jsonify(payload), status


@app.delete("/api/stories/<int:story_id>/last")
def delete_last(story_id):
    """Xoá lượt cuối; trả lời người chơi về để giao diện đưa vào ô soạn (dùng cho "sửa")."""
    undone = undo_last_turn(get_db(), story_id)
    if not undone:
        return jsonify(error="Chưa có lượt nào để xoá."), 404
    return jsonify(text=undone[0], exact=undone[1])


@app.post("/api/stories/<int:story_id>/regenerate")
def regenerate(story_id):
    """Xoá lượt cuối rồi chạy lại với cùng lời người chơi. Nếu AI lỗi, trả lời người chơi về để gửi lại."""
    db = get_db()
    undone = undo_last_turn(db, story_id)
    if not undone:
        return jsonify(error="Chưa có lượt nào để tạo lại."), 404
    payload, status = run_turn(db, story_id, undone[0])
    if status != 200:
        payload["text"] = undone[0]
    return jsonify(payload), status


def _char_out(r):
    return {"id": r["id"], "name": r["name"], "traits": r["traits"], "stats": json.loads(r["stats_json"])}


@app.get("/api/stories/<int:story_id>/characters")
def get_characters(story_id):
    rows = get_db().execute(
        "SELECT id, name, traits, stats_json FROM characters WHERE story_id = ? ORDER BY id", (story_id,)
    ).fetchall()
    return jsonify([_char_out(r) for r in rows])


@app.get("/api/stories/<int:story_id>/memory")
def get_memory(story_id):
    db = get_db()
    story = db.execute("SELECT summary, scene_json FROM stories WHERE id = ?", (story_id,)).fetchone()
    if not story:
        return jsonify(error="Không tìm thấy truyện."), 404
    events = db.execute(
        "SELECT id, turn, text, importance, location, summarized, cause_id FROM events WHERE story_id = ? ORDER BY turn, id",
        (story_id,),
    ).fetchall()
    return jsonify(summary=story["summary"], scene=json.loads(story["scene_json"]), events=[dict(e) for e in events])


@app.get("/api/stories/<int:story_id>/graph")
def get_graph(story_id):
    """Bản đồ sự kiện: chỉ đọc DB, dùng vector đã lưu, không gọi API."""
    db = get_db()
    if not _story_exists(db, story_id):
        return jsonify(error="Không tìm thấy truyện."), 404
    rows = db.execute(
        "SELECT id, turn, text, importance, location, cause_id, embedding FROM events "
        "WHERE story_id = ? ORDER BY id DESC LIMIT ?", (story_id, GRAPH_MAX)).fetchall()[::-1]
    ids = {r["id"] for r in rows}
    edges = [{"from": r["cause_id"], "to": r["id"], "type": "cause"} for r in rows if r["cause_id"] in ids]
    linked = {frozenset((e["from"], e["to"])) for e in edges}
    vectors = [(r["id"], array("f", r["embedding"])) for r in rows if r["embedding"]]
    near = {i: [] for i, _ in vectors}
    for n, (a, va) in enumerate(vectors):
        for b, vb in vectors[n + 1:]:
            score = sum(map(mul, va, vb))
            near[a].append((score, b))
            near[b].append((score, a))
    for a, scores in near.items():
        for _, b in sorted(scores, reverse=True)[:GRAPH_NEIGHBORS]:
            if frozenset((a, b)) not in linked:
                linked.add(frozenset((a, b)))
                edges.append({"from": a, "to": b, "type": "similar"})
    nodes = [{k: r[k] for k in ("id", "turn", "text", "importance", "location")} for r in rows]
    return jsonify(nodes=nodes, edges=edges)


# ---------- Giai đoạn 7: sửa tay nhân vật/sự kiện, xuất/nhập truyện ----------
# Sự kiện ghi tay có turn = 0: luôn đủ điều kiện truy xuất và không bị xoá khi hoàn tác một lượt.

def _story_exists(db, story_id):
    return db.execute("SELECT 1 FROM stories WHERE id = ?", (story_id,)).fetchone() is not None


def _json_body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _clean_stats(value):
    return {str(k): v for k, v in value.items() if v is not None} if isinstance(value, dict) else {}


def _importance(value):
    return value if type(value) is int and 1 <= value <= 5 else 3


@app.post("/api/stories/<int:story_id>/characters")
def add_character(story_id):
    db = get_db()
    if not _story_exists(db, story_id):
        return jsonify(error="Không tìm thấy truyện."), 404
    data = _json_body()
    name = unicodedata.normalize("NFC", str(data.get("name") or "").strip())
    if not name:
        return jsonify(error="Cần có tên nhân vật."), 400
    if db.execute("SELECT 1 FROM characters WHERE story_id = ? AND name_key = ?", (story_id, _name_key(name))).fetchone():
        return jsonify(error="Đã có nhân vật trùng tên."), 409
    traits = data["traits"].strip() if isinstance(data.get("traits"), str) else ""
    cur = db.execute(
        "INSERT INTO characters (story_id, name, name_key, traits, stats_json) VALUES (?, ?, ?, ?, ?)",
        (story_id, name, _name_key(name), traits, _dumps(_clean_stats(data.get("stats")))),
    )
    db.commit()
    row = db.execute("SELECT id, name, traits, stats_json FROM characters WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(_char_out(row)), 201


@app.patch("/api/stories/<int:story_id>/characters/<int:char_id>")
def edit_character(story_id, char_id):
    """Sửa tay: name, traits; stats được thay nguyên cả khối (nên có thể xoá chỉ số)."""
    db = get_db()
    row = db.execute(
        "SELECT id, name, traits, stats_json FROM characters WHERE id = ? AND story_id = ?", (char_id, story_id)
    ).fetchone()
    if not row:
        return jsonify(error="Không tìm thấy nhân vật."), 404
    data = _json_body()
    name = row["name"]
    if isinstance(data.get("name"), str):
        name = unicodedata.normalize("NFC", data["name"].strip())
        if not name:
            return jsonify(error="Tên nhân vật không được trống."), 400
        if db.execute(
            "SELECT 1 FROM characters WHERE story_id = ? AND name_key = ? AND id != ?", (story_id, _name_key(name), char_id)
        ).fetchone():
            return jsonify(error="Đã có nhân vật trùng tên."), 409
    traits = data["traits"].strip() if isinstance(data.get("traits"), str) else row["traits"]
    stats = _dumps(_clean_stats(data["stats"])) if "stats" in data else row["stats_json"]
    db.execute(
        "UPDATE characters SET name = ?, name_key = ?, traits = ?, stats_json = ? WHERE id = ?",
        (name, _name_key(name), traits, stats, char_id),
    )
    db.commit()
    return jsonify(_char_out(db.execute("SELECT id, name, traits, stats_json FROM characters WHERE id = ?", (char_id,)).fetchone()))


@app.delete("/api/stories/<int:story_id>/characters/<int:char_id>")
def delete_character(story_id, char_id):
    db = get_db()
    cur = db.execute("DELETE FROM characters WHERE id = ? AND story_id = ?", (char_id, story_id))
    db.commit()
    return ("", 204) if cur.rowcount else (jsonify(error="Không tìm thấy nhân vật."), 404)


@app.post("/api/stories/<int:story_id>/events")
def add_event(story_id):
    db = get_db()
    if not _story_exists(db, story_id):
        return jsonify(error="Không tìm thấy truyện."), 404
    data = _json_body()
    text = str(data.get("text") or "").strip()
    if not text:
        return jsonify(error="Cần có nội dung sự kiện."), 400
    location = data["location"].strip() if isinstance(data.get("location"), str) else ""
    keys = [_name_key(n) for n in _names(data.get("characters"))]
    cur = db.execute(
        "INSERT INTO events (story_id, turn, text, importance, location, char_keys) VALUES (?, 0, ?, ?, ?, ?)",
        (story_id, text, _importance(data.get("importance")), location, _dumps(keys)),
    )
    db.commit()
    return jsonify(id=cur.lastrowid), 201


@app.patch("/api/stories/<int:story_id>/events/<int:event_id>")
def edit_event(story_id, event_id):
    db = get_db()
    row = db.execute(
        "SELECT text, importance, location FROM events WHERE id = ? AND story_id = ?", (event_id, story_id)
    ).fetchone()
    if not row:
        return jsonify(error="Không tìm thấy sự kiện."), 404
    data = _json_body()
    text = data["text"].strip() if isinstance(data.get("text"), str) else row["text"]
    if not text:
        return jsonify(error="Nội dung sự kiện không được trống."), 400
    importance = _importance(data["importance"]) if "importance" in data else row["importance"]
    location = data["location"].strip() if isinstance(data.get("location"), str) else row["location"]
    db.execute("UPDATE events SET text = ?, importance = ?, location = ? WHERE id = ?", (text, importance, location, event_id))
    if text != row["text"]:
        db.execute("UPDATE events SET embedding = NULL WHERE id = ?", (event_id,))
    db.commit()
    return jsonify(id=event_id, text=text, importance=importance, location=location)


@app.delete("/api/stories/<int:story_id>/events/<int:event_id>")
def delete_event(story_id, event_id):
    db = get_db()
    cur = db.execute("DELETE FROM events WHERE id = ? AND story_id = ?", (event_id, story_id))
    if cur.rowcount:
        db.execute("UPDATE events SET cause_id = NULL WHERE story_id = ? AND cause_id = ?", (story_id, event_id))
    db.commit()
    return ("", 204) if cur.rowcount else (jsonify(error="Không tìm thấy sự kiện."), 404)


EXPORT_VERSION = 1


@app.get("/api/stories/<int:story_id>/export")
def export_story(story_id):
    db = get_db()
    story = db.execute("SELECT title, system_prompt, summary, scene_json FROM stories WHERE id = ?", (story_id,)).fetchone()
    if not story:
        return jsonify(error="Không tìm thấy truyện."), 404
    q = lambda sql: [dict(r) for r in db.execute(sql, (story_id,))]
    data = {
        "version": EXPORT_VERSION, "title": story["title"], "system_prompt": story["system_prompt"],
        "summary": story["summary"], "scene": json.loads(story["scene_json"]),
        "messages": q("SELECT role, content, tokens_in, tokens_out FROM messages WHERE story_id = ? ORDER BY id"),
        "characters": [
            {"name": r["name"], "traits": r["traits"], "stats": json.loads(r["stats_json"]), "last_turn": r["last_turn"]}
            for r in db.execute(
                "SELECT name, traits, stats_json, last_turn FROM characters WHERE story_id = ? ORDER BY id", (story_id,)
            )
        ],
        "events": [
            {**r, "char_keys": json.loads(r["char_keys"])}
            for r in q("SELECT id, cause_id, turn, text, importance, location, char_keys, summarized FROM events WHERE story_id = ? ORDER BY id")
        ],
    }
    filename = quote(f"{story['title']}.json")
    return Response(
        json.dumps(data, ensure_ascii=False, indent=1), mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@app.post("/api/stories/import")
def import_story():
    """Nhập truyện từ file xuất ra. Mục sai định dạng bị bỏ qua; luôn tạo truyện mới, không ghi đè truyện cũ."""
    data = _json_body()
    if data.get("version") != EXPORT_VERSION or not isinstance(data.get("title"), str) or not data["title"].strip():
        return jsonify(error="File không phải truyện xuất từ web này (thiếu version/title)."), 400
    db = get_db()
    scene = data["scene"] if isinstance(data.get("scene"), dict) else {}
    str_or = lambda v: v if isinstance(v, str) else ""
    sid = db.execute(
        "INSERT INTO stories (title, system_prompt, summary, scene_json) VALUES (?, ?, ?, ?)",
        (data["title"].strip(), str_or(data.get("system_prompt")), str_or(data.get("summary")), _dumps(scene)),
    ).lastrowid
    tok = lambda v: v if type(v) is int else None
    for m in _as_list(data.get("messages")):
        if isinstance(m, dict) and m.get("role") in ("user", "model") and isinstance(m.get("content"), str):
            db.execute(
                "INSERT INTO messages (story_id, role, content, tokens_in, tokens_out) VALUES (?, ?, ?, ?, ?)",
                (sid, m["role"], m["content"], tok(m.get("tokens_in")), tok(m.get("tokens_out"))),
            )
    for c in _as_list(data.get("characters")):
        name = unicodedata.normalize("NFC", c["name"].strip()) if isinstance(c, dict) and isinstance(c.get("name"), str) else ""
        if name:
            db.execute(
                "INSERT OR IGNORE INTO characters (story_id, name, name_key, traits, stats_json, last_turn) VALUES (?, ?, ?, ?, ?, ?)",
                (sid, name, _name_key(name), str_or(c.get("traits")), _dumps(_clean_stats(c.get("stats"))),
                 c["last_turn"] if type(c.get("last_turn")) is int else 0),
            )
    new_ids, causes = {}, []
    for e in _as_list(data.get("events")):
        if isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"].strip():
            cur = db.execute(
                "INSERT INTO events (story_id, turn, text, importance, location, char_keys, summarized) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, e["turn"] if type(e.get("turn")) is int and e["turn"] >= 0 else 0, e["text"].strip(),
                 _importance(e.get("importance")), str_or(e.get("location")),
                 _dumps([k for k in _as_list(e.get("char_keys")) if isinstance(k, str)]), 1 if e.get("summarized") else 0),
            )
            if type(e.get("id")) is int:
                new_ids[e["id"]] = cur.lastrowid
            if type(e.get("cause_id")) is int:
                causes.append((e["cause_id"], cur.lastrowid))
    db.executemany("UPDATE events SET cause_id = ? WHERE id = ?",
                   [(new_ids[old], new) for old, new in causes if old in new_ids])
    db.commit()
    return jsonify(id=sid, title=data["title"].strip()), 201


if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000, debug=True)
