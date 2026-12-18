"""url-date-slash-restore: restore URLs that the model rewrote.

A model can normalize "/" to "-" when transcribing URLs with
date-shaped path segments (https://x/2026/11/17/ -> https://x/2026-11-17/),
breaking links copied from tool results. This plugin repairs that:

  - pre_llm_call:            once per turn, index the URLs in the user's
    message and in the user/tool messages of the conversation history
    (so tool results from before a process restart are covered too).
  - post_tool_call:          index every URL that appears in a tool
    result as it arrives (read-only; the result itself is never modified).
  - pre_tool_call:           before a tool runs, repair URLs inside its
    arguments (e.g. a fetch or curl the model is about to make).
  - transform_llm_output:    before the final reply is delivered, repair
    URLs in it.

A URL is only changed when it is not itself a trusted source, matches
exactly one source once "/" and "-" are treated as the same character, has
the same host, and the swapped separator sits inside a date. Tool results
(and system messages, if present in the history) are trusted; text the user
typed is not (it may be the broken spelling), so wherever a user's spelling
is involved a change is made only from "-" back to "/". Every decision is appended as one JSON line to
plugin-data/url-date-slash-restore/repairs.jsonl. Assistant messages are
never indexed: they are where the broken spellings come from.

Not handled: mid-turn text and thinking streams.

Streaming: by default the reply streams as the model writes it and the repaired
final replaces it afterwards (Hermes edits the streamed message where the
platform allows). Set URL_DATE_SLASH_RESTORE_HOLD_STREAM=1 before Hermes starts
to register transform_llm_output with hold_stream=True instead: the profile's
replies then stop streaming and the user only sees the repaired final.

Disable: set URL_DATE_SLASH_RESTORE_DISABLE=1, or `hermes plugins disable url-date-slash-restore`.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Optional, Tuple

from .matcher import SourceIndex, extract, repair, repair_value

logger = logging.getLogger(__name__)

_MAX_SESSIONS = 200
_MAX_RESULT_CHARS = 2_000_000
# History roles that count as sources, and whether they are trusted. Tool results and
# system prompts are text the model did not write; user text may itself be a broken link.
_TRUST_BY_ROLE = {"tool": True, "system": True, "user": False}
_LOG = Path(__file__).resolve().parents[2] / "plugin-data" / "url-date-slash-restore" / "repairs.jsonl"

_lock = threading.Lock()
_sessions: "OrderedDict[str, SourceIndex]" = OrderedDict()
# Per session: fingerprints of history messages already indexed. (role, len, hash()):
# str hash is keyed per process, so a collision is ~2**-64 and not steerable from outside.
_seen: "dict[str, set]" = {}
_MAX_SEEN = 20_000  # per session; past this, fingerprints of messages no longer in the history are dropped


def _disabled() -> bool:
    return os.environ.get("URL_DATE_SLASH_RESTORE_DISABLE", "").lower() in {"1", "true", "yes", "on"}


def _index_locked(session_id: str, create: bool) -> Optional[SourceIndex]:
    """The session's index (caller holds _lock); creating one may evict the oldest session."""
    idx = _sessions.get(session_id)
    if idx is None and create:
        idx = _sessions[session_id] = SourceIndex()
        while len(_sessions) > _MAX_SESSIONS:
            old, _ = _sessions.popitem(last=False)
            _seen.pop(old, None)
    if idx is not None:
        _sessions.move_to_end(session_id)
    return idx


def _index(session_id: str, create: bool) -> Optional[SourceIndex]:
    with _lock:
        return _index_locked(session_id, create)


def _as_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(result)


def _add(session_id: str, texts: Iterable[Tuple[str, bool]]) -> int:
    """Index the URLs in (text, trusted) pairs for this session; returns how many were new.

    The regex work runs outside the lock; only the set updates are locked.
    """
    batches = [(extract(t[:_MAX_RESULT_CHARS]), trusted) for t, trusted in texts if t and "http" in t]
    batches = [(urls, trusted) for urls, trusted in batches if urls]
    if not batches:
        return 0
    with _lock:  # SourceIndex is not thread-safe; tools can finish concurrently
        # Resolved under the same lock as the update, so an eviction in between
        # cannot leave the URLs on an index that is no longer the session's.
        idx = _index_locked(session_id, create=True)
        return sum(idx.add_urls(urls, trusted) for urls, trusted in batches)


def _log(session_id: str, events: list, where: str, **extra: Any) -> None:
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().isoformat(timespec="seconds")
        with _LOG.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps({"ts": ts, "session_id": session_id, "where": where, **extra, **e},
                                   ensure_ascii=False) + "\n")
    except Exception:
        logger.debug("url-date-slash-restore: log write failed", exc_info=True)


