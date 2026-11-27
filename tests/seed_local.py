"""Nạp dữ liệu mẫu (nhiều bộ đề + tài khoản demo) vào server local để test giao diện."""
import os
import sys

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = os.path.join(ROOT, "samples")

QUIZZES = [
    ("tieng_anh_water_scarcity.txt", "Đề Tiếng Anh - Water Scarcity", "Tiếng Anh", "shared"),
    ("lich_su_viet_nam.md", "Đề Lịch Sử - Cách mạng Tháng Tám", "Lịch sử", "shared"),
    ("toan_ham_so.txt", "Đề Toán - Đạo hàm & Khảo sát", "Toán", "shared"),
    ("tin_hoc_mang_may_tinh.txt", "Đề Tin Học - Mạng & TCP/IP (Ngẫu nhiên)", "Tin học", "random"),
]


def main():
    existing = requests.get(f"{BASE}/quizzes", timeout=10).json().get("quizzes", [])
    existing_titles = {q["title"] for q in existing}
    first_shared_id = next((q["id"] for q in existing if q.get("mode") == "shared"), None)

    for fname, title, subject, mode in QUIZZES:
        if title in existing_titles:
            continue
        path = os.path.join(SAMPLES, fname)
        with open(path, "rb") as f:
            r = requests.post(
                f"{BASE}/admin/upload",
                files={"file": (fname, f.read())},
                data={"title": title, "subject": subject, "mode": mode},
                timeout=120,
            )
        if r.ok:
            data = r.json()
            print(f"[seed] + Bộ đề: {title} ({data.get('questions')} câu, mode={mode})")
            if mode == "shared" and not first_shared_id:
                first_shared_id = data.get("quiz_id")
        else:
            print(f"[seed] ! Lỗi tạo '{title}': {r.status_code} {r.text[:160]}")

    # Tạo tài khoản demo (teacher + student) & 1 lớp mẫu có đề đã mở
    gv = requests.Session()
    hs = requests.Session()
    gv.post(f"{BASE}/api/auth/register",
            json={"email": "gv@local.test", "name": "Cô Minh (Demo)", "role": "teacher", "password": "123456"})
    hs.post(f"{BASE}/api/auth/register",
            json={"email": "hs@local.test", "name": "Nguyễn An (Demo)", "role": "student", "password": "123456"})
    classes = gv.get(f"{BASE}/api/classes").json().get("classes", [])
    if not classes:
        cls = gv.post(f"{BASE}/api/classes", json={"name": "12A1 Demo", "grade": "12"}).json().get("class")
        if cls:
            hs.post(f"{BASE}/api/classes/join", json={"code": cls["join_code"]})
            if first_shared_id:
                ex = gv.post(f"{BASE}/api/exams", data={
                    "title": "Bài kiểm tra mẫu lớp 12A1",
                    "duration_minutes": "45",
                    "quiz_id": first_shared_id,
                    "class_ids": f'["{cls["id"]}"]',
                }).json().get("exam")
                if ex:
                    gv.post(f"{BASE}/api/exams/{ex['id']}/publish", json={"published": True})
            print(f"[seed] + Lớp mẫu: 12A1 Demo (mã {cls['join_code']})")
    print("[seed] Tài khoản demo: gv@local.test / 123456 (Giáo viên), hs@local.test / 123456 (Học sinh)")


if __name__ == "__main__":
    main()
