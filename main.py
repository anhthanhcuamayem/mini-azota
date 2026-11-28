from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import asyncio
import hmac
import io
import json
import os
import random
import re
import subprocess
import tempfile
import threading
import time
import uuid

import requests

from app import school_store as store
from app import supabase_store as db
from app import supabase_auth as auth
from app.school_api import router as school_router

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")

app = FastAPI()
app.include_router(school_router)

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
  <defs>
    <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ff4500"/>
      <stop offset="100%" stop-color="#ff8c00"/>
    </linearGradient>
  </defs>
  <circle cx="50" cy="50" r="48" fill="url(#g)"/>
  <text x="50" y="68" font-size="50" text-anchor="middle" fill="#ffffff" font-family="system-ui, sans-serif">🔥</text>
</svg>"""

@app.get("/favicon.ico", include_in_schema=False)
async def get_favicon():
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")

@app.get("/style.css")
async def get_style():
    style_path = os.path.join(STATIC_DIR, "style.css")
    if os.path.exists(style_path):
        return FileResponse(style_path, media_type="text/css")
    return HTMLResponse("", status_code=404)

EXAM_DURATION_MINUTES = 60
EXAM_QUESTION_COUNT = 40
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MIN_SOURCE_CHARS = 200
MAX_SOURCE_CHARS = 120000


def load_env(path=None):
    """Đọc file .env đơn giản (không ghi đè biến môi trường đã có)."""
    env_path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


load_env()
# supabase_store đọc biến môi trường lúc module được import trước đó. Nạp lại
# cấu hình sau khi đọc .env để server dùng đúng Supabase URL và secret key.
db.configure(
    os.environ.get("SUPABASE_URL", ""),
    os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    or os.environ.get("SUPABASE_SECRET_KEY", "").strip()
    or os.environ.get("SUPABASE_KEY", "").strip(),
)
auth.configure(
    os.environ.get("SUPABASE_URL", ""),
    os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    or os.environ.get("SUPABASE_SECRET_KEY", "").strip()
    or os.environ.get("SUPABASE_KEY", "").strip(),
    os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
    or os.environ.get("SUPABASE_ANON_KEY", "").strip(),
)
AI_BASE_URL = os.environ.get("AI_BASE_URL", "").strip()
AI_API_KEY = os.environ.get("AI_API_KEY", "").strip()
AI_MODEL = os.environ.get("AI_MODEL", "llama-3.3-70b-versatile").strip()
ADMIN_KEY = os.environ.get("ADMIN_KEY", "").strip()
RATE_LIMIT_AI_PER_MIN = int(os.environ.get("RATE_LIMIT_AI_PER_MIN", "30") or "30")

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS = defaultdict(list)


def check_rate_limit(request: Request, bucket: str, max_calls: int = RATE_LIMIT_AI_PER_MIN, window_sec: int = 60):
    """Giới hạn tần suất gọi các route tốn tài nguyên theo IP."""
    if max_calls <= 0:
        return None
    ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
        request.client.host if request.client else "unknown"
    )
    key = f"{bucket}:{ip}"
    now = time.monotonic()
    with _RATE_LOCK:
        hits = [t for t in _RATE_BUCKETS[key] if now - t < window_sec]
        if len(hits) >= max_calls:
            _RATE_BUCKETS[key] = hits
            return JSONResponse(
                status_code=429,
                content={"error": "Thao tác quá nhanh. Vui lòng thử lại sau ít phút."},
            )
        hits.append(now)
        _RATE_BUCKETS[key] = hits
    return None

def chat_completions_url(base_url):
    url = (base_url or "").strip().rstrip("/")
    return url if url.endswith("/chat/completions") else url + "/chat/completions"

def get_vn_time():
    vn_tz = timezone(timedelta(hours=7))
    return datetime.now(vn_tz).strftime("%H:%M:%S %d/%m/%Y")

def get_current_utc():
    return datetime.now(timezone.utc)

def format_duration(seconds):
    if seconds < 0:
        seconds = 0
    mins = seconds // 60
    secs = seconds % 60
    return f"{mins:02d}:{secs:02d}"

def save_session(session_id, name, start_time, shuffled_questions=None, quiz_id=None):
    """Lưu phiên làm bài (ẩn danh) vào Supabase."""
    store.save_exam_session(session_id, name, start_time, shuffled_questions or [],
                            None, None, quiz_id=quiz_id)


def get_session(session_id):
    return store.get_exam_session(session_id)


def delete_session(session_id):
    store.delete_exam_session(session_id)


def cleanup_old_sessions(max_age_hours=2):
    store.cleanup_old_sessions(max_age_hours)


def save_submission(entry):
    store.save_attempt(entry)


def to_vn_display(iso):
    """Đổi ISO UTC sang chuỗi giờ Việt Nam để hiển thị."""
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=7))).strftime("%H:%M:%S %d/%m/%Y")
    except (ValueError, TypeError):
        return iso or ""


# ---------------- Kho bộ đề (sinh bằng AI từ tài liệu) ----------------
class AIError(Exception):
    """Lỗi khi gọi AI sinh đề."""


def _run_is_marked(run):
    """Nhận diện run được tô đậm, highlight hoặc tô màu (dấu hiệu đáp án trong Word)."""
    if run.bold:
        return True
    try:
        if run.font.highlight_color is not None:
            return True
        rgb = run.font.color.rgb if run.font.color else None
        if rgb is not None and str(rgb).upper() not in ("000000", "FFFFFF", "AUTO"):
            return True
    except Exception:
        pass
    return False


def _docx_paragraph_text(paragraph):
    """Trích văn bản từ đoạn Word, giữ dấu gạch chân <u>...</u> và ký hiệu đậm/màu **...**."""
    runs = getattr(paragraph, "runs", None) or []
    if not runs:
        return paragraph.text or ""
    segments = []
    for r in runs:
        txt = r.text or ""
        if not txt:
            continue
        is_u = bool(r.underline) and bool(txt.strip())
        is_m = _run_is_marked(r) and bool(txt.strip())
        if segments and segments[-1][1] == is_u and segments[-1][2] == is_m:
            segments[-1][0] += txt
        else:
            segments.append([txt, is_u, is_m])
    out = []
    for txt, is_u, is_m in segments:
        chunk = f"<u>{txt}</u>" if is_u else txt
        if is_m:
            chunk = f"**{chunk}**"
        out.append(chunk)
    return "".join(out)


def extract_text(filename, data):
    """Trích văn bản từ .txt/.md/.docx/.doc/.pdf (giữ dấu hiệu định dạng Word)."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in (".txt", ".md"):
        return data.decode("utf-8", errors="replace")
    if ext in (".docx", ".doc"):
        try:
            from docx import Document
        except ImportError:
            raise ValueError("Thiếu thư viện python-docx. Chạy: pip install python-docx")
        try:
            docx_data = data
            if ext == ".doc":
                # python-docx không đọc định dạng .doc nhị phân cũ; dùng LibreOffice có sẵn trên server.
                with tempfile.TemporaryDirectory() as temp_dir:
                    input_path = os.path.join(temp_dir, "source.doc")
                    with open(input_path, "wb") as f:
                        f.write(data)
                    try:
                        subprocess.run(
                            ["libreoffice", "-env:UserInstallation=file://" + temp_dir + "/lo-profile",
                             "--headless", "--convert-to", "docx", "--outdir", temp_dir, input_path],
                            check=True, capture_output=True, timeout=45,
                        )
                    except (OSError, subprocess.SubprocessError) as e:
                        raise ValueError("Không chuyển đổi được file .doc. Hãy lưu file thành .docx rồi tải lại.") from e
                    converted_path = os.path.join(temp_dir, "source.docx")
                    if not os.path.exists(converted_path):
                        raise ValueError("Không chuyển đổi được file .doc. Hãy lưu file thành .docx rồi tải lại.")
                    with open(converted_path, "rb") as f:
                        docx_data = f.read()
            doc = Document(io.BytesIO(docx_data))
        except Exception as e:
            if isinstance(e, ValueError):
                raise
            raise ValueError("Không đọc được file Word (file có thể bị hỏng hoặc không đúng định dạng .docx).") from e
        parts = []
        for p in doc.paragraphs:
            line = _docx_paragraph_text(p)
            if line and line.strip():
                parts.append(line.strip())
        for table in doc.tables:
            for row in table.rows:
                cells = []
                for c in row.cells:
                    cell_text = "\n".join(
                        _docx_paragraph_text(p).strip() for p in c.paragraphs if p.text and p.text.strip()
                    ).strip()
                    if cell_text:
                        cells.append(cell_text)
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ValueError("Thiếu thư viện pypdf. Chạy: pip install pypdf")
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception:
            raise ValueError("Không đọc được file PDF (file có thể bị hỏng hoặc là ảnh scan).")
        pdf_text = "\n".join((page.extract_text() or "") for page in reader.pages)
        if len(re.sub(r"\s+", "", pdf_text)) < 50:
            raise ValueError("File PDF không có lớp văn bản (có thể là file ảnh scan). Hãy chuyển sang file Word (.docx) hoặc PDF có văn bản.")
        return pdf_text
    raise ValueError("Định dạng không hỗ trợ. Chỉ nhận file .pdf, .doc, .docx, .txt, .md")


