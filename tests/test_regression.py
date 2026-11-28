"""Regression sau khi nối router quản lý lớp vào main.py.

Bao gồm:
  1. Unit: retry khi AI trả rác, lỗi khi AI trả thiếu, lọc câu sai, normalize answer.
  2. Admin: tạo bộ đề mới (nhiều môn), kiểm tra kho bộ đề /quizzes.
  3. Phòng thi ẩn danh: chọn bộ đề -> /start -> /submit.
"""
import json
import os
import sys

import requests

sys.path.insert(0, os.getcwd())
import main  # noqa: E402

B = "http://127.0.0.1:8011"
fails = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  | " + str(extra)[:200]) if extra else ""))
    if not cond:
        fails.append(name)


def items(n, prefix):
    return [{"text": f"{prefix} {i}", "options": ["a", "b", "c", "d"], "answer": "ABCD"[i % 4]}
            for i in range(n)]


orig = main.ai_chat

# ---------- 1. unit AI ----------
calls = {"n": 0}


def stub_retry(prompt, **kw):
    calls["n"] += 1
    return ("Xin lỗi, tôi không thể làm điều đó." if calls["n"] == 1
            else json.dumps(items(40, "R"), ensure_ascii=False))


main.ai_chat = stub_retry
try:
    qs = main.generate_questions("tài liệu đủ dài")
    check("unit: retry sau JSON rác -> 40 câu", len(qs) == 40 and calls["n"] == 2, f"calls={calls['n']}")
finally:
    main.ai_chat = orig

main.ai_chat = lambda *a, **k: json.dumps(items(20, "P"), ensure_ascii=False)
try:
    main.generate_questions("tài liệu đủ dài")
    check("unit: AI trả thiếu -> AIError", False, "không raise")
except main.AIError as e:
    check("unit: AI trả thiếu -> AIError", "20/40" in str(e), str(e))
finally:
    main.ai_chat = orig

main.ai_chat = lambda *a, **k: json.dumps([
    {"text": "", "options": ["a", "b", "c", "d"], "answer": "A"},
    {"text": "hợp lệ", "options": ["a", "b", "c", "d"], "answer": "C"},
    {"text": "đáp án là text", "options": ["ph1", "ph2", "ph3", "ph4"], "answer": "ph3"},
], ensure_ascii=False)
try:
    main.generate_questions("tài liệu")
    check("unit: toàn câu sai -> AIError", False, "không raise")
except main.AIError as e:
    check("unit: toàn câu sai -> AIError", "hợp lệ" in str(e), str(e))
finally:
    main.ai_chat = orig

norm = main.normalize_questions([
    {"text": "1", "options": ["p1", "p2", "p3", "p4"], "answer": "B"},
    {"text": "2", "options": ["p1", "p2", "p3", "p4"], "answer": "p3"},
    {"text": "3", "options": ["P1", "P2", "p3", "p4"], "answer": "p1"},
    {"text": "4", "options": ["Hà Nội", "Huế", "Đà Nẵng", "Cần Thơ"], "answer": "  hà   nội. "},
    {"text": "5", "options": ["x1", "x2", "x3", "x4"], "answer": "C."},
    {"text": "6", "options": ["A. Dưới 3%", "B. Trên 70%", "**C. Khoảng 30%**", "D) 50%"],
     "answer": "A", "explanation": "Theo tài liệu dưới 3%."},
])
check("unit: answer dạng chữ cái + text + bỏ tiền tố A./B./C./D. + explanation",
      len(norm) == 6 and norm[0]["correctText"] == "p2"
      and norm[1]["correctText"] == "p3" and norm[2]["correctText"] == "P1"
      and norm[3]["correctText"] == "Hà Nội" and norm[4]["correctText"] == "x3"
      and norm[5]["options"] == ["Dưới 3%", "Trên 70%", "Khoảng 30%", "50%"]
      and norm[5]["correctText"] == "Dưới 3%"
      and norm[5]["explanation"] == "Theo tài liệu dưới 3%.",
      json.dumps(norm, ensure_ascii=False)[:240])

# nhận diện đề thi có sẵn vs tài liệu lý thuyết + trích xuất định dạng Word
import io  # noqa: E402
from docx import Document  # noqa: E402
from docx.shared import RGBColor  # noqa: E402

doc = Document()
doc.add_paragraph("Câu 1: Choose the word whose underlined part differs:")
p_q = doc.add_paragraph()
for t, u, b in [("A. cl", False, False), ("ea", True, False), ("n  B. gr", False, False), ("ea", True, True)]:
    r = p_q.add_run(t)
    r.underline = u
    if b:
        r.bold = True
        r.font.color.rgb = RGBColor(255, 0, 0)
