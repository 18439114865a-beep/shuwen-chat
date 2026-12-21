#!/usr/bin/env python3
"""
树问（Shuwen）· 零依赖本地服务、实时伴侣推送（SSE）与通用 OpenAI 兼容反代

核心能力：
1. 托管分支对话页面 (shuwen.html)，支持独立对话模式与 Codex 实时伴侣模式
2. 同源反向代理 /v1/* 至本地上游服务（默认 codex-lb http://127.0.0.1:2455，或 Ollama，或 --upstream none）
3. Codex 实时伴侣接口：
   - GET  /api/events                             SSE 实时事件流（新树、增量挂载子节点、反向定位高亮）
   - POST /api/trees/stage                        创建/推送完整对话树并广播 tree_opened 事件
   - GET  /api/trees/staged/<id>                  读取已暂存的对话树
   - POST /api/companion/trees/<id>/nodes         增量在指定父节点下追加新子节点并实时推送
   - POST /api/companion/focus                    反向定位并高亮指定节点（支持 ID 或标题关键词）
   - GET  /api/companion/active                   获取右侧树问当前选中的树与节点完整上下文
   - POST /api/companion/active                   由前端同步用户当前选中的节点快照
   - GET  /api/companion/trees/<id>/node/<nid>    读取指定节点的完整分支路径上下文
   - GET  /api/codex/sessions                     列出本机 ~/.codex/sessions/ 最近的 Codex 对话
   - GET  /api/codex/session/<id>                 将指定 Codex 对话转为树问 JSON
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import queue
import re
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "shuwen.html"
STAGED_DIR = BASE_DIR / "staged"
SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import codex_bridge  # noqa: E402

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
}


def _short_title(text: str, limit: int = 28) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return "新节点"
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _extract_path(tree: dict[str, Any], node_id: str) -> list[dict[str, Any]]:
    nodes = tree.get("nodes") or {}
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur: str | None = node_id
    while cur and cur in nodes and cur not in seen:
        seen.add(cur)
        n = nodes[cur]
        chain.append(
            {
                "id": n.get("id", cur),
                "title": n.get("title", ""),
                "query": n.get("query"),
                "content": n.get("content", ""),
            }
        )
        cur = n.get("parentId")
    chain.reverse()
    return chain


class ShuwenHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls,
        upstream_url: str | None,
        html_path: Path,
        staged_dir: Path,
    ):
        self.bind_host = server_address[0]
        self.bind_port = server_address[1]
        self.html_path = html_path
        self.staged_dir = staged_dir
        self.staged_dir.mkdir(parents=True, exist_ok=True)

        self.state_lock = threading.RLock()
        self.sse_clients: list[queue.Queue[str]] = []
        self.active_state: dict[str, Any] = {}

        if upstream_url and upstream_url.lower() != "none":
            parsed = urlsplit(upstream_url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError(f"Invalid upstream URL: {upstream_url}")
            self.upstream_url: str | None = upstream_url.rstrip("/")
            self.upstream_scheme: str | None = parsed.scheme
            self.upstream_host: str | None = parsed.hostname
            self.upstream_port: int | None = parsed.port or (
                443 if parsed.scheme == "https" else 80
            )
            self.upstream_base_path: str = parsed.path.rstrip("/")
        else:
            self.upstream_url = None
            self.upstream_scheme = None
            self.upstream_host = None
            self.upstream_port = None
            self.upstream_base_path = ""

        super().__init__(server_address, handler_cls)

    def broadcast_event(self, payload: dict[str, Any]) -> int:
        msg = f"event: shuwen\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self.state_lock:
            alive: list[queue.Queue[str]] = []
            delivered = 0
            for q in self.sse_clients:
                try:
                    q.put_nowait(msg)
                    alive.append(q)
                    delivered += 1
                except queue.Full:
                    pass
            self.sse_clients = alive
            return delivered

    def load_tree(self, tree_id: str) -> dict[str, Any] | None:
        if not SAFE_ID_RE.match(tree_id):
            return None
        path = self.staged_dir / f"{tree_id}.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def save_tree(self, tree_id: str, tree: dict[str, Any]) -> None:
        out_path = self.staged_dir / f"{tree_id}.json"
        out_path.write_text(
            json.dumps(tree, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.prune_staged(keep=60)

    def prune_staged(self, keep: int = 60) -> None:
        files = sorted(
            self.staged_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass


class ShuwenHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self) -> None:
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        sys.stderr.write(f"[shuwen] {self.address_string()} - {format % args}\n")
        sys.stderr.flush()

    def _local_cors_origin(self) -> str | None:
        origin = self.headers.get("Origin")
        if not origin:
            return None
        if origin == "null":
            return "null"
        parsed = urlsplit(origin)
        if parsed.hostname in ("127.0.0.1", "localhost"):
            return origin
        return None

    def _send_cors_headers(self) -> None:
        origin = self._local_cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization, Accept",
            )

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > 20 * 1024 * 1024:
            raise ValueError("请求体过大（超过 20 MB）")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON 请求体必须是对象")
        return data

    def _serve_html(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        if not server.html_path.is_file():
            self._send_json(404, {"error": f"HTML file not found: {server.html_path}"})
            return
        data = server.html_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _check_upstream_health(self) -> bool:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        if not server.upstream_url or not server.upstream_host or not server.upstream_port:
            return False
        for probe in ("/health", "/v1/models"):
            conn: http.client.HTTPConnection | None = None
            try:
                conn_cls = (
                    http.client.HTTPSConnection
                    if server.upstream_scheme == "https"
                    else http.client.HTTPConnection
                )
                conn = conn_cls(server.upstream_host, server.upstream_port, timeout=1.5)
                conn.request("GET", f"{server.upstream_base_path}{probe}")
                resp = conn.getresponse()
                resp.read()
                if 200 <= resp.status < 300:
                    return True
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return False

    def _handle_sse_events(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        q: queue.Queue[str] = queue.Queue(maxsize=64)
        with server.state_lock:
            server.sse_clients.append(q)

        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def write_chunk(text: str) -> None:
            raw = text.encode("utf-8")
            self.wfile.write(f"{len(raw):x}\r\n".encode("ascii"))
            self.wfile.write(raw)
            self.wfile.write(b"\r\n")
            self.wfile.flush()

        try:
            write_chunk(": connected\n\n")
            while True:
                try:
                    msg = q.get(timeout=20.0)
                    write_chunk(msg)
                except queue.Empty:
                    write_chunk(": ping\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with server.state_lock:
                if q in server.sse_clients:
                    server.sse_clients.remove(q)

    def _handle_stage_tree(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
            tree = codex_bridge.spec_to_tree(body)
        except Exception as exc:
            self._send_json(400, {"error": f"对话树格式无效：{exc}"})
            return

        stage_id = uuid.uuid4().hex[:12]
        tree["serverId"] = stage_id
        with server.state_lock:
            server.save_tree(stage_id, tree)
            sel_id = tree.get("selectedId") or tree.get("rootId")
            sel_node = (tree.get("nodes") or {}).get(sel_id, {})
            server.active_state = {
                "tree_id": stage_id,
                "tree_name": tree.get("name", ""),
                "node_id": sel_id,
                "node_title": sel_node.get("title", ""),
                "query": sel_node.get("query"),
                "content": sel_node.get("content", ""),
                "path": _extract_path(tree, sel_id) if sel_id else [],
                "updated_at": time.time(),
            }

        listeners = server.broadcast_event(
            {
                "type": "tree_opened",
                "tree_id": stage_id,
                "tree": tree,
                "focus_node_id": sel_id,
            }
        )

        node_count = max(0, len(tree.get("nodes", {})) - 1)
        url = f"http://{server.bind_host}:{server.bind_port}/?mode=companion&import={stage_id}"
        self._send_json(
            200,
            {
                "id": stage_id,
                "name": tree.get("name", ""),
                "nodes": node_count,
                "selected_node_id": sel_id,
                "live_listeners": listeners,
                "url": url,
            },
        )

    def _handle_get_staged(self, stage_id: str) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        if not SAFE_ID_RE.match(stage_id):
            self._send_json(400, {"error": "无效的导入 ID"})
            return
        tree = server.load_tree(stage_id)
        if tree is None:
            self._send_json(404, {"error": "未找到对应的对话树（可能已过期）"})
            return
        self._send_json(200, tree)

    def _resolve_node_id(self, tree: dict[str, Any], hint: str | None) -> str | None:
        nodes = tree.get("nodes") or {}
        if not hint:
            return tree.get("selectedId") or tree.get("rootId")
        if hint in nodes:
            return hint
        # Prefix match on node id
        prefix_matches = [nid for nid in nodes if nid.startswith(hint)]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        # Title/query substring match
        low = hint.strip().lower()
        for nid, n in nodes.items():
            if low in str(n.get("title", "")).lower():
                return nid
        for nid, n in nodes.items():
            if low in str(n.get("query", "") or "").lower():
                return nid
        return None

    def _handle_append_node(self, tree_id: str) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(400, {"error": f"无效请求体：{exc}"})
            return

        query = str(body.get("query") or body.get("question") or "").strip()
        content = str(body.get("content") or body.get("answer") or "").strip()
        if not query or not content:
            self._send_json(400, {"error": "query 与 content 均为必填字段"})
            return
        title = str(body.get("title") or "").strip() or _short_title(query)
        focus = bool(body.get("focus", True))
        parent_hint = body.get("parent_id")

        with server.state_lock:
            target_tid = tree_id
            if target_tid == "active":
                target_tid = str(server.active_state.get("tree_id") or "")
            tree = server.load_tree(target_tid) if target_tid else None

            # Fallback: if browser active tree wasn't created via server yet, push a live event for browser-local tree
            if tree is None:
                if target_tid and target_tid == server.active_state.get("tree_id"):
                    parent_id = str(parent_hint or server.active_state.get("node_id") or "")
                    new_id = str(uuid.uuid4())
                    new_node = {
                        "id": new_id,
                        "parentId": parent_id,
                        "query": query,
                        "content": content,
                        "title": title,
                        "children": [],
                        "createdAt": int(time.time() * 1000),
                    }
                    listeners = server.broadcast_event(
                        {
                            "type": "node_appended",
                            "tree_id": target_tid,
                            "parent_id": parent_id,
                            "node": new_node,
                            "focus": focus,
                        }
                    )
                    self._send_json(
                        200,
                        {
                            "tree_id": target_tid,
                            "parent_id": parent_id,
                            "node_id": new_id,
                            "title": title,
                            "live_listeners": listeners,
                            "url": f"http://{server.bind_host}:{server.bind_port}/?mode=companion",
                        },
                    )
                    return
                self._send_json(404, {"error": f"未找到对话树 {tree_id}，请先调用 open_tree_in_shuwen 创建树"})
                return

            if not parent_hint:
                if server.active_state.get("tree_id") == target_tid and server.active_state.get("node_id"):
                    parent_hint = server.active_state["node_id"]
                else:
                    parent_hint = tree.get("selectedId") or tree.get("rootId")

            parent_id = self._resolve_node_id(tree, str(parent_hint))
            if not parent_id:
                self._send_json(404, {"error": f"在对话树 {target_tid} 中未找到父节点：{parent_hint}"})
                return

            new_id = str(uuid.uuid4())
            new_node = {
                "id": new_id,
                "parentId": parent_id,
                "query": query,
                "content": content,
                "title": title,
                "children": [],
                "createdAt": int(time.time() * 1000),
            }
            tree["nodes"][new_id] = new_node
            tree["nodes"][parent_id].setdefault("children", []).append(new_id)
            if focus:
                tree["selectedId"] = new_id
                server.active_state = {
                    "tree_id": target_tid,
                    "tree_name": tree.get("name", ""),
                    "node_id": new_id,
                    "node_title": title,
                    "query": query,
                    "content": content,
                    "path": _extract_path(tree, new_id),
                    "updated_at": time.time(),
                }
            server.save_tree(target_tid, tree)

        listeners = server.broadcast_event(
            {
                "type": "node_appended",
                "tree_id": target_tid,
                "parent_id": parent_id,
                "node": new_node,
                "focus": focus,
            }
        )
        self._send_json(
            200,
            {
                "tree_id": target_tid,
                "parent_id": parent_id,
                "node_id": new_id,
                "title": title,
                "live_listeners": listeners,
                "url": f"http://{server.bind_host}:{server.bind_port}/?mode=companion&import={target_tid}",
            },
        )

    def _handle_focus_node(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(400, {"error": f"无效请求体：{exc}"})
            return

        query_hint = str(body.get("node_id") or body.get("query") or body.get("title") or "").strip()
        if not query_hint:
            self._send_json(400, {"error": "请提供 node_id 或关键词"})
            return

        with server.state_lock:
            tree_id = str(body.get("tree_id") or server.active_state.get("tree_id") or "").strip()
            tree = server.load_tree(tree_id) if tree_id else None
            resolved_id = self._resolve_node_id(tree, query_hint) if tree else query_hint
            if tree and not resolved_id:
                self._send_json(404, {"error": f"未在对话树「{tree.get('name', tree_id)}」中找到匹配节点：{query_hint}"})
                return
            if tree and resolved_id:
                tree["selectedId"] = resolved_id
                server.save_tree(tree_id, tree)
                node = tree["nodes"][resolved_id]
                server.active_state = {
                    "tree_id": tree_id,
                    "tree_name": tree.get("name", ""),
                    "node_id": resolved_id,
                    "node_title": node.get("title", ""),
                    "query": node.get("query"),
                    "content": node.get("content", ""),
                    "path": _extract_path(tree, resolved_id),
                    "updated_at": time.time(),
                }

        listeners = server.broadcast_event(
            {
                "type": "focus_node",
                "tree_id": tree_id,
                "node_id": resolved_id,
                "hint": query_hint,
            }
        )
        self._send_json(
            200,
            {
                "tree_id": tree_id,
                "node_id": resolved_id,
                "node_title": server.active_state.get("node_title", ""),
                "live_listeners": listeners,
            },
        )

    def _handle_set_active(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(400, {"error": f"无效请求体：{exc}"})
            return
        with server.state_lock:
            server.active_state = {
                "tree_id": str(body.get("tree_id") or ""),
                "tree_name": str(body.get("tree_name") or ""),
                "node_id": str(body.get("node_id") or ""),
                "node_title": str(body.get("node_title") or ""),
                "query": body.get("query"),
                "content": str(body.get("content") or ""),
                "path": body.get("path") if isinstance(body.get("path"), list) else [],
                "children": body.get("children") if isinstance(body.get("children"), list) else [],
                "updated_at": time.time(),
            }
        self._send_json(200, {"status": "ok"})

    def _handle_get_active(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        with server.state_lock:
            if not server.active_state or not server.active_state.get("node_id"):
                self._send_json(404, {"error": "当前树问中尚未选中任何节点，请先在右侧树问中打开一棵树并点击节点"})
                return
            state = dict(server.active_state)
        self._send_json(200, state)

    def _handle_get_node_context(self, tree_id: str, node_id: str) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        with server.state_lock:
            tree = server.load_tree(tree_id)
            if tree is not None:
                resolved = self._resolve_node_id(tree, node_id)
                if not resolved:
                    self._send_json(404, {"error": f"未在树 {tree_id} 中找到节点 {node_id}"})
                    return
                node = tree["nodes"][resolved]
                children = [
                    {"id": cid, "title": tree["nodes"][cid].get("title", "")}
                    for cid in node.get("children", [])
                    if cid in tree["nodes"]
                ]
                self._send_json(
                    200,
                    {
                        "tree_id": tree_id,
                        "tree_name": tree.get("name", ""),
                        "node_id": resolved,
                        "node_title": node.get("title", ""),
                        "query": node.get("query"),
                        "content": node.get("content", ""),
                        "path": _extract_path(tree, resolved),
                        "children": children,
                    },
                )
                return
            if server.active_state.get("tree_id") == tree_id and (
                server.active_state.get("node_id") == node_id
                or str(server.active_state.get("node_id", "")).startswith(node_id)
            ):
                self._send_json(200, dict(server.active_state))
                return
        self._send_json(404, {"error": f"未找到树 {tree_id} 的节点 {node_id}"})

    def _handle_codex_sessions(self, query_str: str) -> None:
        params = parse_qs(query_str)
        try:
            limit = int(params.get("limit", ["30"])[0])
        except ValueError:
            limit = 30
        limit = max(1, min(limit, 100))
        sessions = codex_bridge.list_codex_sessions(limit=limit)
        self._send_json(200, {"sessions": sessions})

    def _handle_codex_session_tree(self, session_id: str) -> None:
        if not session_id or (
            session_id != "latest" and not SAFE_ID_RE.match(session_id)
        ):
            self._send_json(400, {"error": "无效的 Codex 会话 ID"})
            return
        try:
            tree = codex_bridge.codex_session_to_tree(
                session_id=session_id,
                skip_trailing_unanswered=False,
            )
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
            return
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, tree)

    def _proxy_v1(self, method: str) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        if not server.upstream_url or not server.upstream_host or not server.upstream_port:
            self._send_json(
                503,
                {
                    "error": {
                        "message": "当前以无反代模式启动（--upstream none），请在页面右上角「模型设置」中配置你的 OpenAI 兼容 API 地址与密钥。",
                        "type": "upstream_disabled",
                    }
                },
            )
            return

        content_length = int(self.headers.get("Content-Length", "0") or "0")
        req_body = self.rfile.read(content_length) if content_length > 0 else None

        forward_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP_BY_HOP_HEADERS or lk in (
                "origin",
                "referer",
                "accept-encoding",
            ):
                continue
            forward_headers[k] = v
        forward_headers["Accept-Encoding"] = "identity"
        if req_body is not None:
            forward_headers["Content-Length"] = str(len(req_body))

        target_path = f"{server.upstream_base_path}{self.path}"
        conn: http.client.HTTPConnection | None = None
        try:
            conn_cls = (
                http.client.HTTPSConnection
                if server.upstream_scheme == "https"
                else http.client.HTTPConnection
            )
            conn = conn_cls(server.upstream_host, server.upstream_port, timeout=300.0)
            conn.connect()
            if conn.sock is not None:
                try:
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            conn.request(method, target_path, body=req_body, headers=forward_headers)
            resp = conn.getresponse()

            content_type = resp.getheader("Content-Type", "")
            is_sse = "text/event-stream" in content_type.lower()
            upstream_length = resp.getheader("Content-Length")
            use_chunked = is_sse or upstream_length is None

            self.send_response(resp.status, resp.reason)
            self._send_cors_headers()
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in HOP_BY_HOP_HEADERS or lk == "content-length":
                    continue
                self.send_header(k, v)

            if use_chunked:
                self.send_header("Transfer-Encoding", "chunked")
                if is_sse:
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                while True:
                    chunk = resp.read1(1024)
                    if not chunk:
                        break
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                    self.wfile.write(chunk)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                body = resp.read()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            self._send_json(
                502,
                {
                    "error": {
                        "message": (
                            f"无法连接本地上游服务 ({server.upstream_url})，"
                            f"请确认服务已启动，或在右上角「模型设置」中改用其他 API。详情: {exc}"
                        ),
                        "type": "upstream_unavailable",
                    }
                },
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def do_OPTIONS(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path.startswith("/v1/") or path.startswith("/api/"):
            self.send_response(204)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html", "/shuwen", "/shuwen.html"):
            self._serve_html()
            return
        if path == "/health":
            server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
            with server.state_lock:
                sse_count = len(server.sse_clients)
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "shuwen-chat",
                    "upstream": server.upstream_url,
                    "upstream_ok": self._check_upstream_health(),
                    "codex_available": codex_bridge.has_codex_sessions(),
                    "live_listeners": sse_count,
                },
            )
            return
        if path in ("/codex-lb", "/upstream-dashboard"):
            server = self.server  # type: ignore[assignment]
            if not server.upstream_url:
                self._send_json(404, {"error": "未配置本地上游服务"})
                return
            dest = (
                f"{server.upstream_url}/accounts"
                if path == "/codex-lb"
                else server.upstream_url
            )
            self.send_response(302)
            self.send_header("Location", dest)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/events":
            self._handle_sse_events()
            return
        if path == "/api/companion/active":
            self._handle_get_active()
            return
        if path.startswith("/api/companion/trees/") and "/node/" in path:
            rest = path[len("/api/companion/trees/") :]
            tid, nid = rest.split("/node/", 1)
            self._handle_get_node_context(tid.strip("/"), nid.strip("/"))
            return
        if path.startswith("/api/trees/staged/"):
            stage_id = path[len("/api/trees/staged/") :].strip("/")
            self._handle_get_staged(stage_id)
            return
        if path == "/api/codex/sessions":
            self._handle_codex_sessions(parsed.query)
            return
        if path.startswith("/api/codex/session/"):
            sid = path[len("/api/codex/session/") :].strip("/")
            self._handle_codex_session_tree(sid)
            return
        if path.startswith("/v1/"):
            self._proxy_v1("GET")
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send_json(404, {"error": f"Not found: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/trees/stage":
            self._handle_stage_tree()
            return
        if path == "/api/companion/active":
            self._handle_set_active()
            return
        if path == "/api/companion/focus":
            self._handle_focus_node()
            return
        if path.startswith("/api/companion/trees/") and path.endswith("/nodes"):
            tid = path[len("/api/companion/trees/") : -len("/nodes")].strip("/")
            self._handle_append_node(tid)
            return
        if path.startswith("/v1/"):
            self._proxy_v1("POST")
            return
        self._send_json(404, {"error": f"Not found: {path}"})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="树问（Shuwen）本地服务：分支对话界面、Codex 实时伴侣 SSE 推送与 OpenAI 兼容反代"
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("SHUWEN_HOST", "127.0.0.1"),
        help="监听地址（默认 127.0.0.1）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("SHUWEN_PORT", "2456")),
        help="监听端口（默认 2456）",
    )
    parser.add_argument(
        "--upstream",
        default=os.environ.get("SHUWEN_UPSTREAM", "http://127.0.0.1:2455"),
        help="上游 OpenAI 兼容服务地址，如 codex-lb (http://127.0.0.1:2455)、Ollama (http://127.0.0.1:11434)，或传 none 禁用反代",
    )
    args = parser.parse_args()

    httpd = ShuwenHTTPServer(
        (args.host, args.port),
        ShuwenHandler,
        upstream_url=args.upstream,
        html_path=HTML_PATH,
        staged_dir=STAGED_DIR,
    )
    upstream_desc = httpd.upstream_url or "none (direct API mode)"
    sys.stderr.write(
        f"[shuwen] Listening on http://{args.host}:{args.port} -> upstream {upstream_desc}\n"
    )
    sys.stderr.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
