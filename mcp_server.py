#!/usr/bin/env python3
"""
树问（Shuwen）零依赖 MCP Server（stdio / JSON-RPC 2.0）

为 Codex Desktop / Codex CLI 及任意支持 MCP 的客户端提供原生工具：
- open_tree_in_shuwen            直接传入嵌套分支结构，一步生成对话树并在浏览器打开
- import_codex_session_to_shuwen 将当前或指定 Codex 对话原样清洗导入树问并打开
- list_codex_sessions            列出本机最近的 Codex 对话记录
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import codex_bridge  # noqa: E402

SERVER_NAME = "shuwen"
SERVER_VERSION = "1.0.0"
DEFAULT_SHUWEN_URL = os.environ.get("SHUWEN_URL", "http://127.0.0.1:2456").rstrip("/")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "open_tree_in_shuwen",
        "description": (
            "将当前讨论的多条思路、模块拆解或多种解法直接构造成「树问（Shuwen）」分支对话树，"
            "推送到本地树问服务并自动打开浏览器，让用户点击任意节点继续追问。"
            "优先使用此工具代替手动执行命令行脚本。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "简短对话树标题（例如：项目改动复盘 / 概念拆解）",
                },
                "system": {
                    "type": "string",
                    "description": "可选的系统提示词（应用于后续在该对话树中的追问）",
                },
                "nodes": {
                    "type": "array",
                    "description": (
                        "顶层节点数组。每个节点包含 title（节点标题）、query（问题）、"
                        "content（完整 Markdown/LaTeX 回答）、可选 selected（是否默认选中）"
                        "与可选 children（子节点数组，支持任意深度递归分支）。"
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "query": {"type": "string"},
                            "content": {"type": "string"},
                            "selected": {"type": "boolean"},
                            "children": {"type": "array", "items": {"type": "object"}},
                        },
                        "required": ["query", "content"],
                    },
                },
                "open_browser": {
                    "type": "boolean",
                    "description": (
                        "是否弹出系统外部浏览器（默认 false）。在 Codex Desktop 中请保持 false，"
                        "拿到返回的 url 后优先在 Codex 内置浏览器（In-App Browser / iab）侧边栏打开并显示；"
                        "仅在无内置浏览器的纯 CLI 环境或用户要求外部浏览器时传 true。"
                    ),
                    "default": False,
                },
            },
            "required": ["name", "nodes"],
        },
    },
    {
        "name": "import_codex_session_to_shuwen",
        "description": (
            "将本机当前最新或指定 ID 的 Codex 对话原样清洗（自动过滤系统提示与中间播报噪音）"
            "并导入「树问（Shuwen）」，可选自动打开浏览器，让用户从任意历史轮次开分支追问。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Codex 会话 ID，默认 'latest' 表示当前最新会话",
                    "default": "latest",
                },
                "open_browser": {
                    "type": "boolean",
                    "description": (
                        "是否弹出系统外部浏览器（默认 false）。在 Codex Desktop 中请保持 false，"
                        "拿到 url 后优先在 Codex 内置浏览器（In-App Browser / iab）侧边栏打开并显示。"
                    ),
                    "default": False,
                },
            },
        },
    },
    {
        "name": "list_codex_sessions",
        "description": "列出本机 ~/.codex/sessions/ 下最近的 Codex 对话标题与会话 ID。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "最多返回条数（1–50，默认 15）",
                    "default": 15,
                    "minimum": 1,
                    "maximum": 50,
                }
            },
        },
    },
]


def _write_message(msg: dict[str, Any]) -> None:
    raw = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "open_tree_in_shuwen":
        spec = {
            "name": arguments.get("name", ""),
            "system": arguments.get("system", ""),
            "nodes": arguments.get("nodes", []),
        }
        tree = codex_bridge.spec_to_tree(spec)
        res = codex_bridge.stage_tree(tree, base_url=DEFAULT_SHUWEN_URL)
        if arguments.get("open_browser", False) and res.get("url"):
            codex_bridge.open_in_browser(res["url"])
        res["embed_hint"] = (
            "在 Codex Desktop 中请使用内置浏览器 (iab) 打开此 url 并调用 visibility.set(true) 显示在侧边栏，以将树问直接嵌入 Codex 窗口。"
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(res, ensure_ascii=False, indent=2),
                }
            ],
            "isError": False,
        }

    if name == "import_codex_session_to_shuwen":
        session_id = str(arguments.get("session_id") or "latest")
        tree = codex_bridge.codex_session_to_tree(
            session_id=session_id,
            skip_trailing_unanswered=True,
        )
        res = codex_bridge.stage_tree(tree, base_url=DEFAULT_SHUWEN_URL)
        if arguments.get("open_browser", False) and res.get("url"):
            codex_bridge.open_in_browser(res["url"])
        res["embed_hint"] = (
            "在 Codex Desktop 中请使用内置浏览器 (iab) 打开此 url 并调用 visibility.set(true) 显示在侧边栏，以将树问直接嵌入 Codex 窗口。"
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(res, ensure_ascii=False, indent=2),
                }
            ],
            "isError": False,
        }

    if name == "list_codex_sessions":
        limit = int(arguments.get("limit", 15) or 15)
        limit = max(1, min(limit, 50))
        sessions = codex_bridge.list_codex_sessions(limit=limit)
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"sessions": sessions}, ensure_ascii=False, indent=2),
                }
            ],
            "isError": False,
        }

    return {
        "content": [{"type": "text", "text": f"未知工具: {name}"}],
        "isError": True,
    }


def _handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if req_id is None:
        return None

    if method == "initialize":
        client_ver = params.get("protocolVersion")
        proto = client_ver if isinstance(client_ver, str) and client_ver else "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            result = _call_tool(tool_name, arguments)
        except Exception as exc:
            result = {
                "content": [{"type": "text", "text": f"执行失败：{exc}"}],
                "isError": True,
            }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    for raw_line in sys.stdin.buffer:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            )
            continue
        if not isinstance(req, dict):
            continue
        resp = _handle_request(req)
        if resp is not None:
            _write_message(resp)


if __name__ == "__main__":
    main()
