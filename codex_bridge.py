#!/usr/bin/env python3
"""
Codex <-> 树问（Shuwen）跨平台桥接工具（模块 + CLI）

功能：
1. 读取本机 ~/.codex/session_index.jsonl 与 ~/.codex/sessions/ 下的 Codex 对话记录
2. 清洗 AGENTS.md 注入指令与中间 commentary 播报，转为干净的树问 JSON
3. 将简洁的嵌套分支 JSON 编译为多分支树问 JSON
4. 自动确保本地树问服务运行，推送对话树并可选在浏览器中打开
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from typing import Any

CODEX_DIR = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
SESSIONS_DIR = CODEX_DIR / "sessions"
SESSION_INDEX_PATH = CODEX_DIR / "session_index.jsonl"
APP_DIR = Path(__file__).resolve().parent
DEFAULT_SHUWEN_URL = os.environ.get("SHUWEN_URL", "http://127.0.0.1:2456").rstrip("/")

SYSTEM_USER_PREFIXES = (
    "# AGENTS.md instructions",
    "<INSTRUCTIONS>",
    "<environment_context>",
    "<app-context>",
    "<permissions instructions>",
    "<collaboration_mode>",
    "<turn_aborted>",
    "<skill>",
    "<user_instructions>",
)

DIRECTIVE_LINE_RE = re.compile(r"^\s*::[a-zA-Z0-9_-]+\{.*\}\s*$")


def has_codex_sessions() -> bool:
    if not SESSIONS_DIR.is_dir():
        return False
    try:
        next(SESSIONS_DIR.rglob("rollout-*.jsonl"))
        return True
    except StopIteration:
        return False


def _short_title(text: str, limit: int = 24) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return "新节点"
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _is_system_injected_user_text(text: str) -> bool:
    stripped = (text or "").lstrip()
    if not stripped:
        return True
    return any(stripped.startswith(prefix) for prefix in SYSTEM_USER_PREFIXES)


def _clean_assistant_text(text: str) -> str:
    lines = [
        line for line in (text or "").splitlines() if not DIRECTIVE_LINE_RE.match(line)
    ]
    return "\n".join(lines).strip()


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    has_image = False
    for item in content:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype in ("input_text", "output_text", "text"):
            t = item.get("text")
            if isinstance(t, str) and t:
                parts.append(t)
        elif itype in ("input_image", "image", "image_url"):
            has_image = True
    text = "\n".join(parts).strip()
    if has_image and not text:
        return "[附图提问]"
    if has_image and "[附图]" not in text:
        return f"{text}\n\n[附带图片]"
    return text


def _build_rollout_index() -> dict[str, Path]:
    mapping: dict[str, Path] = {}
    if not SESSIONS_DIR.is_dir():
        return mapping
    for path in SESSIONS_DIR.rglob("rollout-*.jsonl"):
        m = re.search(
            r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$",
            path.stem,
        )
        if m:
            mapping[m.group(1)] = path
    return mapping


def _load_session_titles() -> dict[str, dict[str, str]]:
    titles: dict[str, dict[str, str]] = {}
    if not SESSION_INDEX_PATH.is_file():
        return titles
    try:
        with SESSION_INDEX_PATH.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                sid = obj.get("id")
                if not isinstance(sid, str) or not sid:
                    continue
                titles[sid] = {
                    "id": sid,
                    "title": str(obj.get("thread_name") or "").strip(),
                    "updated_at": str(obj.get("updated_at") or "").strip(),
                }
    except OSError:
        pass
    return titles


def list_codex_sessions(limit: int = 30) -> list[dict[str, Any]]:
    rollouts = _build_rollout_index()
    titles = _load_session_titles()
    items: list[dict[str, Any]] = []
    for sid, path in rollouts.items():
        meta = titles.get(sid, {})
        try:
            stat = path.stat()
            mtime = stat.st_mtime
            size = stat.st_size
        except OSError:
            continue
        items.append(
            {
                "id": sid,
                "title": meta.get("title") or path.stem,
                "updated_at": meta.get("updated_at") or "",
                "mtime": mtime,
                "size": size,
            }
        )
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items[: max(1, limit)]


def find_rollout_file(session_id: str = "latest") -> tuple[str, str, Path]:
    rollouts = _build_rollout_index()
    titles = _load_session_titles()
    if not rollouts:
        raise FileNotFoundError(f"未找到任何 Codex 会话记录（目录：{SESSIONS_DIR}）")

    if not session_id or session_id == "latest":
        latest_sid, latest_path = max(
            rollouts.items(), key=lambda kv: kv[1].stat().st_mtime
        )
        title = titles.get(latest_sid, {}).get("title") or "Codex 对话"
        return latest_sid, title, latest_path

    if session_id in rollouts:
        path = rollouts[session_id]
        title = titles.get(session_id, {}).get("title") or "Codex 对话"
        return session_id, title, path

    matches = [sid for sid in rollouts if sid.startswith(session_id)]
    if len(matches) == 1:
        sid = matches[0]
        return sid, titles.get(sid, {}).get("title") or "Codex 对话", rollouts[sid]

    raise FileNotFoundError(f"未找到匹配的 Codex 会话 ID: {session_id}")


def parse_codex_turns(
    rollout_path: Path, skip_trailing_unanswered: bool = True
) -> list[tuple[str, str]]:
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    with rollout_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("type") != "response_item":
                continue
            pl = obj.get("payload")
            if not isinstance(pl, dict) or pl.get("type") != "message":
                continue
            role = pl.get("role")
            if role == "user":
                text = _extract_content_text(pl.get("content"))
                if _is_system_injected_user_text(text):
                    continue
                if (
                    current is not None
                    and not current["finals"]
                    and not current["others"]
                    and current["query"] == text
                ):
                    continue
                if current is not None:
                    turns.append(current)
                current = {"query": text, "finals": [], "others": []}
            elif role == "assistant":
                text = _clean_assistant_text(_extract_content_text(pl.get("content")))
                if not text or current is None:
                    continue
                phase = pl.get("phase")
                if phase == "commentary":
                    current["others"].append(text)
                else:
                    current["finals"].append(text)

    if current is not None:
        turns.append(current)

    result: list[tuple[str, str]] = []
    for idx, turn in enumerate(turns):
        query = turn["query"].strip()
        if turn["finals"]:
            answer = "\n\n".join(turn["finals"]).strip()
        elif turn["others"]:
            answer = turn["others"][-1].strip()
        else:
            answer = ""

        is_last = idx == len(turns) - 1
        if not answer:
            if skip_trailing_unanswered and is_last:
                continue
            answer = "（该轮对话尚未生成回答或已被中断）"
        result.append((query, answer))

    return result


def codex_session_to_tree(
    session_id: str = "latest",
    skip_trailing_unanswered: bool = True,
    system_prompt: str = "",
) -> dict[str, Any]:
    sid, title, path = find_rollout_file(session_id)
    turns = parse_codex_turns(path, skip_trailing_unanswered=skip_trailing_unanswered)
    if not turns:
        raise ValueError(f"会话「{title}」中没有可导入的问答内容")

    root_id = str(uuid.uuid4())
    nodes: dict[str, dict[str, Any]] = {
        root_id: {
            "id": root_id,
            "parentId": None,
            "query": None,
            "content": system_prompt,
            "title": "起点",
            "children": [],
        }
    }
    parent_id = root_id
    for query, answer in turns:
        nid = str(uuid.uuid4())
        nodes[nid] = {
            "id": nid,
            "parentId": parent_id,
            "query": query,
            "content": answer,
            "title": _short_title(query),
            "children": [],
        }
        nodes[parent_id]["children"].append(nid)
        parent_id = nid

    return {
        "name": title or _short_title(turns[0][0]),
        "rootId": root_id,
        "selectedId": parent_id,
        "nodes": nodes,
        "source": {"type": "codex", "sessionId": sid},
    }


def spec_to_tree(spec: dict[str, Any]) -> dict[str, Any]:
    """
    Convert either:
    - raw Shuwen / InferTree JSON ({rootId, nodes: {id: ...}}), OR
    - nested branch spec ({name, system?, nodes: [{title?, query, content, selected?, children?: [...]}]})
    into a valid Shuwen JSON tree.
    """
    if not isinstance(spec, dict):
        raise ValueError("输入 JSON 必须是对象")

    if isinstance(spec.get("rootId"), str) and isinstance(spec.get("nodes"), dict):
        return spec

    raw_children = spec.get("nodes") or spec.get("children") or []
    if not isinstance(raw_children, list) or not raw_children:
        raise ValueError("分支规格 JSON 必须包含非空的 nodes 数组")

    root_id = str(uuid.uuid4())
    nodes: dict[str, dict[str, Any]] = {
        root_id: {
            "id": root_id,
            "parentId": None,
            "query": None,
            "content": str(spec.get("system") or ""),
            "title": "起点",
            "children": [],
        }
    }
    selected_id: str | None = None
    first_node_id: str | None = None

    def walk(items: list[Any], parent_id: str) -> None:
        nonlocal selected_id, first_node_id
        for item in items:
            if not isinstance(item, dict):
                continue
            query = str(
                item.get("query") or item.get("question") or item.get("title") or ""
            ).strip()
            content = str(item.get("content") or item.get("answer") or "").strip()
            if not query:
                raise ValueError("每个节点必须至少包含 query（问题）或 title")
            title = str(item.get("title") or "").strip() or _short_title(query)
            nid = str(uuid.uuid4())
            nodes[nid] = {
                "id": nid,
                "parentId": parent_id,
                "query": query,
                "content": content,
                "title": title,
                "children": [],
            }
            nodes[parent_id]["children"].append(nid)
            if first_node_id is None:
                first_node_id = nid
            if item.get("selected"):
                selected_id = nid
            children = item.get("children")
            if isinstance(children, list) and children:
                walk(children, nid)

    walk(raw_children, root_id)

    name = str(spec.get("name") or "").strip()
    if not name and first_node_id:
        name = _short_title(nodes[first_node_id]["title"])

    return {
        "name": name or "Codex 生成的对话树",
        "rootId": root_id,
        "selectedId": selected_id or first_node_id or root_id,
        "nodes": nodes,
    }


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _health_ok(base_url: str) -> bool:
    try:
        with _LOCAL_OPENER.open(f"{base_url}/health", timeout=1.5) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def ensure_shuwen_running(base_url: str = DEFAULT_SHUWEN_URL) -> None:
    if _health_ok(base_url):
        return

    server_script = APP_DIR / "server.py"
    if not server_script.is_file():
        raise RuntimeError(f"树问服务未启动，且未找到 {server_script}")

    # Parse host/port from base_url if custom
    from urllib.parse import urlsplit

    parsed = urlsplit(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 2456

    cmd = [sys.executable, str(server_script), "--host", host, "--port", str(port)]
    log_out = (APP_DIR / "server.log").open("ab")
    log_err = (APP_DIR / "server-error.log").open("ab")
    try:
        kwargs: dict[str, Any] = {
            "cwd": str(APP_DIR),
            "stdout": log_out,
            "stderr": log_err,
            "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
        try:
            (APP_DIR / "server.pid").write_text(str(proc.pid), encoding="ascii")
        except OSError:
            pass
    finally:
        log_out.close()
        log_err.close()

    for _ in range(25):
        time.sleep(0.2)
        if _health_ok(base_url):
            return
    raise RuntimeError(f"树问本地服务启动超时，请检查日志：{APP_DIR / 'server-error.log'}")


def stage_tree(tree: dict[str, Any], base_url: str = DEFAULT_SHUWEN_URL) -> dict[str, Any]:
    ensure_shuwen_running(base_url)
    payload = json.dumps(tree, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/trees/stage",
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with _LOCAL_OPENER.open(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"推送树问失败 HTTP {exc.code}: {detail}") from exc


def open_in_browser(url: str) -> None:
    if sys.platform == "win32":
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="Codex <-> 树问 跨平台桥接工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出最近的 Codex 对话")
    p_list.add_argument("--limit", type=int, default=15)

    p_codex = sub.add_parser("from-codex", help="将 Codex 对话导入树问并获取打开链接")
    p_codex.add_argument("--session", default="latest", help="Codex 会话 ID 或 latest")
    p_codex.add_argument("--keep-last", action="store_true", help="保留末尾未回答的用户消息")
    p_codex.add_argument("--open", action="store_true", help="推送后在默认浏览器中打开")
    p_codex.add_argument("--url", default=DEFAULT_SHUWEN_URL)

    p_json = sub.add_parser("from-json", help="将嵌套分支 JSON 或树问 JSON 推送到树问")
    p_json.add_argument("path", help="JSON 文件路径，或 '-' 从 stdin 读取")
    p_json.add_argument("--open", action="store_true", help="推送后在默认浏览器中打开")
    p_json.add_argument("--url", default=DEFAULT_SHUWEN_URL)

    args = parser.parse_args()

    if args.cmd == "list":
        print(json.dumps(list_codex_sessions(limit=args.limit), ensure_ascii=False, indent=2))
        return

    if args.cmd == "from-codex":
        tree = codex_session_to_tree(
            session_id=args.session,
            skip_trailing_unanswered=not args.keep_last,
        )
        res = stage_tree(tree, base_url=args.url)
        if args.open and res.get("url"):
            open_in_browser(res["url"])
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.cmd == "from-json":
        raw_text = (
            sys.stdin.read()
            if args.path == "-"
            else Path(args.path).read_text(encoding="utf-8")
        )
        tree = spec_to_tree(json.loads(raw_text))
        res = stage_tree(tree, base_url=args.url)
        if args.open and res.get("url"):
            open_in_browser(res["url"])
        print(json.dumps(res, ensure_ascii=False))
        return


if __name__ == "__main__":
    main()
