#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMPLATE="${ROOT_DIR}/skills/shuwen-branch/SKILL.md.template"
BRIDGE_PATH="${ROOT_DIR}/codex_bridge.py"
PYTHON_BIN="${1:-$(command -v python3 || command -v python || true)}"

if [ -z "${PYTHON_BIN}" ]; then
  echo "Error: Python 3 not found. Pass python path as first argument." >&2
  exit 1
fi

CODEX_HOME_DIR="${CODEX_HOME:-${HOME}/.codex}"
TARGET_DIR="${CODEX_HOME_DIR}/skills/shuwen-branch"
mkdir -p "${TARGET_DIR}"

"${PYTHON_BIN}" - "${TEMPLATE}" "${TARGET_DIR}/SKILL.md" "${PYTHON_BIN}" "${BRIDGE_PATH}" <<'PY'
import pathlib, sys
src, dst, py_bin, bridge = sys.argv[1:5]
text = pathlib.Path(src).read_text(encoding="utf-8")
text = text.replace("{{PYTHON_CMD}}", py_bin).replace("{{BRIDGE_PATH}}", bridge)
pathlib.Path(dst).write_text(text, encoding="utf-8")
PY

echo "Installed Codex global skill to: ${TARGET_DIR}/SKILL.md"
echo "In any Codex conversation, say '用树问打开' or invoke \$shuwen-branch."
