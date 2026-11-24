"""url-date-slash-restore: restore URLs that the model rewrote in its final reply.

A model can normalize "/" to "-" when transcribing URLs with
date-shaped path segments (https://x/2026/11/17/ -> https://x/2026-11-17/),
breaking links copied from tool results. This plugin repairs that at
delivery time:

  - post_tool_call:          index every URL that appears in this
    session's tool results (read-only; the tool result itself is never
    modified).
  - transform_llm_output:    before the final reply is delivered, swap
    any rewritten URL back to the exact indexed source text. A rewrite
    is only reverted when the reply URL and exactly one source URL are
    identical after treating "/" and "-" as the same character
    (ambiguity -> leave untouched). Every decision is appended as one
    JSON line to plugin-data/url-date-slash-restore/repairs.jsonl.

Not handled: tool call arguments, mid-turn text, thinking
streams, and tool results from before a process restart.

Disable: set URL_DATE_SLASH_RESTORE_DISABLE=1, or `hermes plugins disable url-date-slash-restore`.
Requires the tools.override capability (Hermes asks for consent at
enable time); without the grant the hooks simply do not run.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from .matcher import SourceIndex, repair

logger = logging.getLogger(__name__)

_MAX_SESSIONS = 200
_MAX_RESULT_CHARS = 2_000_000
_LOG = Path(__file__).resolve().parents[2] / "plugin-data" / "url-date-slash-restore" / "repairs.jsonl"

_lock = threading.Lock()
_sessions: "OrderedDict[str, SourceIndex]" = OrderedDict()


def _disabled() -> bool:
    return os.environ.get("URL_DATE_SLASH_RESTORE_DISABLE", "").lower() in {"1", "true", "yes", "on"}


def _index(session_id: str, create: bool) -> Optional[SourceIndex]:
    with _lock:
        idx = _sessions.get(session_id)
        if idx is None and create:
            idx = _sessions[session_id] = SourceIndex()
            while len(_sessions) > _MAX_SESSIONS:
                _sessions.popitem(last=False)
        if idx is not None:
            _sessions.move_to_end(session_id)
        return idx


def _as_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(result)


def _log(session_id: str, events: list) -> None:
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().isoformat(timespec="seconds")
        with _LOG.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps({"ts": ts, "session_id": session_id, "where": "final_reply", **e},
                                   ensure_ascii=False) + "\n")
    except Exception:
        logger.debug("url-date-slash-restore: log write failed", exc_info=True)


def _on_post_tool_call(tool_name: str = "", result: Any = None, session_id: str = "", **_: Any) -> None:
    if _disabled() or not session_id or result is None:
        return None
    try:
        text = _as_text(result)[:_MAX_RESULT_CHARS]
        if "http" in text:
            idx = _index(session_id, create=True)
            added = idx.add_text(text)
            logger.info("url-date-slash-restore: POST tool=%s session=%s added=%d total=%d",
                        tool_name, session_id, added, len(idx.exact))
    except Exception:
        logger.debug("url-date-slash-restore: post_tool_call failed", exc_info=True)
    return None


def _on_transform_llm_output(response_text: str = "", session_id: str = "", **_: Any) -> Optional[str]:
    if _disabled() or not response_text or not session_id or "http" not in response_text:
        return None
    try:
        idx = _index(session_id, create=False)
        if idx is None:
            logger.info("url-date-slash-restore: TRANSFORM session=%s indexed=none", session_id)
            return None
        fixed, events = repair(response_text, idx)
        logger.info("url-date-slash-restore: TRANSFORM session=%s indexed=%d events=%s",
                    session_id, len(idx.exact), [e.get("kind") for e in events])
        if events:
            _log(session_id, events)
        return fixed if fixed != response_text else None
    except Exception:
        logger.debug("url-date-slash-restore: transform_llm_output failed", exc_info=True)
        return None


def register(ctx) -> None:
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("transform_llm_output", _on_transform_llm_output)
    if not ctx.has_capability("tools.override"):
        logger.warning(
            "url-date-slash-restore: the tools.override capability is not granted, so the "
            "transform_llm_output hook will not run and replies stay unrepaired. "
            "Grant it via the consent prompt on enable, or set "
            "plugins.entries.url-date-slash-restore.granted_capabilities=[tools.override]."
        )