doc.add_paragraph("C. teach  D. mean")
doc.add_paragraph("Câu 2: She ____ to school.")
p_a = doc.add_paragraph()
r1 = p_a.add_run("A. goes")
r1.bold = True
p_a.add_run("  B. go  C. going  D. gone")
buf = io.BytesIO()
doc.save(buf)
docx_txt = main.extract_text("sample_exam.docx", buf.getvalue())
check("unit: extract_text giữ <u> và ** từ .docx + nhận diện đề có sẵn",
      "<u>ea</u>" in docx_txt and "**A. goes**" in docx_txt
      and main._looks_like_existing_exam(docx_txt)
      and not main._looks_like_existing_exam("Đây là đoạn văn mô tả về nước sạch và môi trường."),
      docx_txt[:220])

# auto-extract đề có sẵn (< 40 câu vẫn thành công) + truyền seen questions giữa các lô
seen_prompts = []


def stub_existing(prompt, **kw):
    seen_prompts.append(prompt)
    if len(seen_prompts) == 1:
        return json.dumps(items(5, "EX"), ensure_ascii=False)
    return json.dumps([], ensure_ascii=False)


main.ai_chat = stub_existing
try:
    ex_qs = main.generate_questions(docx_txt)
    check("unit: đề có sẵn tự trích xuất đúng 5 câu & truyền seen sang vòng 2",
          len(ex_qs) == 5 and len(seen_prompts) == 2 and "EX 0" in seen_prompts[1],
          f"count={len(ex_qs)} rounds={len(seen_prompts)}")
finally:
    main.ai_chat = orig

# parse ngân hàng nhiều câu (>5 câu) + giải nhanh bằng idx
bank_text = "\n".join(
    f"Câu {i}: Câu hỏi số {i} là gì?\nA. Đáp án A{i}  B. Đáp án B{i}  C. Đáp án C{i}  D. Đáp án D{i}"
    for i in range(1, 13)
)
parsed_bank = main._parse_structured_mcqs(bank_text)
main.ai_chat = lambda prompt, **kw: json.dumps([
    {"idx": i, "answer": "ABCD"[i % 4], "explanation": f"Giải thích {i}"}
    for i in range(6)
], ensure_ascii=False)
try:
    solved_bank = main.generate_questions(bank_text, count=6)
    check("unit: tách nhanh ngân hàng câu hỏi & AI giải theo idx",
          len(parsed_bank) == 12 and len(solved_bank) == 6
          and solved_bank[0]["explanation"] == "Giải thích 0",
          f"parsed={len(parsed_bank)} solved={len(solved_bank)}")
finally:
    main.ai_chat = orig

# rate limit + admin_authorized unit
from starlette.requests import Request  # noqa: E402
fake_req = Request({"type": "http", "headers": [(b"x-admin-key", b"secret123")], "client": ("10.0.0.99", 1234)})
orig_admin_key = main.ADMIN_KEY
main.ADMIN_KEY = "secret123"
try:
    check("unit: admin_authorized qua header x-admin-key",
          main.admin_authorized(fake_req, "") and not main.admin_authorized(fake_req, "sai"))
finally:
    main.ADMIN_KEY = orig_admin_key
check("unit: check_rate_limit chặn khi vượt ngưỡng",
      main.check_rate_limit(fake_req, "unit-rl", max_calls=2, window_sec=60) is None
      and main.check_rate_limit(fake_req, "unit-rl", max_calls=2, window_sec=60) is None
      and main.check_rate_limit(fake_req, "unit-rl", max_calls=2, window_sec=60).status_code == 429)

# trích xuất vẫn chạy
for name in ("fixture.docx", "fixture.pdf", "fixture.txt"):
    path = "/tmp/" + name
    if os.path.exists(path):
        with open(path, "rb") as f:
            text = main.extract_text(path, f.read())
        check(f"unit: trích xuất {name}", len(text) > 500, f"{len(text)} chars")
        break
else:
    check("unit: có fixture để test trích xuất", False, "thiếu /tmp/fixture.*")

# ---------- 2. admin: tạo bộ đề mới (nhiều môn) ----------
r = requests.get(B + "/admin/status")
check("admin/status 200 + báo cấu hình AI", r.status_code == 200 and "ai_configured" in r.text)
r = requests.post(B + "/admin/upload", files={"file": ("x.exe", b"MZ")}, data={"mode": "shared"})
check("upload sai định dạng -> 400", r.status_code == 400, r.text[:120])
r = requests.post(B + "/admin/upload",
                  files={"file": ("short.txt", "ngắn")}, data={"mode": "shared"})