def ai_chat(user_prompt, temperature=0.3, max_tokens=8192):
    if not AI_BASE_URL or not AI_API_KEY:
        raise AIError("Chưa cấu hình AI: điền AI_BASE_URL và AI_API_KEY vào file .env rồi khởi động lại server.")
    url = chat_completions_url(AI_BASE_URL)
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": "Bạn là trợ lý ra đề trắc nghiệm. Luôn trả về JSON hợp lệ theo đúng yêu cầu."},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"},
            timeout=(15, 300),
        )
    except requests.RequestException as e:
        raise AIError(f"Không kết nối được AI API ({url}): {e}")
    if resp.status_code != 200:
        if "<html" in resp.text[:500].lower() or "<!doctype html" in resp.text[:500].lower():
            raise AIError(f"AI API trả về HTTP {resp.status_code} (dịch vụ trung gian trả trang lỗi). Hãy thử lại sau ít phút.")
        raise AIError(f"AI API trả về HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        return resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise AIError("Phản hồi của AI không đúng định dạng chat/completions.")


def extract_json_array(content):
    if not content or not content.strip():
        raise AIError("AI trả về nội dung rỗng.")
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1 or end < start:
        raise AIError("Không tìm thấy mảng JSON trong phản hồi của AI.")
    try:
        items = json.loads(text[start:end + 1])
    except ValueError as e:
        raise AIError(f"JSON từ AI không hợp lệ: {e}")
    if not isinstance(items, list):
        raise AIError("Phản hồi của AI không phải là mảng câu hỏi.")
    return items


def _clean_markdown_marks(s):
    return str(s or "").replace("**", "").strip()


def _strip_option_prefix(opt):
    cleaned = _clean_markdown_marks(opt)
    stripped = re.sub(r"^(?:[A-Da-d]\s*[.):]\s+|[A-Da-d]\s+-\s+)", "", cleaned).strip()
    return stripped or cleaned


def _norm_choice_text(s):
    return re.sub(r"\s+", " ", _strip_option_prefix(s)).rstrip(".").lower()


def normalize_questions(items):
    """Chuẩn hóa + lọc câu hỏi không hợp lệ từ AI."""
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = _clean_markdown_marks(item.get("text") or item.get("question") or "")
        options = item.get("options") or item.get("choices") or []
        if not isinstance(options, list):
            continue
        options = [_strip_option_prefix(o) for o in options][:4]
        if not text or len(options) != 4 or any(not o for o in options):
            continue
        raw_answer = _clean_markdown_marks(item.get("answer") or item.get("correct") or "")
        answer = raw_answer.upper()
        letter_match = re.fullmatch(r"([A-D])(?:[.):\s].*)?", answer)
        if answer in {"A", "B", "C", "D"}:
            correct = options[ord(answer) - ord("A")]
        elif letter_match and len(raw_answer) <= 3:
            correct = options[ord(letter_match.group(1)) - ord("A")]
        else:
            # AI có thể trả đáp án dạng văn bản -> khớp đúng chữ, không phân biệt hoa/thường hoặc khoảng trắng dư
            cleaned_ans = _strip_option_prefix(raw_answer)
            correct = next((o for o in options if o == raw_answer or o == cleaned_ans), "")
            if not correct:
                correct = next((o for o in options if o.lower() == cleaned_ans.lower()), "")
            if not correct:
                norm_ans = _norm_choice_text(raw_answer)
                correct = next((o for o in options if _norm_choice_text(o) == norm_ans), "")
        if not correct:
            continue
        explanation = _clean_markdown_marks(item.get("explanation") or item.get("explain") or "")
        out.append({
            "text": text,
            "imageUrl": "",
            "options": options,
            "correctText": correct,
            "explanation": explanation,
        })
    return out


def _looks_like_existing_exam(text):
    """Phát hiện tài liệu là đề thi đã có sẵn câu hỏi & phương án A/B/C/D."""
    plain = _clean_markdown_marks(text)
    q_markers = len(re.findall(r"(?im)(?:^|\n)\s*(?:câu|question|bài)\s+\d+\b", plain))
    num_markers = len(re.findall(r"(?m)^\s*\d{1,3}[.)]\s+\S+", plain))
    opt_markers = len(re.findall(r"(?m)(?:^|\s)[A-D][.)]\s+\S+", plain))
    return ((q_markers >= 2 or num_markers >= 3) and opt_markers >= 4) or opt_markers >= 8


def _slice_source_for_prompt(source, max_chars=MAX_SOURCE_CHARS):
    text = (source or "").strip()
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.8)
    tail_len = max_chars - head_len - 40
    return text[:head_len] + "\n...[nội dung giữa đã rút gọn]...\n" + text[-tail_len:]


