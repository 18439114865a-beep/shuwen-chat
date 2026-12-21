#!/usr/bin/env python3
"""
树问（Shuwen）零依赖 MCP Server（stdio / JSON-RPC 2.0）

作为 Codex 的「实时树状导航伴侣」，提供 7 个原生工具：
- open_tree_in_shuwen            创建/推送完整分支树，并通过 SSE 实时更新侧边栏
- append_node_to_shuwen          在指定父节点（或右侧当前选中节点）下实时挂载新子节点
- get_active_shuwen_node         读取用户在右侧树问中当前选中的节点及其完整祖先分支路径
- get_shuwen_node_context        按 tree_id + node_id（如用户粘贴的引用标签）读取节点与分支上下文
- focus_shuwen_node              在右侧树问中反向定位、展开并闪烁高亮指定节点（支持 ID 或关键词）
- import_codex_session_to_shuwen 原样清洗并导入本机 Codex 会话
- list_codex_sessions            列出本机最近的 Codex 会话记录
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import codex_bridge  # noqa: E402

SERVER_NAME = "shuwen"
SERVER_VERSION = "1.1.0"
DEFAULT_SHUWEN_URL = os.environ.get("SHUWEN_URL", "http://127.0.0.1:2456").rstrip("/")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "open_tree_in_shuwen",
        "description": (
            "创建一棵新的「树问（Shuwen）」分支对话树并实时推送到侧边栏伴侣界面。"
            "若右侧树问已打开，页面会通过 SSE 实时切换到该树；若尚未打开，请在 Codex 内置浏览器 (iab) 中打开返回的 url 并调用 visibility.set(true)。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "简短对话树标题"},
                "system": {"type": "string", "description": "可选系统提示词"},
                "nodes": {
                    "type": "array",
                    "description": (
                        "顶层节点数组。每个节点包含 title（节点标题）、query（问题/主题）、"
                        "content（完整 Markdown/LaTeX 内容）、可选 selected（默认选中）与 children（任意深度子分支）。"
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
                    "description": "是否弹出系统外部浏览器（默认 false；Codex Desktop 请保持 false 并用内置浏览器 iab 打开）",
                    "default": False,
                },
            },
            "required": ["name", "nodes"],
        },
    },
    {
        "name": "append_node_to_shuwen",
        "description": (
            "在树问中实时追加一个或多个并行子节点（支持单节点或 nodes 数组批量提交，无需刷新）。"
            "注意：日常普通问答与追问会由树问后台自动监听 Codex 日志在 1 秒内无延迟同步，无需重复调用本工具抄写全文；"
            "仅在需要一次性拆出多个并行分支、或自动同步关闭时手动调用。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tree_id": {
                    "type": "string",
                    "description": "目标对话树 ID；留空或传 'active' 表示当前活跃对话树",
                    "default": "active",
                },
                "parent_id": {
                    "type": "string",
                    "description": "父节点 ID（或节点标题关键词）；留空则默认挂在用户右侧当前选中的节点下",
                },
                "title": {"type": "string", "description": "单节点简短标题（可选，不填则从 query 截取）"},
                "query": {"type": "string", "description": "单节点问题或阶段标题（使用 nodes 批量提交时可省略）"},
                "content": {"type": "string", "description": "单节点回答或总结（使用 nodes 批量提交时可省略）"},
                "nodes": {
                    "type": "array",
                    "description": "批量追加多个并行子节点：每项含 title?、query、content、selected?",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "query": {"type": "string"},
                            "content": {"type": "string"},
                            "selected": {"type": "boolean"},
                        },
                        "required": ["query", "content"],
                    },
                },
                "focus": {
                    "type": "boolean",
                    "description": "追加后是否自动在右侧树问中选中并高亮定位到新节点（默认 true）",
                    "default": True,
                },
            },
        },
    },
    {
        "name": "get_active_shuwen_node",
        "description": (
            "获取用户在右侧「树问」侧边栏中当前选中的节点，以及引用篮里所有已 📌 标记的节点（pinned_nodes），"
            "均包含完整问答内容与从根节点到该节点的祖先路径。当用户发消息以「@树」开头、"
            "或说「针对右边选中节点追问」「对比我标记的节点」时立即调用此工具（零复制零粘贴）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clear_pins": {
                    "type": "boolean",
                    "description": "读取后是否顺便清空右侧引用篮（默认 false；@树 回答完成后后台也会自动清空）",
                    "default": False,
                }
            },
        },
    },
    {
        "name": "get_shuwen_node_context",
        "description": (
            "根据 tree_id 与 node_id（通常来自用户粘贴的 [引用树问节点: ... | tree:xxx node:yyy] 标签）"
            "读取该节点的完整分支路径上下文与子节点列表。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tree_id": {"type": "string", "description": "对话树 ID"},
                "node_id": {"type": "string", "description": "节点 ID（支持完整 ID、前缀或标题关键词）"},
            },
            "required": ["tree_id", "node_id"],
        },
    },
    {
        "name": "focus_shuwen_node",
        "description": (
            "在右侧「树问」侧边栏中远程定位、展开并闪烁高亮指定节点（无需刷新页面）。"
            "支持传 node_id 或标题/问题关键词。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "description": "目标节点 ID，或节点标题/问题关键词"},
                "tree_id": {"type": "string", "description": "可选对话树 ID；留空则在当前活跃对话树中定位"},
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "import_codex_session_to_shuwen",
        "description": (
            "将本机当前最新或指定 ID 的 Codex 对话原样清洗（自动过滤系统提示与中间播报噪音）"
            "并推送到「树问」侧边栏伴侣界面。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Codex 会话 ID，默认 'latest'",
                    "default": "latest",
                },
                "open_browser": {
                    "type": "boolean",
                    "description": "是否弹出系统外部浏览器（默认 false；Codex Desktop 请用内置浏览器 iab 打开）",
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


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    codex_bridge.ensure_shuwen_running(DEFAULT_SHUWEN_URL)
    url = f"{DEFAULT_SHUWEN_URL}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _LOCAL_OPENER.open(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(detail)
            msg = err_obj.get("error") or detail
        except Exception:
            msg = detail
        raise RuntimeError(f"HTTP {exc.code}: {msg}") from exc


def _write_message(msg: dict[str, Any]) -> None:
    raw = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "isError": False,
    }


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
            "若 live_listeners > 0 则右侧树问已实时更新，无需重新打开；否则请在 Codex 内置浏览器 (iab) 打开此 url 并调用 visibility.set(true)。"
        )
        return _ok(res)

    if name == "append_node_to_shuwen":
        tid = urllib.parse.quote(str(arguments.get("tree_id") or "active"), safe="")
        payload: dict[str, Any] = {"focus": bool(arguments.get("focus", True))}
        if isinstance(arguments.get("nodes"), list) and arguments["nodes"]:
            payload["nodes"] = arguments["nodes"]
        else:
            payload["query"] = arguments.get("query", "")
            payload["content"] = arguments.get("content", "")
        if arguments.get("parent_id"):
            payload["parent_id"] = str(arguments["parent_id"])
        if arguments.get("title"):
            payload["title"] = str(arguments["title"])
        res = _http_json("POST", f"/api/companion/trees/{tid}/nodes", payload)
        return _ok(res)

    if name == "get_active_shuwen_node":
        q = "?clear_pins=1" if arguments.get("clear_pins") else ""
        return _ok(_http_json("GET", f"/api/companion/active{q}"))

    if name == "get_shuwen_node_context":
        tid = urllib.parse.quote(str(arguments.get("tree_id") or ""), safe="")
        nid = urllib.parse.quote(str(arguments.get("node_id") or ""), safe="")
        return _ok(_http_json("GET", f"/api/companion/trees/{tid}/node/{nid}"))

    if name == "focus_shuwen_node":
        payload = {"node_id": str(arguments.get("node_id") or "")}
        if arguments.get("tree_id"):
            payload["tree_id"] = str(arguments["tree_id"])
        return _ok(_http_json("POST", "/api/companion/focus", payload))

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
            "若 live_listeners > 0 则右侧树问已实时更新；否则请在 Codex 内置浏览器 (iab) 打开此 url 并调用 visibility.set(true)。"
        )
        return _ok(res)

    if name == "list_codex_sessions":
        limit = max(1, min(int(arguments.get("limit", 15) or 15), 50))
        sessions = codex_bridge.list_codex_sessions(limit=limit)
        return _ok({"sessions": sessions})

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