check("upload file quá ngắn -> 400", r.status_code == 400, r.text[:120])
r = requests.post(B + "/admin/upload",
                  files={"file": ("x.txt", "a" * 400)}, data={"mode": "sai-mode"})
check("sai mode -> 400", r.status_code == 400, r.text[:120])

with open("/tmp/fixture.txt", encoding="utf-8") as f:
    content = f.read()
r_short = requests.post(B + "/admin/upload",
                        files={"file": ("fixture_10.txt", content)},
                        data={"mode": "shared", "title": "Bộ đề 10 câu", "subject": "Tiếng Anh", "question_count": "10"},
                        timeout=120)
check("upload question_count=10 -> đúng 10 câu",
      r_short.status_code == 200 and r_short.json().get("questions") == 10,
      f"{r_short.status_code} {r_short.text[:160]}")
if r_short.status_code == 200 and r_short.json().get("quiz_id"):
    requests.delete(B + f"/admin/quizzes/{r_short.json()['quiz_id']}")

r = requests.post(B + "/admin/upload",
                  files={"file": ("fixture.txt", content)},
                  data={"mode": "shared", "title": "Bộ đề Regression", "subject": "Tiếng Anh"},
                  timeout=120)
check("upload .txt hợp lệ -> tạo bộ đề mới",
      r.status_code in (200, 502), f"{r.status_code} {r.text[:200]}")
QUIZ_ID = None
if r.status_code == 200:
    QUIZ_ID = r.json().get("quiz_id")
    check("bộ đề mới có 40 câu + lưu đúng môn",
          r.json().get("questions") == 40 and r.json().get("subject") == "Tiếng Anh",
          r.text[:150])

r = requests.get(B + "/quizzes")
quizzes = r.json().get("quizzes", []) if r.status_code == 200 else []
check("kho bộ đề liệt kê bộ đề vừa tạo (nhiều bộ, không lộ đáp án)",
      r.status_code == 200 and QUIZ_ID and any(q["id"] == QUIZ_ID for q in quizzes)
      and all("correctText" not in q for q in quizzes), r.text[:200])