def build_prompt(source, needed, round_no, existing_questions=None, is_exam=False):
    existing_block = ""
    if existing_questions:
        titles = "\n".join(f"- {q[:120]}" for q in existing_questions[-40:])
        existing_block = (
            "\nDANH SÁCH CÂU HỎI ĐÃ CÓ (KHÔNG lặp lại hoặc trích xuất lại các câu này):\n"
            f"{titles}\n"
        )
    schema = (
        "[{\"text\": \"Nội dung câu hỏi\", "
        "\"options\": [\"Phương án 1\", \"Phương án 2\", \"Phương án 3\", \"Phương án 4\"], "
        "\"answer\": \"A\", "
        "\"explanation\": \"Giải thích ngắn gọn 1-2 câu vì sao đáp án đúng\"}]"
    )
    if is_exam:
        target_rule = (
            f"Hãy trích xuất TỐI ĐA (hoặc viết đúng {needed} câu nếu đủ) các câu hỏi trắc nghiệm "
            "CÓ SẴN trong đề thi dưới đây, giữ nguyên nội dung câu hỏi và 4 phương án gốc."
        )
        return (
            f"Bạn là trợ lý số hóa đề thi. Tài liệu dưới đây LÀ MỘT ĐỀ THI CÓ SẴN.\n{target_rule}\n"
            "Yêu cầu bắt buộc:\n"
            "- KHÔNG hỏi về tiêu đề, bố cục hay 'phương án nào nằm ở chữ cái nào trong file'. "
            "Phải giữ đúng câu hỏi kiến thức gốc của đề (kể cả chỗ trống `____` và thẻ `<u>...</u>` gạch chân chữ trong từ phát âm).\n"
            "- Giữ nguyên ngôn ngữ gốc của đề (đề Tiếng Anh giữ Tiếng Anh, đề Tiếng Việt giữ Tiếng Việt).\n"
            "- Nếu trong file có dấu `**...**` (in đậm/màu/highlight) hoặc `<u>...</u>` bọc cả một phương án (trong khi các phương án khác không có), hoặc có bảng đáp án ở cuối file, đó là ĐÁP ÁN ĐÚNG của giáo viên -> hãy dùng đúng đáp án đó. Nếu không có đánh dấu sẵn, hãy tự giải chính xác.\n"
            "- KHÔNG đưa tiền tố `A.`, `B.`, `C.`, `D.` hay ký hiệu `**` vào các phần tử của mảng `options`.\n"
            f"- Lần xử lý thứ {round_no}: bỏ qua các câu đã trích xuất ở danh sách bên dưới.\n"
            f"{existing_block}"
            "- Trả về DUY NHẤT một mảng JSON, không markdown, dạng:\n"
            f"{schema}\n"
            "Trong đó \"answer\" là chữ cái A/B/C/D chỉ vị trí phương án đúng trong mảng `options`.\n\n"
            f"ĐỀ THI GỐC:\n{source}"
        )
    return (
        f"Bạn là giáo viên ra đề. Dựa CHỈ vào tài liệu dưới đây, viết đúng {needed} câu hỏi "
        "trắc nghiệm, mỗi câu có 4 phương án và đúng 1 đáp án đúng.\n"
        "Yêu cầu bắt buộc:\n"
        f"- Lần sinh thứ {round_no}: tuyệt đối không trùng lặp với danh sách câu hỏi đã có.\n"
        "- Giữ đúng ngôn ngữ chính của tài liệu (tài liệu Tiếng Anh thì viết câu hỏi & đáp án bằng Tiếng Anh; tài liệu Tiếng Việt viết bằng Tiếng Việt).\n"
        "- KHÔNG đưa tiền tố `A.`, `B.`, `C.`, `D.` vào các phần tử của mảng `options` (chỉ ghi nội dung phương án).\n"
        "- Phủ đều nội dung tài liệu, không bịa thông tin ngoài tài liệu.\n"
        f"{existing_block}"
        "- Trả về DUY NHẤT một mảng JSON, không markdown, không ký tự ngoài JSON, dạng:\n"
        f"{schema}\n"
        "Trong đó \"answer\" là chữ cái A/B/C/D chỉ phương án đúng.\n\n"
        f"TÀI LIỆU:\n{source}"
    )