def _on_pre_llm_call(session_id: str = "", user_message: Any = None,
                     conversation_history: Any = None, **_: Any) -> None:
    if _disabled() or not session_id:
        return None
    try:
        texts = [(_as_text(user_message), False)] if user_message else []
        candidates = []
        for m in conversation_history or ():
            if not (isinstance(m, dict) and m.get("role") in _TRUST_BY_ROLE and m.get("content")):
                continue
            text = _as_text(m["content"])
            candidates.append(((m["role"], len(text), hash(text)), text, _TRUST_BY_ROLE[m["role"]]))
        with _lock:
            _index_locked(session_id, create=True)  # so _seen is evicted with the session LRU
            seen = _seen.setdefault(session_id, set())
            new = [c for c in candidates if c[0] not in seen]  # not indexed on an earlier turn
            if len(seen) + len(new) > _MAX_SEEN:
                # Forget messages that have left the history (compaction); keep the live ones,
                # so a long history is not re-scanned on every turn.
                _seen[session_id] = {c[0] for c in candidates}
            else:
                seen.update(c[0] for c in new)
            texts.extend((text, trusted) for _, text, trusted in new)
        added = _add(session_id, texts)
        if added:
            logger.info("url-date-slash-restore: TURN session=%s added=%d", session_id, added)
    except Exception:
        logger.debug("url-date-slash-restore: pre_llm_call failed", exc_info=True)
    return None


def _on_post_tool_call(tool_name: str = "", result: Any = None, session_id: str = "", **_: Any) -> None:
    if _disabled() or not session_id or result is None:
        return None
    try:
        added = _add(session_id, [(_as_text(result), True)])
        if added:
            logger.info("url-date-slash-restore: POST tool=%s session=%s added=%d",
                        tool_name, session_id, added)
    except Exception:
        logger.debug("url-date-slash-restore: post_tool_call failed", exc_info=True)
    return None


def _on_pre_tool_call(tool_name: str = "", args: Any = None, session_id: str = "",
                      **_: Any) -> Optional[dict]:
    if _disabled() or not session_id or not isinstance(args, dict) or not args:
        return None
    try:
        idx = _index(session_id, create=False)
        if idx is None:
            return None
        with _lock:
            fixed, events = repair_value(args, idx)
        if events:
            _log(session_id, events, "tool_args", tool=tool_name)
        if fixed is args:
            return None
        changed = {k: v for k, v in fixed.items() if v is not args.get(k)}
        logger.info("url-date-slash-restore: ARGS tool=%s session=%s keys=%s",
                    tool_name, session_id, sorted(changed))
        return {"action": "modify", "args": changed}
    except Exception:
        logger.debug("url-date-slash-restore: pre_tool_call failed", exc_info=True)
        return None


def _on_transform_llm_output(response_text: str = "", session_id: str = "", **_: Any) -> Optional[str]:
    if _disabled() or not response_text or not session_id or "http" not in response_text:
        return None
    try:
        idx = _index(session_id, create=False)
        if idx is None:
            logger.info("url-date-slash-restore: TRANSFORM session=%s indexed=none", session_id)
            return None
        with _lock:
            fixed, events = repair(response_text, idx)
        logger.info("url-date-slash-restore: TRANSFORM session=%s indexed=%d events=%s",
                    session_id, len(idx.exact), [e.get("kind") for e in events])
        if events:
            _log(session_id, events, "final_reply")
        return fixed if fixed != response_text else None
    except Exception:
        logger.debug("url-date-slash-restore: transform_llm_output failed", exc_info=True)
        return None


def _hold_stream_wanted() -> bool:
    return os.environ.get("URL_DATE_SLASH_RESTORE_HOLD_STREAM", "").strip().lower() in ("1", "true", "yes", "on")


def register(ctx) -> None:
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    # A disabled plugin must not hold the profile's stream: the hold is read from the registration.
    if _hold_stream_wanted() and not _disabled():
        try:
            ctx.register_hook("transform_llm_output", _on_transform_llm_output, hold_stream=True)
            return
        except TypeError as exc:
            if "hold_stream" not in str(exc):
                raise
            # Hermes before hold_stream: register normally, the reply keeps streaming.
            logger.warning("url-date-slash-restore: this Hermes has no hold_stream; "
                           "URL_DATE_SLASH_RESTORE_HOLD_STREAM is ignored")
    ctx.register_hook("transform_llm_output", _on_transform_llm_output)
