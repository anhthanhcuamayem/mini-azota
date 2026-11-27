"""Kiểm thử nhiều bộ đề (shared + random, đa định dạng, đa môn, kho đề -> portal).

Chạy sau khi server đã khởi động ở 127.0.0.1:8011 (được gọi bởi tests/run_all.sh).
"""
import os
import sys

import requests

sys.path.insert(0, os.getcwd())
from app import school_store as store  # noqa: E402

BASE = "http://127.0.0.1:8011"
SAMPLES_DIR = os.path.join(os.getcwd(), "samples")
fails = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  | " + str(extra)[:200]) if extra else ""))
    if not cond:
        fails.append(name)


def upload_quiz(filename, raw_bytes, title, subject, mode="shared"):
    return requests.post(
        BASE + "/admin/upload",
        files={"file": (filename, raw_bytes)},
        data={"title": title, "subject": subject, "mode": mode},
        timeout=120,
    )


def main():
    created_ids = []

    # 1. Upload nhiều bộ đề ở nhiều định dạng (.txt, .md, .docx, .pdf) và cả mode shared & random
    cases = [
        ("tieng_anh_water_scarcity.txt", open(os.path.join(SAMPLES_DIR, "tieng_anh_water_scarcity.txt"), "rb").read(),
         "Đề Tiếng Anh - Water Scarcity", "Tiếng Anh", "shared", 40),
        ("lich_su_viet_nam.md", open(os.path.join(SAMPLES_DIR, "lich_su_viet_nam.md"), "rb").read(),
         "Đề Lịch Sử - Cách mạng 1945", "Lịch sử", "shared", 40),
        ("tin_hoc_mang_may_tinh.txt", open(os.path.join(SAMPLES_DIR, "tin_hoc_mang_may_tinh.txt"), "rb").read(),
         "Đề Tin Học - TCP/IP (Ngẫu nhiên)", "Tin học", "random", 0),
        ("toan_ham_so.txt", open(os.path.join(SAMPLES_DIR, "toan_ham_so.txt"), "rb").read(),
         "Đề Toán - Đạo hàm", "Toán", "shared", 40),
        ("fixture.docx", open("/tmp/fixture.docx", "rb").read(),
         "Đề Word DOCX", "Tiếng Anh", "shared", 40),
        ("fixture.pdf", open("/tmp/fixture.pdf", "rb").read(),
         "Đề PDF Sample", "Tiếng Anh", "shared", 40),
    ]

    for fname, raw, title, subject, mode, expected_q in cases:
        r = upload_quiz(fname, raw, title, subject, mode=mode)
        ok = r.status_code == 200 and r.json().get("questions") == expected_q and r.json().get("subject") == subject
        check(f"upload bộ đề '{title}' ({fname}, mode={mode})", ok, f"{r.status_code} {r.text[:160]}")
        if r.status_code == 200:
            created_ids.append((r.json()["quiz_id"], title, mode))

    # 2. Kiểm tra danh sách /quizzes chứa đầy đủ các bộ đề và không lộ đáp án
    r = requests.get(BASE + "/quizzes")
    quizzes = r.json().get("quizzes", []) if r.status_code == 200 else []
    listed_ids = {q["id"] for q in quizzes}
    check(
        "/quizzes liệt kê đủ 6 bộ đề vừa tải",
        r.status_code == 200 and all(qid in listed_ids for qid, _, _ in created_ids)
        and all("correctText" not in q for q in quizzes),
        f"total={len(quizzes)}",
    )

    # 3. Kiểm tra cập nhật tên/môn + sinh lại câu hỏi (/admin/generate)
    shared_id = next((qid for qid, _, m in created_ids if m == "shared"), None)
    random_id = next((qid for qid, _, m in created_ids if m == "random"), None)
    if shared_id:
        r = requests.patch(BASE + f"/admin/quizzes/{shared_id}",
                           data={"title": "Đề Tiếng Anh - Cập Nhật", "subject": "Anh Văn"})
        check("PATCH /admin/quizzes/{id} đổi tên & môn",
              r.status_code == 200 and r.json()["quiz"]["title"] == "Đề Tiếng Anh - Cập Nhật"
              and r.json()["quiz"]["subject"] == "Anh Văn", r.text[:160])

        r = requests.post(BASE + "/admin/generate", data={"quiz_id": shared_id}, timeout=120)
        check("POST /admin/generate sinh lại 40 câu",
              r.status_code == 200 and r.json().get("questions") == 40, r.text[:160])

    # 4. Thí sinh ẩn danh làm cả bộ đề shared lẫn bộ đề random
    for label, qid in (("shared", shared_id), ("random", random_id)):
        if not qid:
            check(f"có bộ đề {label} để thi", False)
            continue
        r = requests.post(BASE + "/start", json={"name": f"Thi Sinh {label}", "quiz_id": qid}, timeout=120)
        ok_start = r.status_code == 200 and len(r.json().get("questions", [])) == 40 and r.json().get("session_id")
        check(f"/start bộ đề {label} -> 40 câu", ok_start, f"{r.status_code} {r.text[:160]}")
        if ok_start:
            sid = r.json()["session_id"]
            sess = store.get_exam_session(sid)
            # Chọn đúng hết 40 câu từ correctText server để kiểm tra chấm 40/40
            answers = [q["correctText"] for q in sess["shuffled_questions"]]
            r_sub = requests.post(BASE + "/submit", json={"session_id": sid, "answers": answers})
            check(f"/submit bộ đề {label} -> 40/40",
                  r_sub.status_code == 200 and r_sub.json().get("score") == "40/40", r_sub.text[:160])

    # Kiểm tra /leaderboard (chung + tách riêng theo quiz_id / subject) và /history/{name}
    r_lb = requests.get(BASE + "/leaderboard")
    lb_names = {item["name"] for item in r_lb.json().get("leaderboard", [])}
    check("/leaderboard có thí sinh vừa nộp",
          r_lb.status_code == 200 and ("Thi Sinh shared" in lb_names or "Thi Sinh random" in lb_names),
          r_lb.text[:200])
    if shared_id and random_id:
        r_lb_s = requests.get(BASE + f"/leaderboard?quiz_id={shared_id}")
        s_names = {item["name"] for item in r_lb_s.json().get("leaderboard", [])}
        check("/leaderboard?quiz_id=... tách riêng bảng xếp hạng theo bộ đề",
              r_lb_s.status_code == 200 and "Thi Sinh shared" in s_names and "Thi Sinh random" not in s_names,
              r_lb_s.text[:200])
        r_lb_subj = requests.get(BASE + "/leaderboard", params={"subject": "Tin học"})
        subj_names = {item["name"] for item in r_lb_subj.json().get("leaderboard", [])}
        check("/leaderboard?subject=... tách riêng bảng xếp hạng theo môn học",
              r_lb_subj.status_code == 200 and "Thi Sinh random" in subj_names and "Thi Sinh shared" not in subj_names,
              r_lb_subj.text[:200])
    r_hist = requests.get(BASE + "/history/Thi%20Sinh%20random")
    check("/history/{name} trả về lịch sử bài thi random",
          r_hist.status_code == 200 and len(r_hist.json()) >= 1 and r_hist.json()[0]["score"] == 40,
          r_hist.text[:200])

    # 5. Giáo viên dùng lại bộ đề trong kho (quiz_id) để giao cho lớp, HS vào làm
    gv = requests.Session()
    hs = requests.Session()
    gv.post(BASE + "/api/auth/register",
            json={"email": "multi_gv@t.edu", "name": "GV Multi", "role": "teacher", "password": "matkhau123"})
    hs.post(BASE + "/api/auth/register",
            json={"email": "multi_hs@t.edu", "name": "HS Multi", "role": "student", "password": "matkhau123"})
    cls_res = gv.post(BASE + "/api/classes", json={"name": "10C1", "grade": "10"})
    cls = cls_res.json()["class"]
    hs.post(BASE + "/api/classes/join", json={"code": cls["join_code"]})

    # Lấy 1 bộ đề Lịch sử từ kho
    hist_quiz_id = next((qid for qid, title, _ in created_ids if "Lịch Sử" in title), None)
    r_ex = gv.post(BASE + "/api/exams", data={
        "title": "Kiểm tra Lịch Sử 10C1",
        "duration_minutes": "45",
        "quiz_id": hist_quiz_id,
        "class_ids": f'["{cls["id"]}"]',
    })
    check("GV tạo đề lớp từ bộ đề trong kho (quiz_id)",
          r_ex.status_code == 200 and r_ex.json()["exam"]["question_count"] == 40, r_ex.text[:200])
    exam_id = r_ex.json()["exam"]["id"]
    gv.post(BASE + f"/api/exams/{exam_id}/publish", json={"published": True})

    r_get = hs.get(BASE + f"/api/exams/{exam_id}")
    check("GET /api/exams/{id} trả về 200 cho HS trong lớp (không lộ đáp án)",
          r_get.status_code == 200 and r_get.json()["exam"]["title"] == "Kiểm tra Lịch Sử 10C1"
          and "questions" not in r_get.json()["exam"], r_get.text[:200])

    r_st = hs.post(BASE + f"/api/exams/{exam_id}/start", json={})
    sid = r_st.json().get("session_id")
    sess = store.get_exam_session(sid)
    answers = [q["correctText"] if i < 30 else "SAI" for i, q in enumerate(sess["shuffled_questions"])]
    r_sub = hs.post(BASE + "/api/attempts/submit", json={"session_id": sid, "answers": answers})
    check("HS làm đề lấy từ kho -> chấm đúng 30/40",
          r_sub.status_code == 200 and r_sub.json().get("score") == "30/40", r_sub.text[:160])

    # 6. Xóa bộ đề
    if created_ids:
        victim_id = created_ids[-1][0]
        r_del = requests.delete(BASE + f"/admin/quizzes/{victim_id}")
        check("DELETE /admin/quizzes/{id} -> 200", r_del.status_code == 200, r_del.text[:120])
        r_after = requests.get(BASE + f"/quizzes/{victim_id}/questions")
        check("bộ đề đã xóa -> 404", r_after.status_code == 404, r_after.text[:120])

    print("\n=== KẾT QUẢ MULTI-QUIZ:", "ALL PASS" if not fails else f"{len(fails)} FAIL: {fails}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
