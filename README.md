# Azota Mini / Olympia PRO

Hệ thống thi trắc nghiệm trực tuyến với kho bộ đề đa môn (sinh câu hỏi bằng AI từ tài liệu `.pdf`, `.doc`, `.docx`, `.txt`, `.md`), quản lý lớp học/tổ/phân quyền theo vai trò, và lưu trữ trên Supabase.

## Cài đặt môi trường local

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r tests/requirements-test.txt
```

## Chạy local nhanh (không cần Supabase / AI key thật)

```bash
./run_local.sh
```

Lệnh trên tự khởi động mock Supabase (PostgREST + Auth), mock AI, server FastAPI tại `http://127.0.0.1:8000` và nạp sẵn 4 bộ đề mẫu trong `samples/` cùng tài khoản demo:
- Giáo viên: `gv@local.test` / `123456`
- Học sinh: `hs@local.test` / `123456`

Các đường dẫn chính:
- `http://127.0.0.1:8000/` — Phòng thi & bảng vinh danh
- `http://127.0.0.1:8000/admin` — Tạo & quản lý kho bộ đề
- `http://127.0.0.1:8000/portal` — Cổng lớp học & bảng điểm

## Chạy với Supabase & AI thật

1. Tạo project Supabase và chạy `database/supabase_schema.sql` trong SQL Editor.
2. Tạo file `.env` từ `.env.example` và điền `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`.
3. Chạy:

```bash
./run_local.sh --real
```

## Chạy toàn bộ bộ test tự động

```bash
./tests/run_all.sh
```

Bao gồm:
- `tests/test_regression.py`: Unit AI retry/normalize/extract + Admin upload + Phòng thi ẩn danh
- `tests/test_school_api.py`: Auth, lớp, tổ, vai trò/phân quyền, đề thi & bảng điểm
- `tests/test_multi_quizzes.py`: Upload & thi nhiều bộ đề đa môn/đa định dạng (`.txt`, `.md`, `.docx`, `.pdf`), chế độ `shared` & `random`, sinh lại `/admin/generate`, giao đề từ kho sang lớp
- `tests/e2e_browser.py`: Kiểm thử trình duyệt thật (Headless Chrome CDP)
