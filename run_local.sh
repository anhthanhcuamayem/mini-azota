#!/usr/bin/env bash
# Chạy ứng dụng local tại http://127.0.0.1:8000
# Mặc định (--mock): dùng mock Supabase + mock AI + tự nạp 4 bộ đề mẫu để test ngay không cần cấu hình ngoài.
# Dùng --real để chạy với cấu hình thật trong .env.
set -uo pipefail
cd "$(dirname "$0")"

MODE="mock"
SEED="1"
PORT="${PORT:-8000}"
for arg in "$@"; do
  case "$arg" in
    --real) MODE="real"; SEED="0" ;;
    --mock) MODE="mock" ;;
    --no-seed) SEED="0" ;;
    *) echo "Tùy chọn không hợp lệ: $arg (dùng --mock | --real | --no-seed)"; exit 1 ;;
  esac
done

PYTHON="python3"
UVICORN="uvicorn"
[ -x ".venv/bin/python3" ] && PYTHON=".venv/bin/python3"
[ -x ".venv/bin/uvicorn" ] && UVICORN=".venv/bin/uvicorn"

if [ "$MODE" = "real" ]; then
  echo "Khởi chạy Azota Mini (chế độ .env thật) tại http://127.0.0.1:$PORT ..."
  exec "$UVICORN" main:app --host 127.0.0.1 --port "$PORT" --reload --reload-exclude ".venv/*" --ws none
fi

SUPA_PORT="${MOCK_SUPA_PORT:-54321}"
AI_PORT="${MOCK_AI_PORT:-9099}"
LOG_DIR=$(mktemp -d)

"$PYTHON" tests/mock_supabase.py "$SUPA_PORT" > "$LOG_DIR/supabase.log" 2>&1 &
SUPA_PID=$!
"$PYTHON" tests/mock_ai.py ok "$AI_PORT" > "$LOG_DIR/ai.log" 2>&1 &
AI_PID=$!
APP_PID=""

cleanup() {
  [ -n "$APP_PID" ] && kill "$APP_PID" 2>/dev/null
  kill "$SUPA_PID" "$AI_PID" 2>/dev/null
  wait 2>/dev/null
}
trap cleanup EXIT

export SUPABASE_URL="http://127.0.0.1:$SUPA_PORT"
export SUPABASE_SERVICE_ROLE_KEY="local-mock-service-key"
export AI_BASE_URL="http://127.0.0.1:$AI_PORT/v1"
export AI_API_KEY="local-mock-ai-key"
export AI_MODEL="mock-model"
export ADMIN_KEY=""

"$UVICORN" main:app --host 127.0.0.1 --port "$PORT" --ws none --log-level info &
APP_PID=$!

for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$PORT/admin/status" >/dev/null 2>&1; then break; fi
  sleep 0.3
done

if [ "$SEED" = "1" ]; then
  "$PYTHON" tests/seed_local.py "http://127.0.0.1:$PORT"
fi

echo ""
echo "Azota Mini đang chạy (mock local):"
echo "  Trang thi : http://127.0.0.1:$PORT/"
echo "  Quản trị  : http://127.0.0.1:$PORT/admin"
echo "  Lớp học   : http://127.0.0.1:$PORT/portal"
echo "Nhấn Ctrl+C để dừng."
wait "$APP_PID"
