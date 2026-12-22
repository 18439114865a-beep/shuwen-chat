#!/usr/bin/env python3
"""
树问（Shuwen）· Codex 实时伴侣本地服务（零外部依赖）

核心能力：
1. 托管树状伴侣导航页面 (shuwen.html)
2. Codex 实时伴侣接口：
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
import codex_watcher  # noqa: E402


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
        self.pinned_nodes: list[dict[str, Any]] = []
        self.session_trees: dict[str, str] = {}
        self.last_manual_append_at: float = 0.0
        self._load_session_map()
        self.watcher = codex_watcher.CodexAutoWatcher(self.handle_codex_turn)

        super().__init__(server_address, handler_cls)

    def _load_session_map(self) -> None:
        files = sorted(self.staged_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for fp in files:
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            sid = str(doc.get("codexSessionId") or (doc.get("source") or {}).get("sessionId") or "").strip()
            if sid:
                self.session_trees[sid] = fp.stem

    def find_tree_for_session(self, session_id: str) -> tuple[str | None, dict[str, Any] | None]:
        sid = (session_id or "").strip()
        if not sid:
            return None, None
        tid = self.session_trees.get(sid)
        if tid:
            tr = self.load_tree(tid)
            if tr is not None:
                return tid, tr
            self.session_trees.pop(sid, None)
        return None, None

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
        sid = str(tree.get("codexSessionId") or (tree.get("source") or {}).get("sessionId") or "").strip()
        if sid:
            self.session_trees[sid] = tree_id
        out_path = self.staged_dir / f"{tree_id}.json"
        out_path.write_text(
            json.dumps(tree, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.prune_staged(keep=60)

    @staticmethod
    def _turn_sig(query: Any, answer: Any) -> tuple[str, str]:
        return (str(query or "").strip()[:200], str(answer or "").strip()[:200])

    @classmethod
    def _backfill_missing_turns(cls, tree: dict[str, Any], turns: list[tuple[str, str]]) -> int:
        nodes = tree.get("nodes") or {}
        root_id = tree.get("rootId")
        if not root_id or root_id not in nodes:
            return 0
        sig_to_id = {
            cls._turn_sig(n.get("query"), n.get("content")): nid
            for nid, n in nodes.items()
            if n.get("parentId")
        }
        cursor = root_id
        added = 0
        now_ms = int(time.time() * 1000)
        for tq, ta in turns:
            tq_s, ta_s = str(tq or "").strip(), str(ta or "").strip()
            if not tq_s or not ta_s:
                continue
            sig = cls._turn_sig(tq_s, ta_s)
            if sig in sig_to_id:
                cursor = sig_to_id[sig]
                continue
            _, _, clean_t = codex_watcher.extract_citation(tq_s)
            nid = str(uuid.uuid4())
            nodes[nid] = {
                "id": nid,
                "parentId": cursor,
                "query": tq_s,
                "content": ta_s,
                "title": _short_title(clean_t),
                "children": [],
                "createdAt": now_ms + added,
            }
            nodes[cursor].setdefault("children", []).append(nid)
            sig_to_id[sig] = nid
            cursor = nid
            added += 1
        if added:
            tree["selectedId"] = cursor
        return added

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

    def handle_codex_turn(self, ev: dict[str, Any]) -> None:
        query = str(ev.get("query") or "").strip()
        answer = str(ev.get("answer") or "").strip()
        if not query or not answer:
            return
        title = _short_title(str(ev.get("title_source") or query))
        sid = str(ev.get("session_id") or "").strip()
        cited_tid = str(ev.get("cited_tree_id") or "").strip()
        cited_nid = str(ev.get("cited_node_id") or "").strip()
        with self.state_lock:
            if time.time() - self.last_manual_append_at < 8.0:
                if str(self.active_state.get("content") or "").strip()[:120] == answer[:120]:
                    return
            target_tid, tree, parent_hint = "", None, ""
            if cited_tid:
                target_tid, parent_hint = cited_tid, cited_nid
                tree = self.load_tree(target_tid)
            elif sid:
                found_tid, found_tree = self.find_tree_for_session(sid)
                if found_tid and found_tree is not None:
                    target_tid, tree = found_tid, found_tree
                    if self.active_state.get("tree_id") == target_tid and self.active_state.get("node_id"):
                        parent_hint = str(self.active_state["node_id"])
                    else:
                        parent_hint = str(tree.get("selectedId") or tree.get("rootId") or "")
            else:
                target_tid = str(self.active_state.get("tree_id") or "")
                parent_hint = str(self.active_state.get("node_id") or "")
                tree = self.load_tree(target_tid) if target_tid else None

            all_turns = ev.get("all_turns") if isinstance(ev.get("all_turns"), list) else []
            if tree is not None:
                nodes = tree.get("nodes") or {}
                backfilled = self._backfill_missing_turns(tree, all_turns[:-1]) if len(all_turns) > 1 else 0
                pid = parent_hint if parent_hint in nodes else next((k for k in nodes if parent_hint and k.startswith(parent_hint)), None)
                pid = pid or tree.get("selectedId") or tree.get("rootId")
                existing_cur = next((k for k, n in nodes.items() if n.get("parentId") and self._turn_sig(n.get("query"), n.get("content")) == self._turn_sig(query, answer)), None)
                if existing_cur:
                    new_id, new_node = existing_cur, nodes[existing_cur]
                else:
                    new_id = str(uuid.uuid4())
                    new_node = {"id": new_id, "parentId": pid, "query": query, "content": answer, "title": title, "children": [], "createdAt": int(time.time() * 1000)}
                    nodes[new_id] = new_node
                    nodes[pid].setdefault("children", []).append(new_id)
                tree["selectedId"] = new_id
                self.active_state = {"tree_id": target_tid, "tree_name": tree.get("name", ""), "node_id": new_id, "node_title": new_node.get("title", title), "query": query, "content": answer, "path": _extract_path(tree, new_id), "updated_at": time.time()}
                self.save_tree(target_tid, tree)
                if backfilled:
                    ev_payload = {"type": "tree_opened", "tree_id": target_tid, "tree": tree, "focus_node_id": new_id, "source": "auto"}
                else:
                    ev_payload = {"type": "node_appended", "tree_id": target_tid, "parent_id": pid, "node": new_node, "focus": True, "source": "auto"}
            elif not sid and target_tid and target_tid == self.active_state.get("tree_id") and parent_hint:
                new_id = str(uuid.uuid4())
                new_node = {"id": new_id, "parentId": parent_hint, "query": query, "content": answer, "title": title, "children": [], "createdAt": int(time.time() * 1000)}
                self.active_state = {**self.active_state, "node_id": new_id, "node_title": title, "query": query, "content": answer, "updated_at": time.time()}
                ev_payload = {"type": "node_appended", "tree_id": target_tid, "parent_id": parent_hint, "node": new_node, "focus": True, "source": "auto"}
            else:
                stage_id = uuid.uuid4().hex[:12]
                turns_to_use = all_turns if all_turns else [(query, answer)]
                root_id = str(uuid.uuid4())
                tree = {"name": str(ev.get("session_title") or title), "rootId": root_id, "selectedId": root_id, "serverId": stage_id, "nodes": {root_id: {"id": root_id, "parentId": None, "query": None, "content": "", "title": "起点", "children": []}}}
                if sid:
                    tree["codexSessionId"] = sid
                self._backfill_missing_turns(tree, turns_to_use)
                sel_id = tree["selectedId"]
                sel_node = tree["nodes"][sel_id]
                self.save_tree(stage_id, tree)
                self.active_state = {"tree_id": stage_id, "tree_name": tree["name"], "node_id": sel_id, "node_title": sel_node.get("title", title), "query": sel_node.get("query"), "content": sel_node.get("content", ""), "path": _extract_path(tree, sel_id), "updated_at": time.time()}
                ev_payload = {"type": "tree_opened", "tree_id": stage_id, "tree": tree, "focus_node_id": sel_id, "source": "auto"}
        self.broadcast_event(ev_payload)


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
        url = f"http://{server.bind_host}:{server.bind_port}/?import={stage_id}"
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

        raw_items = body.get("nodes") if isinstance(body.get("nodes"), list) and body.get("nodes") else [body]
        items: list[dict[str, Any]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            q = str(it.get("query") or it.get("question") or it.get("title") or "").strip()
            c = str(it.get("content") or it.get("answer") or "").strip()
            if not q or not c:
                self._send_json(400, {"error": "每个节点均需包含 query 与 content"})
                return
            items.append({"query": q, "content": c, "title": str(it.get("title") or "").strip() or _short_title(q), "selected": bool(it.get("selected"))})
        if not items:
            self._send_json(400, {"error": "query 与 content 均为必填字段"})
            return
        focus = bool(body.get("focus", True))
        parent_hint = body.get("parent_id")

        with server.state_lock:
            server.last_manual_append_at = time.time()
            target_tid = tree_id
            if target_tid == "active":
                target_tid = str(server.active_state.get("tree_id") or "")
            tree = server.load_tree(target_tid) if target_tid else None

            if tree is None:
                if target_tid and target_tid == server.active_state.get("tree_id"):
                    parent_id = str(parent_hint or server.active_state.get("node_id") or "")
                    added: list[dict[str, Any]] = []
                    listeners = 0
                    for idx, it in enumerate(items):
                        nid = str(uuid.uuid4())
                        node = {"id": nid, "parentId": parent_id, "query": it["query"], "content": it["content"], "title": it["title"], "children": [], "createdAt": int(time.time() * 1000)}
                        added.append(node)
                        listeners = server.broadcast_event({"type": "node_appended", "tree_id": target_tid, "parent_id": parent_id, "node": node, "focus": focus and idx == len(items) - 1})
                    last = added[-1]
                    self._send_json(200, {"tree_id": target_tid, "parent_id": parent_id, "node_id": last["id"], "title": last["title"], "added": [{"id": n["id"], "title": n["title"]} for n in added], "live_listeners": listeners, "url": f"http://{server.bind_host}:{server.bind_port}/"})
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

            added_nodes: list[dict[str, Any]] = []
            focus_node: dict[str, Any] | None = None
            for it in items:
                nid = str(uuid.uuid4())
                node = {"id": nid, "parentId": parent_id, "query": it["query"], "content": it["content"], "title": it["title"], "children": [], "createdAt": int(time.time() * 1000)}
                tree["nodes"][nid] = node
                tree["nodes"][parent_id].setdefault("children", []).append(nid)
                added_nodes.append(node)
                if it["selected"]:
                    focus_node = node
            if focus_node is None:
                focus_node = added_nodes[-1]
            if focus:
                tree["selectedId"] = focus_node["id"]
                server.active_state = {
                    "tree_id": target_tid,
                    "tree_name": tree.get("name", ""),
                    "node_id": focus_node["id"],
                    "node_title": focus_node["title"],
                    "query": focus_node["query"],
                    "content": focus_node["content"],
                    "path": _extract_path(tree, focus_node["id"]),
                    "updated_at": time.time(),
                }
            server.save_tree(target_tid, tree)

        listeners = 0
        for node in added_nodes:
            listeners = server.broadcast_event(
                {
                    "type": "node_appended",
                    "tree_id": target_tid,
                    "parent_id": parent_id,
                    "node": node,
                    "focus": focus and node["id"] == focus_node["id"],
                }
            )
        self._send_json(
            200,
            {
                "tree_id": target_tid,
                "parent_id": parent_id,
                "node_id": focus_node["id"],
                "title": focus_node["title"],
                "added": [{"id": n["id"], "title": n["title"]} for n in added_nodes],
                "live_listeners": listeners,
                "url": f"http://{server.bind_host}:{server.bind_port}/?import={target_tid}",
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

    def _handle_get_active(self, query_str: str = "") -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        clear_pins = parse_qs(query_str).get("clear_pins", ["0"])[0] in ("1", "true", "yes")
        cleared = False
        with server.state_lock:
            pins: list[dict[str, Any]] = []
            for p in server.pinned_nodes:
                item = dict(p)
                if not item.get("path") and item.get("tree_id") and item.get("node_id"):
                    tr = server.load_tree(item["tree_id"])
                    if tr and item["node_id"] in (tr.get("nodes") or {}):
                        item["path"] = _extract_path(tr, item["node_id"])
                pins.append(item)
            if (not server.active_state or not server.active_state.get("node_id")) and not pins:
                self._send_json(404, {"error": "当前树问中尚未选中或标记任何节点，请先在右侧树问中点选或点击 📌 标记节点"})
                return
            state = dict(server.active_state) if server.active_state else {}
            state["pinned_nodes"] = pins
            state["pinned_count"] = len(pins)
            if clear_pins and server.pinned_nodes:
                server.pinned_nodes = []
                cleared = True
        if cleared:
            server.broadcast_event({"type": "pins_changed", "pins": []})
        self._send_json(200, state)

    def _handle_get_pins(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        with server.state_lock:
            pins = [dict(p) for p in server.pinned_nodes]
        self._send_json(200, {"pins": pins})

    def _handle_set_pins(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(400, {"error": f"无效请求体：{exc}"})
            return
        raw_pins = [] if body.get("action") == "clear" else body.get("pins")
        if not isinstance(raw_pins, list):
            self._send_json(400, {"error": "pins 必须是数组"})
            return
        cleaned: list[dict[str, Any]] = []
        for p in raw_pins[:20]:
            if not isinstance(p, dict) or not p.get("node_id"):
                continue
            cleaned.append({
                "tree_id": str(p.get("tree_id") or ""),
                "tree_name": str(p.get("tree_name") or ""),
                "node_id": str(p.get("node_id") or ""),
                "node_title": str(p.get("node_title") or ""),
                "query": p.get("query"),
                "content": str(p.get("content") or ""),
                "path": p.get("path") if isinstance(p.get("path"), list) else [],
            })
        with server.state_lock:
            server.pinned_nodes = cleaned
        sys.stderr.write(f"[shuwen] pins updated: {len(cleaned)}\n")
        sys.stderr.flush()
        server.broadcast_event({"type": "pins_changed", "pins": cleaned})
        self._send_json(200, {"pins": cleaned, "count": len(cleaned)})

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
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        real_sid = str((tree.get("source") or {}).get("sessionId") or "").strip()
        with server.state_lock:
            existing_tid, _ = server.find_tree_for_session(real_sid) if real_sid else (None, None)
            stage_id = existing_tid or uuid.uuid4().hex[:12]
            tree["serverId"] = stage_id
            if real_sid:
                tree["codexSessionId"] = real_sid
            server.save_tree(stage_id, tree)
        self._send_json(200, tree)

    def _handle_sync_latest_codex(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        sessions = codex_bridge.list_codex_sessions(limit=15)
        picked = None
        for s in sessions:
            try:
                sid, title, path = codex_bridge.find_rollout_file(s["id"])
                turns = codex_watcher.parse_completed_turns(path)
                if turns:
                    picked = (sid, title, turns)
                    break
            except Exception:
                continue
        if not picked:
            self._send_json(404, {"error": "未找到包含有效问答的 Codex 对话"})
            return
        sid, title, turns = picked
        with server.state_lock:
            tid, tree = server.find_tree_for_session(sid)
            if tree is None:
                tid = uuid.uuid4().hex[:12]
                root_id = str(uuid.uuid4())
                tree = {"name": title or _short_title(turns[0][0]), "rootId": root_id, "selectedId": root_id, "serverId": tid, "codexSessionId": sid, "nodes": {root_id: {"id": root_id, "parentId": None, "query": None, "content": "", "title": "起点", "children": []}}}
            added = server._backfill_missing_turns(tree, turns)
            sel_id = tree.get("selectedId") or tree["rootId"]
            sel_node = tree["nodes"].get(sel_id, {})
            server.save_tree(tid, tree)
            server.active_state = {"tree_id": tid, "tree_name": tree.get("name", ""), "node_id": sel_id, "node_title": sel_node.get("title", ""), "query": sel_node.get("query"), "content": sel_node.get("content", ""), "path": _extract_path(tree, sel_id), "updated_at": time.time()}
        server.broadcast_event({"type": "tree_opened", "tree_id": tid, "tree": tree, "focus_node_id": sel_id, "source": "sync"})
        self._send_json(200, {"tree": tree, "added": added, "total_turns": len(turns)})

    def do_OPTIONS(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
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
                    "service": "shuwen-companion",
                    "codex_available": codex_bridge.has_codex_sessions(),
                    "live_listeners": sse_count,
                    "auto_follow": server.watcher.enabled,
                },
            )
            return
        if path == "/api/events":
            self._handle_sse_events()
            return
        if path == "/api/companion/autofollow":
            server = self.server  # type: ignore[assignment]
            self._send_json(200, server.watcher.status())
            return
        if path == "/api/companion/pins":
            self._handle_get_pins()
            return
        if path == "/api/companion/active":
            self._handle_get_active(parsed.query)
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
        if path == "/api/codex/sync-latest":
            self._handle_sync_latest_codex()
            return
        if path == "/api/codex/sessions":
            self._handle_codex_sessions(parsed.query)
            return
        if path.startswith("/api/codex/session/"):
            sid = path[len("/api/codex/session/") :].strip("/")
            self._handle_codex_session_tree(sid)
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
        if path == "/api/companion/pins":
            self._handle_set_pins()
            return
        if path == "/api/companion/autofollow":
            server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"error": f"无效请求体：{exc}"})
                return
            enabled = server.watcher.set_enabled(bool(body.get("enabled", True)))
            server.broadcast_event({"type": "autofollow", "enabled": enabled})
            self._send_json(200, server.watcher.status())
            return
        if path == "/api/companion/focus":
            self._handle_focus_node()
            return
        if path.startswith("/api/companion/trees/") and path.endswith("/nodes"):
            tid = path[len("/api/companion/trees/") : -len("/nodes")].strip("/")
            self._handle_append_node(tid)
            return
        self._send_json(404, {"error": f"Not found: {path}"})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="树问（Shuwen）Codex 实时伴侣本地服务（SSE 实时建树、引用上下文与反向定位）"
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
    parser.add_argument("--upstream", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    httpd = ShuwenHTTPServer(
        (args.host, args.port),
        ShuwenHandler,
        html_path=HTML_PATH,
        staged_dir=STAGED_DIR,
    )
    httpd.watcher.start()
    sys.stderr.write(
        f"[shuwen] Companion server listening on http://{args.host}:{args.port} (auto-follow: on)\n"
    )
    sys.stderr.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.watcher.stop()
        httpd.server_close()


if __name__ == "__main__":
    main()