def _parse_structured_mcqs(text):
    """Tách nhanh câu hỏi trắc nghiệm chuẩn (Câu X: ... A. ... B. ... C. ... D. ...) từ văn bản."""
    if not text:
        return []
    blocks = re.split(r"(?im)(?:^|\n)\s*(?:câu|question)\s+\d+[^:\n.]*[:.]\s*", text)
    parsed, seen = [], set()
    opt_pat = re.compile(
        r"(?:^|\s)\*{0,2}A[.)]\s*(.+?)\s+\*{0,2}B[.)]\s*(.+?)\s+\*{0,2}C[.)]\s*(.+?)\s+\*{0,2}D[.)]\s*(.+?)"
        r"(?=\n\s*(?:Phần|Chương|Bài|Trang|Đáp án|Câu|Question)\b|\Z)",
        re.S,
    )
    for block in blocks[1:]:
        m = opt_pat.search(block)
        if not m:
            continue
        qtext = _clean_markdown_marks(re.sub(r"\s+", " ", block[:m.start()]).strip())
        raw_opts = [re.sub(r"\s+", " ", m.group(i)).strip() for i in range(1, 5)]
        marked_indices = [i for i, o in enumerate(raw_opts) if "**" in o]
        opts = [_strip_option_prefix(o) for o in raw_opts]
        if not qtext or any(not o for o in opts) or len(qtext) > 800 or any(len(o) > 400 for o in opts):
            continue
        key = qtext.lower()[:150]
        if key in seen:
            continue
        seen.add(key)
        marked_idx = marked_indices[0] if len(marked_indices) == 1 else None
        parsed.append({"text": qtext, "options": opts, "marked_idx": marked_idx})
    return parsed


def _sample_even(items, target):
    if len(items) <= target:
        return list(items)
    step = len(items) / target
    indices = sorted(random.sample(range(len(items)), target)) if target <= 40 else [int(i * step) for i in range(target)]
    return [items[i] for i in indices]


def _solve_parsed_mcqs(mcqs):
    """Dùng AI giải nhanh đáp án + giải thích cho danh sách câu hỏi đã tách sẵn."""
    results = [None] * len(mcqs)
    unsolved = []
    for idx, item in enumerate(mcqs):
        if item["marked_idx"] is not None:
            results[idx] = {
                "text": item["text"],
                "imageUrl": "",
                "options": item["options"],
                "correctText": item["options"][item["marked_idx"]],
                "explanation": "",
            }
        else:
            unsolved.append((idx, item))

    for start in range(0, len(unsolved), 20):
        chunk = unsolved[start:start + 20]
        lines = []
        for idx, item in chunk:
            opts_str = " | ".join(f"{'ABCD'[i]}: {opt}" for i, opt in enumerate(item["options"]))
            lines.append(f"[{idx}] {item['text']} || {opts_str}")
        prompt = (
            "Bạn là giáo viên chuyên môn. Hãy chọn đáp án đúng (A/B/C/D) và viết giải thích ngắn (1 câu) "
            "cho từng câu hỏi sau.\n"
            "Trả về DUY NHẤT một mảng JSON dạng:\n"
            "[{\"idx\": 0, \"answer\": \"A\", \"explanation\": \"Giải thích ngắn\"}]\n\n"
            + "\n".join(lines)
        )
        content = ai_chat(prompt, temperature=0.1, max_tokens=4096)
        arr = extract_json_array(content)
        by_idx = {}
        for row in arr:
            if isinstance(row, dict) and "idx" in row:
                try:
                    by_idx[int(row["idx"])] = row
                except (TypeError, ValueError):
                    pass
        if not by_idx:
            return None
        for idx, item in chunk:
            row = by_idx.get(idx)
            if not row:
                continue
            ans = str(row.get("answer") or "").strip().upper()
            m = re.match(r"([A-D])", ans)
            if not m:
                continue
            correct = item["options"][ord(m.group(1)) - ord("A")]
            results[idx] = {
                "text": item["text"],
                "imageUrl": "",
                "options": item["options"],
                "correctText": correct,
                "explanation": _clean_markdown_marks(row.get("explanation") or ""),
            }
    valid = [r for r in results if r is not None]
    return valid if len(valid) >= max(1, int(len(mcqs) * 0.7)) else None


def generate_questions(source_text, count=None):
    """Trích xuất đề có sẵn hoặc gọi AI sinh đủ `count` câu hợp lệ."""
    raw_source = (source_text or "").strip()
    if not raw_source:
        raise AIError("Tài liệu rỗng, không thể sinh đề.")

    # Đường nhanh: file đã là đề trắc nghiệm chuẩn (như ngân hàng 100+ câu) -> tách local + chỉ nhờ AI giải đáp án
    parsed_mcqs = _parse_structured_mcqs(raw_source)
    if len(parsed_mcqs) >= 5:
        target_n = count if (count and count > 0) else (
            EXAM_QUESTION_COUNT if len(parsed_mcqs) > EXAM_QUESTION_COUNT else len(parsed_mcqs)
        )
        selected = _sample_even(parsed_mcqs, min(target_n, len(parsed_mcqs)))
        try:
            solved = _solve_parsed_mcqs(selected)
            if solved:
                return solved
        except AIError:
            pass

    source = _slice_source_for_prompt(raw_source)
    is_exam = _looks_like_existing_exam(source)
    auto_extract = is_exam and (count is None or count <= 0)
    target = None if auto_extract else (count if (count and count > 0) else EXAM_QUESTION_COUNT)
    collected, seen = [], set()
    last_error = ""
    max_rounds = 2 if auto_extract else 8
    for attempt in range(1, max_rounds + 1):
        if target is not None:
            remaining = target - len(collected)
            if remaining <= 0:
                break
            needed = min(20, remaining)
        else:
            needed = 40
        try:
            content = ai_chat(
                build_prompt(
                    source,
                    needed,
                    attempt,
                    existing_questions=[q["text"] for q in collected],
                    is_exam=is_exam,
                )
            )
            raw = extract_json_array(content)
        except AIError as e:
            last_error = str(e)
            continue
        added_this_round = 0
        for question in normalize_questions(raw):
            key = question["text"].lower()[:150]
            if key in seen:
                continue
            seen.add(key)
            collected.append(question)
            added_this_round += 1
            if target is not None and len(collected) >= target:
                break
        if auto_extract and added_this_round == 0:
            break
    if auto_extract:
        if not collected:
            detail = f" ({last_error})" if last_error else ""
            raise AIError(f"Không trích xuất được câu hỏi hợp lệ nào từ đề thi.{detail}")
        return collected
    if len(collected) < target:
        detail = f" ({last_error})" if last_error else ""
        raise AIError(f"AI chỉ sinh được {len(collected)}/{target} câu hợp lệ.{detail}")
    return collected[:target]

