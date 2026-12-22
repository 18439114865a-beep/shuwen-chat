#!/usr/bin/env python3
"""
后台轻量监听本机 ~/.codex/sessions/**/rollout-*.jsonl，
在 Codex 每轮 final_answer 落盘后自动提取干净问答并回调挂载到「树问」节点。
零额外 token、零额外 MCP 往返延迟。
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import codex_bridge

CITE_RE = re.compile(
    r"\[引用树问节点:[^\]]*?\|\s*tree:([a-zA-Z0-9_-]+)\s+node:([a-zA-Z0-9_-]+)\]"
)


def parse_completed_turns(rollout_path: Path) -> list[tuple[str, str]]:
    """Only return turns that have a real final_answer (never intermediate commentary)."""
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
                text = codex_bridge._extract_content_text(pl.get("content"))
                if codex_bridge._is_system_injected_user_text(text):
                    continue
                if current is not None and not current["finals"] and current["query"] == text:
                    continue
                if current is not None:
                    turns.append(current)
                current = {"query": text, "finals": []}
            elif role == "assistant":
                if pl.get("phase") == "commentary":
                    continue
                text = codex_bridge._clean_assistant_text(
                    codex_bridge._extract_content_text(pl.get("content"))
                )
                if text and current is not None:
                    current["finals"].append(text)

    if current is not None:
        turns.append(current)

    result: list[tuple[str, str]] = []
    for t in turns:
        if t["finals"]:
            result.append((t["query"].strip(), "\n\n".join(t["finals"]).strip()))
    return result


def _strip_codex_wrappers(text: str) -> str:
    """Remove Codex UI injected file/chat reference headers for cleaner node titles."""
    s = (text or "").strip()
    if s.startswith(("# Files mentioned by the user:", "## Referenced chats with Codex:")):
        parts = [p.strip() for p in re.split(r"\n{2,}", s) if p.strip()]
        for p in reversed(parts):
            if not p.startswith(("#", "- ", "These are live", "Here is")):
                return p
    return s


def extract_citation(query: str) -> tuple[str | None, str | None, str]:
    """Extract (tree_id, node_id, clean_title_source) from user query if cited."""
    q = (query or "").strip()
    m = CITE_RE.search(q)
    if m:
        cleaned = CITE_RE.sub("", q).strip()
        cleaned = re.sub(r"^(我的追问|追问|针对此节点|请回答)[:：]\s*", "", cleaned).strip()
        return m.group(1), m.group(2), _strip_codex_wrappers(cleaned or q)
    cleaned = re.sub(r"^(@树|@shuwen)\s*[:：]?\s*", "", q, flags=re.IGNORECASE).strip()
    return None, None, _strip_codex_wrappers(cleaned or q)


class CodexAutoWatcher:
    def __init__(
        self,
        on_turn: Callable[[dict[str, Any]], None],
        poll_interval: float = 0.8,
        sessions_dir: Path | None = None,
    ):
        self.on_turn = on_turn
        self.poll_interval = poll_interval
        self.sessions_dir = sessions_dir or codex_bridge.SESSIONS_DIR
        self.enabled = True
        self.synced_count = 0
        self.last_session_id = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._file_sigs: dict[Path, tuple[int, int]] = {}
        self._seen_turns: dict[Path, int] = {}
        self._thread: threading.Thread | None = None

    def _snapshot_existing(self) -> None:
        if not self.sessions_dir.is_dir():
            return
        files = sorted(
            self.sessions_dir.rglob("rollout-*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for idx, p in enumerate(files):
            try:
                st = p.stat()
                self._file_sigs[p] = (st.st_mtime_ns, st.st_size)
                if idx < 12:
                    self._seen_turns[p] = len(parse_completed_turns(p))
            except OSError:
                pass

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._snapshot_existing()
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="codex-watcher", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            was = self.enabled
            self.enabled = bool(enabled)
            if self.enabled and not was:
                self._snapshot_existing()
            return self.enabled

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.enabled,
                "synced_count": self.synced_count,
                "last_session_id": self.last_session_id,
            }

    def _poll_once(self) -> None:
        if not self.sessions_dir.is_dir():
            return
        with self._lock:
            if not self.enabled:
                return
        for p in self.sessions_dir.rglob("rollout-*.jsonl"):
            try:
                st = p.stat()
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            if self._file_sigs.get(p) == sig:
                continue
            is_known = p in self._file_sigs
            self._file_sigs[p] = sig
            try:
                turns = parse_completed_turns(p)
            except OSError:
                continue
            if p not in self._seen_turns:
                # Newly created file -> baseline 0; old uncached file touched -> skip past history except latest
                prev = max(0, len(turns) - 1) if is_known else 0
                self._seen_turns[p] = prev
            prev_count = self._seen_turns[p]
            if len(turns) <= prev_count:
                continue
            self._seen_turns[p] = len(turns)
            m = re.search(
                r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$",
                p.stem,
            )
            sid = m.group(1) if m else p.stem
            titles = codex_bridge._load_session_titles()
            session_title = titles.get(sid, {}).get("title") or ""
            for idx_offset, (query, answer) in enumerate(turns[prev_count:]):
                cited_tid, cited_nid, clean_q = extract_citation(query)
                turn_upto = prev_count + idx_offset + 1
                with self._lock:
                    self.synced_count += 1
                    self.last_session_id = sid
                try:
                    self.on_turn(
                        {
                            "session_id": sid,
                            "session_title": session_title,
                            "query": query,
                            "title_source": clean_q,
                            "answer": answer,
                            "all_turns": turns[:turn_upto],
                            "cited_tree_id": cited_tid,
                            "cited_node_id": cited_nid,
                        }
                    )
                except Exception:
                    pass

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self._poll_once()
            except Exception:
                pass
