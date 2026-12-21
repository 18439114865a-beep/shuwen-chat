#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${SHUWEN_PORT:-2456}"
UPSTREAM="${SHUWEN_UPSTREAM:-http://127.0.0.1:2455}"
URL="http://127.0.0.1:${PORT}"

if ! curl -fsS "${URL}/health" >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3 || command -v python || true)"
  if [ -z "${PYTHON_BIN}" ]; then
    echo "Error: Python 3 not found in PATH." >&2
    exit 1
  fi
  nohup "${PYTHON_BIN}" "${ROOT_DIR}/server.py" \
    --host 127.0.0.1 --port "${PORT}" --upstream "${UPSTREAM}" \
    >"${ROOT_DIR}/server.log" 2>"${ROOT_DIR}/server-error.log" &
  echo $! >"${ROOT_DIR}/server.pid"

  for _ in $(seq 1 25); do
    sleep 0.2
    if curl -fsS "${URL}/health" >/dev/null 2>&1; then
      break
    fi
  done
fi

if [ "${1:-}" != "--no-open" ]; then
  if command -v open >/dev/null 2>&1; then
    open "${URL}"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "${URL}" >/dev/null 2>&1 &
  else
    echo "Shuwen is running at: ${URL}"
  fi
fi
