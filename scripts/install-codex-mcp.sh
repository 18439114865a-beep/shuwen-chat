#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCP_SCRIPT="${ROOT_DIR}/mcp_server.py"
PYTHON_BIN="${1:-$(command -v python3 || command -v python || true)}"

if [ -z "${PYTHON_BIN}" ]; then
  echo "Error: Python 3 not found. Pass python path as first argument." >&2
  exit 1
fi

CODEX_HOME_DIR="${CODEX_HOME:-${HOME}/.codex}"
mkdir -p "${CODEX_HOME_DIR}"
CONFIG_PATH="${CODEX_HOME_DIR}/config.toml"
touch "${CONFIG_PATH}"

if grep -qE '^\[mcp_servers\.shuwen\][[:space:]]*$' "${CONFIG_PATH}"; then
  echo "[mcp_servers.shuwen] already exists in ${CONFIG_PATH}"
  exit 0
fi

cat >> "${CONFIG_PATH}" <<EOF

[mcp_servers.shuwen]
command = '${PYTHON_BIN}'
args = ['${MCP_SCRIPT}']
startup_timeout_sec = 30
EOF

echo "Registered [mcp_servers.shuwen] in: ${CONFIG_PATH}"
echo "Restart Codex Desktop / CLI to use native Shuwen MCP tools."
