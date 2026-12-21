#!/usr/bin/env python3
"""
树问（Shuwen）· 零依赖本地服务与通用 OpenAI 兼容反代

支持三种运行模式：
1. 对接本地代理（如 codex-lb / Ollama / LM Studio / vLLM / One-API）：
   python server.py --upstream http://127.0.0.1:2455   # 默认，对接 codex-lb
   python server.py --upstream http://127.0.0.1:11434  # 对接 Ollama
2. 无本地反代模式（浏览器直接填任意 OpenAI / DeepSeek / OpenRouter API Key，仍可使用 Codex 导入与 Skill）：
   python server.py --upstream none
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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

    def prune_staged(self, keep: int = 50) -> None:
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

    def _send_json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def _read_json_body(self) -> dict:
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

    def _handle_stage_tree(self) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        try:
            body = self._read_json_body()
            tree = codex_bridge.spec_to_tree(body)
        except Exception as exc:
            self._send_json(400, {"error": f"对话树格式无效：{exc}"})
            return

        stage_id = uuid.uuid4().hex[:12]
        out_path = server.staged_dir / f"{stage_id}.json"
        out_path.write_text(
            json.dumps(tree, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        server.prune_staged(keep=50)

        node_count = max(0, len(tree.get("nodes", {})) - 1)
        url = f"http://{server.bind_host}:{server.bind_port}/?import={stage_id}"
        self._send_json(
            200,
            {
                "id": stage_id,
                "name": tree.get("name", ""),
                "nodes": node_count,
                "url": url,
            },
        )

    def _handle_get_staged(self, stage_id: str) -> None:
        server: ShuwenHTTPServer = self.server  # type: ignore[assignment]
        if not SAFE_ID_RE.match(stage_id):
            self._send_json(400, {"error": "无效的导入 ID"})
            return
        path = server.staged_dir / f"{stage_id}.json"
        if not path.is_file():
            self._send_json(404, {"error": "未找到对应的导入对话树（可能已过期）"})
            return
        try:
            tree = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self._send_json(500, {"error": f"读取对话树失败：{exc}"})
            return
        self._send_json(200, tree)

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
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "shuwen-chat",
                    "upstream": server.upstream_url,
                    "upstream_ok": self._check_upstream_health(),
                    "codex_available": codex_bridge.has_codex_sessions(),
                },
            )
            return
        if path == "/upstream-dashboard":
            server = self.server  # type: ignore[assignment]
            if not server.upstream_url:
                self._send_json(404, {"error": "未配置本地上游服务"})
                return
            self.send_response(302)
            self.send_header("Location", server.upstream_url)
            self.send_header("Content-Length", "0")
            self.end_headers()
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
        if path.startswith("/v1/"):
            self._proxy_v1("POST")
            return
        self._send_json(404, {"error": f"Not found: {path}"})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="树问（Shuwen）本地服务：托管分支对话界面、OpenAI 兼容同源反代与 Codex 会话桥接"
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