@app.get("/", response_class=HTMLResponse)
async def get_home():
    with open(os.path.join(TEMPLATES_DIR, "index.html"), "r", encoding="utf-8") as f:
        return f.read()

def _public_quiz(quiz, include_settings=False):
    cfg = store.normalize_quiz_settings(quiz.get("settings"))
    bank_count = len(quiz.get("questions") or [])
    if quiz.get("mode") == "random":
        q_count = cfg["draw_count"] if cfg["draw_count"] > 0 else 0
    else:
        q_count = min(cfg["draw_count"], bank_count) if cfg["draw_count"] > 0 else bank_count
    out = {
        "id": quiz.get("id"),
        "title": quiz.get("title"),
        "subject": quiz.get("subject"),
        "mode": quiz.get("mode"),
        "question_count": q_count,
        "bank_count": bank_count,
        "draw_count": cfg["draw_count"],
        "duration_minutes": cfg["duration_minutes"],
        "shuffle_questions": cfg["shuffle_questions"],
        "shuffle_options": cfg["shuffle_options"],
        "allow_review": cfg["allow_review"],
        "show_leaderboard": cfg["show_leaderboard"],
        "is_active": cfg["is_active"],
        "created_at": quiz.get("created_at"),
    }
    if include_settings:
        out["settings"] = cfg
    return out


@app.get("/quizzes")
async def list_quiz_sets():
    """Danh sách các bộ đề đang mở để học sinh chọn làm (không kèm đáp án)."""
    try:
        quizzes = store.list_quizzes(columns="id,title,subject,mode,questions,created_at")
    except db.SupabaseError as e:
        return JSONResponse(status_code=503, content={"error": str(e)})
    return {
        "quizzes": [
            _public_quiz(q)
            for q in quizzes
            if store.normalize_quiz_settings(q.get("settings"))["is_active"]
        ]
    }


@app.get("/quizzes/{quiz_id}/questions")
async def quiz_questions(quiz_id: str):
    quiz = store.get_quiz(quiz_id)
    if not quiz:
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy bộ đề."})
    cfg = store.normalize_quiz_settings(quiz.get("settings"))
    if not cfg["is_active"]:
        return JSONResponse(status_code=403, content={"error": "Bộ đề này hiện đang tạm đóng."})
    if quiz.get("mode") == "random":
        return JSONResponse(status_code=503, content={"error": "Bộ đề này sinh ngẫu nhiên theo từng lượt thi."})
    questions = quiz.get("questions") or []
    if not questions:
        return JSONResponse(status_code=503, content={"error": "Bộ đề chưa có câu hỏi."})
    # Never expose answer keys through the public question endpoint.
    return [{k: v for k, v in q.items() if k != "correctText"} for q in questions]