# ---------- 3. phòng thi ẩn danh: chọn bộ đề ----------
if QUIZ_ID:
    r = requests.get(B + f"/quizzes/{QUIZ_ID}/questions")
    check("/quizzes/{id}/questions 40 câu, không lộ đáp án",
          r.status_code == 200 and len(r.json()) == 40
          and all("correctText" not in q for q in r.json()), str(r.status_code) + r.text[:120])
    r = requests.post(B + "/start", json={"name": "Regression Anon"}, timeout=60)
    check("/start thiếu quiz_id -> 400", r.status_code == 400, r.text[:120])
    r = requests.post(B + "/start", json={"name": "Regression Anon", "quiz_id": "khong-ton-tai"}, timeout=60)
    check("/start quiz_id sai -> 404", r.status_code == 404, r.text[:120])
    r = requests.post(B + "/start", json={"name": "Regression Anon", "quiz_id": QUIZ_ID}, timeout=60)
    d = r.json()
    sid = d.get("session_id")
    check("/start ẩn danh -> 40 câu + session",
          r.status_code == 200 and len(d.get("questions", [])) == 40 and sid, r.text[:200])
    if sid:
        sessions = {sid: main.get_session(sid)}
        expected = sum(1 for q in sessions[sid]["shuffled_questions"]
                       if q.get("correctText") == q.get("options", [None])[0])
        answers = [q.get("options", [""])[0] for q in sessions[sid]["shuffled_questions"]]
        r = requests.post(B + "/submit", json={"session_id": sid, "answers": answers})
        check("/submit ẩn danh -> đúng số điểm đã chấm",
              r.status_code == 200 and r.json().get("score_num") == expected,
              f"expected {expected} | {r.text[:150]}")
        r = requests.post(B + "/submit", json={"session_id": sid, "answers": ["a"]})
        check("session đã xóa -> 400", r.status_code == 400, r.text[:120])

    # ---------- 3b. Tùy chỉnh bộ đề sau khi upload (rút câu từ kho, thời gian, ẩn đáp án/BXH, tạm đóng) ----------
    r_cfg = requests.patch(
        B + f"/admin/quizzes/{QUIZ_ID}",
        json={
            "draw_count": 10,
            "duration_minutes": 15,
            "shuffle_questions": False,
            "shuffle_options": False,
            "allow_review": False,
            "show_leaderboard": False,
        },
    )
    check(
        "PATCH /admin/quizzes/{id} cấu hình 10 câu/lượt + 15 phút + tắt review/BXH",
        r_cfg.status_code == 200
        and r_cfg.json()["quiz"]["question_count"] == 10
        and r_cfg.json()["quiz"]["bank_count"] == 40
        and r_cfg.json()["quiz"]["duration_minutes"] == 15
        and r_cfg.json()["quiz"]["allow_review"] is False,
        r_cfg.text[:220],
    )
    r_q10 = requests.get(B + "/quizzes")
    item_q = next((q for q in r_q10.json().get("quizzes", []) if q["id"] == QUIZ_ID), None)
    check(
        "/quizzes phản ánh question_count=10, bank_count=40, duration=15",
        bool(item_q and item_q["question_count"] == 10 and item_q["bank_count"] == 40 and item_q["duration_minutes"] == 15),
        str(item_q)[:180],
    )
    r_st10 = requests.post(B + "/start", json={"name": "Custom Config Tester", "quiz_id": QUIZ_ID}, timeout=60)
    d10 = r_st10.json()
    sid10 = d10.get("session_id")
    # Kiểm tra bảo toàn thứ tự tương đối + options gốc khi tắt shuffle
    orig_bank = requests.get(B + f"/quizzes/{QUIZ_ID}/questions").json()
    orig_by_text = {q["text"]: q["options"] for q in orig_bank}
    orig_idx = {q["text"]: idx for idx, q in enumerate(orig_bank)}
    got_texts = [q["text"] for q in d10.get("questions", [])]
    got_indices = [orig_idx[t] for t in got_texts if t in orig_idx]
    opts_preserved = all(q["options"] == orig_by_text.get(q["text"]) for q in d10.get("questions", []))
    check(
        "/start rút đúng 10/40 câu, duration=15, giữ thứ tự khi tắt đảo",
        r_st10.status_code == 200 and len(got_texts) == 10
        and d10.get("duration_minutes") == 15 and d10.get("allow_review") is False
        and got_indices == sorted(got_indices) and opts_preserved,
        f"len={len(got_texts)} dur={d10.get('duration_minutes')} opts_ok={opts_preserved}",
    )
    if sid10:
        ans10 = [q.get("options", [""])[0] for q in d10["questions"]]
        r_sub10 = requests.post(B + "/submit", json={"session_id": sid10, "answers": ans10})
        sub10 = r_sub10.json()
        check(
            "/submit khi allow_review=False -> chấm /10 và không trả đáp án chi tiết",
            r_sub10.status_code == 200 and sub10.get("score", "").endswith("/10")
            and sub10.get("allow_review") is False and sub10.get("details") == [],
            str(sub10)[:180],
        )
    r_lb_hide = requests.get(B + f"/leaderboard?quiz_id={QUIZ_ID}").json()
    check(
        "/leaderboard ẩn khi show_leaderboard=False",
        r_lb_hide.get("leaderboard") == [] and r_lb_hide.get("leaderboard_hidden") is True,
        str(r_lb_hide)[:160],
    )
    requests.patch(B + f"/admin/quizzes/{QUIZ_ID}", json={"is_active": False})
    r_closed_list = requests.get(B + "/quizzes").json().get("quizzes", [])
    r_closed_start = requests.post(B + "/start", json={"name": "Blocked User", "quiz_id": QUIZ_ID})
    check(
        "is_active=False ẩn khỏi /quizzes và /start trả 403",
        all(q["id"] != QUIZ_ID for q in r_closed_list) and r_closed_start.status_code == 403,
        f"start_status={r_closed_start.status_code}",
    )
    # Khôi phục mặc định để không ảnh hưởng các check về sau nếu dùng lại QUIZ_ID
    requests.patch(
        B + f"/admin/quizzes/{QUIZ_ID}",
        json={"draw_count": 0, "duration_minutes": 60, "shuffle_questions": True,
              "shuffle_options": True, "allow_review": True, "show_leaderboard": True, "is_active": True},
    )
else:
    check("có bộ đề để test phòng thi ẩn danh", False, "upload không tạo được bộ đề")

# ---------- trang ----------
for path, needle in (("/", "VÀO PHÒNG THI"), ("/admin", "Tạo đề thi"), ("/portal", "Đăng nhập")):
    r = requests.get(B + path)
    check(f"GET {path} 200", r.status_code == 200 and needle in r.text, f"{r.status_code}")

print("\n=== KẾT QUẢ:", "ALL PASS" if not fails else f"{len(fails)} FAIL: {fails}")
sys.exit(1 if fails else 0)