@app.post("/start")
async def start_exam(request: Request):
    try:
        data = await request.json()
        name = (data.get("name") or "").strip()
        # Khi đã đăng nhập, tên bài làm luôn lấy từ tài khoản. Không tin tên
        # gửi từ trình duyệt để tránh việc đổi tên người nộp bài.
        account = store.user_from_token(request.cookies.get("sid"))
        if account and account.get("name"):
            name = account["name"].strip()
        quiz_id = (data.get("quiz_id") or "").strip()
        if not name:
            return JSONResponse(status_code=400, content={"error": "Vui lòng nhập họ tên thí sinh!"})
        max_name_len = 60 if account else 50
        if len(name) > max_name_len:
            return JSONResponse(status_code=400, content={"error": f"Tên không được quá {max_name_len} ký tự!"})
        if not quiz_id:
            return JSONResponse(status_code=400, content={"error": "Vui lòng chọn bộ đề trước khi bắt đầu!"})
        quiz = store.get_quiz(quiz_id)
        if not quiz:
            return JSONResponse(status_code=404, content={"error": "Bộ đề không tồn tại hoặc đã bị xóa."})
        cfg = store.normalize_quiz_settings(quiz.get("settings"))
        if not cfg["is_active"]:
            return JSONResponse(status_code=403, content={"error": "Bộ đề này hiện đang tạm đóng bởi quản trị viên."})
        # The server owns the answer key and creates the exam order. Never trust
        # question content or correct answers supplied by the browser.
        if quiz.get("mode") == "random":
            limited = check_rate_limit(request, "ai")
            if limited:
                return limited
            req_count = cfg["draw_count"] if cfg["draw_count"] > 0 else None
            try:
                questions = await asyncio.to_thread(generate_questions, quiz.get("source_text") or "", req_count)
            except AIError as e:
                return JSONResponse(status_code=502, content={"error": str(e)})
        else:
            bank = quiz.get("questions") or []
            if not bank:
                return JSONResponse(status_code=503, content={"error": "Bộ đề chưa sẵn sàng (chưa có câu hỏi). Vào /admin để sinh đề."})
            draw_n = min(cfg["draw_count"], len(bank)) if cfg["draw_count"] > 0 else len(bank)
            if draw_n < len(bank):
                indices = random.sample(range(len(bank)), draw_n)
                if not cfg["shuffle_questions"]:
                    indices.sort()
                questions = [bank[i] for i in indices]
            else:
                questions = list(bank)
                if cfg["shuffle_questions"]:
                    random.shuffle(questions)
        # Tạo bản sao để không làm thay đổi kho bộ đề khi xáo trộn
        questions = [{**q, "options": list(q.get("options", []))} for q in questions]
        if cfg["shuffle_options"]:
            for question in questions:
                random.shuffle(question["options"])
        asyncio.create_task(asyncio.to_thread(cleanup_old_sessions))
        session_id = str(uuid.uuid4())
        start_time = get_current_utc()
        save_session(session_id, name, start_time, questions, quiz_id=quiz_id)
        return {
            "session_id": session_id,
            "start_time": start_time.isoformat(),
            "duration_minutes": cfg["duration_minutes"],
            "allow_review": cfg["allow_review"],
            "title": quiz.get("title"),
            "subject": quiz.get("subject"),
            "questions": [
                {key: value for key, value in question.items() if key != "correctText"}
                for question in questions
            ]
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

@app.post("/submit")
async def handle_submit(request: Request):
    try:
        data = await request.json()
        session_id = data.get("session_id")
        if not session_id:
            return JSONResponse(status_code=400, content={"error": "Không tìm thấy phiên làm bài!"})
        session = get_session(session_id)
        if not session:
            return JSONResponse(status_code=400, content={"error": "Phiên làm bài đã hết hạn hoặc không tồn tại!"})
        shuffled_questions = session.get("shuffled_questions") or []
        total = len(shuffled_questions)
        user_answers = data.get("answers", [])
        if not isinstance(user_answers, list) or total == 0 or len(user_answers) != total or any(
            answer is not None and not isinstance(answer, str) for answer in user_answers
        ):
            return JSONResponse(status_code=400, content={"error": "Dữ liệu câu trả lời không hợp lệ!"})
        # Tính điểm dựa trên thứ tự đã xáo trộn
        score = sum(1 for i, q in enumerate(shuffled_questions)
                    if q.get("correctText") and user_answers[i] == q.get("correctText"))
        skipped_count = sum(1 for a in user_answers if not a)
        wrong_count = max(0, total - score - skipped_count)
        quiz = store.get_quiz(session["quiz_id"]) if session.get("quiz_id") else None
        cfg = store.normalize_quiz_settings(quiz.get("settings") if quiz else None)
        duration_limit = cfg["duration_minutes"]
        start_time = datetime.fromisoformat(session["start_time"])
        now = get_current_utc()
        duration_sec = int((now - start_time).total_seconds())
        if duration_sec < 0 or duration_sec > duration_limit * 60 + 30:
            delete_session(session_id)
            return JSONResponse(status_code=400, content={"error": "Đã hết thời gian làm bài."})
        duration_fmt = format_duration(duration_sec)
        score_display = f"{score}/{total}"
        quiz_title = (quiz or {}).get("title") or ""
        save_submission({
            "id": uuid.uuid4().hex[:12],
            "source": "anonymous",
            "exam_id": None,
            "quiz_id": session.get("quiz_id"),
            "exam_title": quiz_title,
            "user_id": None,
            "user_name": session["name"],
            "score": score,
            "total": total,
            "duration_sec": duration_sec,
            "started_at": session["start_time"],
            "submitted_at": now.isoformat(),
            "answers": user_answers,
        })
        delete_session(session_id)
        allow_review = cfg["allow_review"]
        return {
            "score": score_display,
            "score_num": score,
            "message": "success",
            "name": session["name"],
            "total_questions": total,
            "correct_count": score,
            "wrong_count": wrong_count,
            "skipped_count": skipped_count,
            "allow_review": allow_review,
            "duration_formatted": duration_fmt,
            "duration_sec": duration_sec,
            "details": [
                {
                    "idx": i,
                    "text": shuffled_questions[i].get("text", ""),
                    "imageUrl": shuffled_questions[i].get("imageUrl", ""),
                    "options": shuffled_questions[i].get("options", []),
                    "userAnswer": user_answers[i],
                    "correctAnswer": shuffled_questions[i].get("correctText", ""),
                    "explanation": shuffled_questions[i].get("explanation", ""),
                    "isCorrect": (user_answers[i] == shuffled_questions[i].get("correctText", "")) if shuffled_questions[i].get("correctText", "") else False
                }
                for i in range(total)
            ] if allow_review else [],
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

# ---------------- Quản trị: tải tài liệu & sinh đề bằng AI ----------------
def admin_authorized(request: Request, admin_key: str) -> bool:
    if not ADMIN_KEY:
        return True
    provided = admin_key or request.headers.get("x-admin-key") or ""
    return bool(provided) and hmac.compare_digest(provided, ADMIN_KEY)


@app.get("/admin")
async def admin_page():
    admin_path = os.path.join(TEMPLATES_DIR, "admin.html")
    if not os.path.exists(admin_path):
        return HTMLResponse("Không tìm thấy admin.html", status_code=404)
    with open(admin_path, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/portal")
async def portal_page():
    portal_path = os.path.join(TEMPLATES_DIR, "portal.html")
    if not os.path.exists(portal_path):
        return HTMLResponse("Không tìm thấy portal.html", status_code=404)
    with open(portal_path, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/admin/status")
async def admin_status():
    try:
        quizzes = store.list_quizzes()
    except db.SupabaseError as e:
        return JSONResponse(status_code=503, content={"error": str(e)})
    return {
        "ai_configured": bool(AI_BASE_URL and AI_API_KEY),
        "ai_model": AI_MODEL,
        "admin_protected": bool(ADMIN_KEY),
        "quizzes": [{
            **_public_quiz(q, include_settings=True),
            "filename": q.get("filename"),
            "source_chars": len(q.get("source_text") or ""),
            "updated_at": q.get("updated_at"),
        } for q in quizzes],
    }


def _parse_int_opt(val, label, lo, hi):
    if val is None or val == "":
        return None, None
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None, f"{label} phải là số nguyên."
    if n < lo or n > hi:
        return None, f"{label} phải từ {lo} đến {hi}."
    return n, None


@app.post("/admin/upload")
async def admin_upload(request: Request, file: UploadFile = File(...),
                       title: str = Form(""), subject: str = Form(""),
                       mode: str = Form("shared"), question_count: int = Form(0),
                       draw_count: int = Form(0), duration_minutes: int = Form(60),
                       shuffle_questions: bool = Form(True), shuffle_options: bool = Form(True),
                       allow_review: bool = Form(True), show_leaderboard: bool = Form(True),
                       is_active: bool = Form(True), admin_key: str = Form("")):
    if not admin_authorized(request, admin_key):
        return JSONResponse(status_code=403, content={"error": "Sai admin key."})
    limited = check_rate_limit(request, "ai")
    if limited:
        return limited
    if mode not in ("shared", "random"):
        return JSONResponse(status_code=400, content={"error": "Mode không hợp lệ (chọn shared hoặc random)."})
    if question_count < 0 or question_count > 200:
        return JSONResponse(status_code=400, content={"error": "Số câu hỏi ngân hàng phải từ 0 (tự động) đến 200."})
    if draw_count < 0 or draw_count > 200:
        return JSONResponse(status_code=400, content={"error": "Số câu mỗi lượt thi phải từ 0 (tất cả) đến 200."})
    if duration_minutes < 1 or duration_minutes > 300:
        return JSONResponse(status_code=400, content={"error": "Thời gian làm bài phải từ 1 đến 300 phút."})
    data = await file.read()
    if not data:
        return JSONResponse(status_code=400, content={"error": "File rỗng."})
    if len(data) > MAX_UPLOAD_BYTES:
        return JSONResponse(status_code=413, content={"error": "File quá lớn (tối đa 5MB)."})
    try:
        text = extract_text(file.filename or "", data)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    if len(text.strip()) < MIN_SOURCE_CHARS:
        return JSONResponse(status_code=400, content={"error": "Không trích được nội dung đủ dài từ tài liệu (cần ít nhất 200 ký tự)."})

    settings = store.normalize_quiz_settings({
        "draw_count": draw_count,
        "duration_minutes": duration_minutes,
        "shuffle_questions": shuffle_questions,
        "shuffle_options": shuffle_options,
        "allow_review": allow_review,
        "show_leaderboard": show_leaderboard,
        "is_active": is_active,
    })
    quiz_title = (title or "").strip() or os.path.splitext(file.filename or "Bộ đề")[0]
    questions = []
    if mode == "shared":
        req_count = question_count if question_count > 0 else None
        try:
            questions = await asyncio.to_thread(generate_questions, text, req_count)
        except AIError as e:
            # vẫn lưu tài liệu để sinh lại sau
            quiz, _ = store.create_quiz(quiz_title, subject, mode, [], text, file.filename, settings=settings)
            return JSONResponse(status_code=502, content={"error": str(e),
                                "quiz_id": (quiz or {}).get("id")})
    quiz, error = store.create_quiz(quiz_title, subject, mode, questions, text, file.filename, settings=settings)
    if error:
        return JSONResponse(status_code=400, content={"error": error})
    return {
        "message": "success",
        "quiz_id": quiz["id"],
        "title": quiz["title"],
        "subject": quiz["subject"],
        "mode": mode,
        "filename": file.filename,
        "questions": len(questions),
        "bank_count": len(questions),
        "question_count": _public_quiz(quiz)["question_count"],
        "settings": quiz["settings"],
        "source_chars": len(text),
    }


@app.post("/admin/generate")
async def admin_generate(request: Request, quiz_id: str = Form(""),
                         question_count: int = Form(0), admin_key: str = Form("")):
    if not admin_authorized(request, admin_key):
        return JSONResponse(status_code=403, content={"error": "Sai admin key."})
    limited = check_rate_limit(request, "ai")
    if limited:
        return limited
    if question_count < 0 or question_count > 200:
        return JSONResponse(status_code=400, content={"error": "Số câu hỏi phải từ 0 (tự động) đến 200."})
    quiz = store.get_quiz(quiz_id.strip())
    if not quiz:
        return JSONResponse(status_code=404, content={"error": "Không tìm thấy bộ đề."})
    source_text = (quiz.get("source_text") or "").strip()
    if not source_text:
        return JSONResponse(status_code=400, content={"error": "Bộ đề này không có tài liệu nguồn để sinh lại."})
    req_count = question_count if question_count > 0 else None
    try:
        questions = await asyncio.to_thread(generate_questions, source_text, req_count)
    except AIError as e:
        return JSONResponse(status_code=502, content={"error": str(e)})
    quiz, error = store.update_quiz(quiz["id"], mode="shared", questions=questions)
    if error:
        return JSONResponse(status_code=400, content={"error": error})
    pub = _public_quiz(quiz, include_settings=True)
    return {
        "message": "success",
        "quiz_id": quiz["id"],
        "questions": len(questions),
        "bank_count": len(questions),
        "quiz": pub,
    }


@app.patch("/admin/quizzes/{quiz_id}")
async def admin_update_quiz(request: Request, quiz_id: str, admin_key: str = ""):
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": "JSON không hợp lệ."})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=400, content={"error": "Dữ liệu không hợp lệ."})
    else:
        form = await request.form()
        payload = dict(form)

    provided_key = admin_key or str(payload.get("admin_key") or "")
    if not admin_authorized(request, provided_key):
        return JSONResponse(status_code=403, content={"error": "Sai admin key."})

    fields = {}
    if "title" in payload:
        t = str(payload.get("title") or "").strip()
        if t:
            fields["title"] = t
        elif "application/json" in ctype:
            return JSONResponse(status_code=400, content={"error": "Tên bộ đề không được rỗng."})
    if "subject" in payload:
        subj = str(payload.get("subject") or "").strip()
        if subj or "application/json" in ctype or "draw_count" in payload or "duration_minutes" in payload:
            fields["subject"] = subj
    if "mode" in payload and str(payload.get("mode") or "").strip():
        m = str(payload["mode"]).strip()
        if m not in ("shared", "random"):
            return JSONResponse(status_code=400, content={"error": "Chế độ đề phải là shared hoặc random."})
        fields["mode"] = m

    settings_src = dict(payload.get("settings")) if isinstance(payload.get("settings"), dict) else {}
    for k in ("draw_count", "duration_minutes", "shuffle_questions", "shuffle_options",
              "allow_review", "show_leaderboard", "is_active"):
        if k in payload:
            settings_src[k] = payload[k]

    if settings_src:
        if "draw_count" in settings_src:
            n, err = _parse_int_opt(settings_src["draw_count"], "Số câu mỗi lượt thi", 0, 200)
            if err:
                return JSONResponse(status_code=400, content={"error": err})
            settings_src["draw_count"] = n if n is not None else 0
        if "duration_minutes" in settings_src:
            n, err = _parse_int_opt(settings_src["duration_minutes"], "Thời gian làm bài", 1, 300)
            if err:
                return JSONResponse(status_code=400, content={"error": err})
            settings_src["duration_minutes"] = n if n is not None else 60
        fields["settings"] = settings_src

    quiz, error = store.update_quiz(quiz_id, **fields)
    if error:
        status = 404 if "Không tìm thấy" in error else 400
        return JSONResponse(status_code=status, content={"error": error})
    return {"message": "success", "quiz": _public_quiz(quiz, include_settings=True)}


@app.delete("/admin/quizzes/{quiz_id}")
async def admin_delete_quiz(request: Request, quiz_id: str, admin_key: str = ""):
    if not admin_authorized(request, admin_key):
        return JSONResponse(status_code=403, content={"error": "Sai admin key."})
    _, error = store.delete_quiz(quiz_id)
    if error:
        return JSONResponse(status_code=404, content={"error": error})
    return {"message": "success"}


@app.get("/leaderboard")
async def get_leaderboard(quiz_id: str = "", subject: str = ""):
    quiz_id = (quiz_id or "").strip()
    subject = (subject or "").strip()
    try:
        submissions = store.attempts_of_quiz(quiz_id) if quiz_id else store.anonymous_attempts()
        quizzes_map = {q["id"]: q for q in store.list_quizzes(columns="id,title,subject,mode,questions,created_at")}
    except db.SupabaseError:
        submissions = []
        quizzes_map = {}

    if quiz_id and quiz_id in quizzes_map:
        q_cfg = store.normalize_quiz_settings(quizzes_map[quiz_id].get("settings"))
        if not q_cfg["show_leaderboard"]:
            return {
                "leaderboard": [],
                "total_questions": _public_quiz(quizzes_map[quiz_id])["question_count"] or EXAM_QUESTION_COUNT,
                "quiz_id": quiz_id,
                "subject": subject or None,
                "leaderboard_hidden": True,
            }

    subject_lower = subject.lower()
    best = {}
    max_total = 0
    for sub in submissions:
        name = sub.get("user_name") or ""
        if not name:
            continue
        sub_qid = sub.get("quiz_id") or ""
        quiz_info = quizzes_map.get(sub_qid) or {}
        if quiz_info and not store.normalize_quiz_settings(quiz_info.get("settings"))["show_leaderboard"]:
            continue
        sub_subject = (quiz_info.get("subject") or "").strip()
        if subject_lower and sub_subject.lower() != subject_lower:
            continue
        score = int(sub.get("score") or 0)
        dur = int(sub.get("duration_sec") or 0)
        total = int(sub.get("total") or 0) or EXAM_QUESTION_COUNT
        pct = (score / total) if total > 0 else 0.0
        max_total = max(max_total, total)
        best_key = name if quiz_id else f"{name}::{sub_qid}"
        prev = best.get(best_key)
        if (prev is None or (pct, score, -dur) > (prev["pct"], prev["score"], -prev["duration_sec"])):
            best[best_key] = {
                "name": name,
                "score": score,
                "total": total,
                "pct": round(pct * 100, 1),
                "quiz_id": sub_qid,
                "subject": sub_subject,
                "exam_title": sub.get("exam_title") or quiz_info.get("title") or "",
                "duration_sec": dur,
                "duration_formatted": format_duration(dur),
            }
    ranked = sorted(best.values(), key=lambda x: (-x["pct"], -x["score"], x["duration_sec"]))[:10]
    return {
        "leaderboard": ranked,
        "total_questions": max_total or EXAM_QUESTION_COUNT,
        "quiz_id": quiz_id or None,
        "subject": subject or None,
    }

@app.get("/history/{name}")
async def get_user_history(name: str):
    try:
        submissions = store.attempts_by_name(name)
    except db.SupabaseError:
        submissions = []
    history = [{
        "name": s.get("user_name"),
        "score": s.get("score"),
        "score_display": f"{s.get('score', 0)}/{s.get('total', 0)}",
        "duration_sec": s.get("duration_sec"),
        "duration_formatted": format_duration(s.get("duration_sec") or 0),
        "submitted_at_display": to_vn_display(s.get("submitted_at")),
        "submitted_at_iso": s.get("submitted_at"),
        "exam_title": s.get("exam_title"),
    } for s in submissions]
    history.sort(key=lambda x: x.get("submitted_at_iso") or "", reverse=True)
    return history

@app.get("/admin-check-history")
async def view_history(request: Request, admin_key: str = ""):
    if not admin_authorized(request, admin_key):
        return JSONResponse(status_code=403, content={"error": "Sai admin key."})
    try:
        return store.anonymous_attempts()
    except db.SupabaseError:
        return []

if __name__ == "__main__":
    import uvicorn
    print("🚀 Đang khởi chạy server Azota Mini tại http://localhost:8000 ...")
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True, ws="none")
