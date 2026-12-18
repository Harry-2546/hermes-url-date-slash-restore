"""Unit tests for url-date-slash-restore (no Hermes runtime required).

Run either way:
    pytest tests/test_url_date_slash_restore.py
    python tests/test_url_date_slash_restore.py
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Build URLs from segments at runtime instead of literal strings: this file
# is about slash-vs-hyphen fidelity, and hand-typed literals invite exactly
# the transcription slip the plugin defends against.
S, H = "/", "-"
HOST = "https://a.example.com"
SEG = ["2026", "11", "17", "foo-bar", ""]
SRC = HOST + "/" + S.join(SEG)          # canonical source (slashes)
BROKEN = HOST + "/" + H.join(SEG)       # what the model wrote (hyphens)
ALL_HYPHENS = HOST + "/" + H.join(SEG)  # identical to BROKEN: a hyphen-native URL
OTHER_HOST = "https://b.example.com/" + H.join(SEG)
DIFF_DIGITS = HOST + "/" + H.join(["2026", "11", "18", "foo-bar", ""])


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "url_date_slash_restore", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["url_date_slash_restore"] = mod
    spec.loader.exec_module(mod)
    mod._LOG = Path(tempfile.mkdtemp()) / "repairs.jsonl"  # keep tests out of real plugin-data
    return mod


# Register the package once up front so `import url_date_slash_restore.matcher` works
# in helpers without loading the module again per test.
_load_plugin()


def _fix(src_text: str, reply: str):
    from url_date_slash_restore.matcher import SourceIndex, repair
    idx = SourceIndex()
    idx.add_text(src_text)
    return repair(reply, idx)


def _key(u: str) -> str:
    from url_date_slash_restore.matcher import key
    return key(u)


# ---------- matcher: boundary cases ----------

def test_basic_repair():
    got, events = _fix(SRC, f"see {BROKEN} .")
    assert got == f"see {SRC} ."
    assert events and events[0]["kind"] == "repaired"


def test_trailing_punctuation_preserved():
    got, _ = _fix(SRC, f"link: {BROKEN}.")
    assert got == f"link: {SRC}."


def test_markdown_link():
    got, _ = _fix(SRC, f"[article]({BROKEN})")
    assert got == f"[article]({SRC})"


def test_cjk_brackets():
    got, _ = _fix(SRC, f"({BROKEN})")
    assert got == f"({SRC})"


def test_cjk_text_glued_after_url():
    for after in ("中文说明", "：后文", "，后文", "（注）", "…", "——", "」"):
        got, events = _fix(SRC, f"链接{BROKEN}{after}")
        assert got == f"链接{SRC}{after}", after
        assert events and events[0]["kind"] == "repaired"


def test_curly_quotes_around_url():
    got, _ = _fix(SRC, f"“{BROKEN}”")
    assert got == f"“{SRC}”"


def test_percent_encoded_cjk_path_kept_whole():
    from url_date_slash_restore.matcher import extract
    url = "https://example.com/wiki/%E5%8C%97%E4%BA%AC"
    assert extract(f"see {url} ok") == [url]


def test_exact_match_untouched():
    got, events = _fix(SRC, f"verbatim {SRC}")
    assert got == f"verbatim {SRC}"
    assert events == []


def test_hyphen_native_source_not_touched():
    # The source itself is hyphenated: the reply is already correct.
    got, _ = _fix(ALL_HYPHENS, ALL_HYPHENS)
    assert got == ALL_HYPHENS


def test_ambiguous_not_touched():
    # The reply's spelling matches two different real sources once "/" and
    # "-" collapse to one class -> leave alone, log the ambiguity.
    src_text = "https://d.example.com/a/b-c https://d.example.com/a-b/c"
    reply = "https://d.example.com/a-b-c"
    assert _key("https://d.example.com/a/b-c") == _key(reply) == _key("https://d.example.com/a-b/c")
    got, events = _fix(src_text, reply)
    assert got == reply
    assert events and events[0]["kind"] == "ambiguous"


def test_url_not_in_source_not_touched():
    got, _ = _fix(SRC, OTHER_HOST)
    assert got == OTHER_HOST


def test_other_characters_differ_not_touched():
    got, _ = _fix(SRC, DIFF_DIGITS)
    assert got == DIFF_DIGITS


def test_prose_dates_not_touched():
    reply = f"published 2026-11-17, see {BROKEN}"
    got, _ = _fix(SRC, reply)
    assert got == f"published 2026-11-17, see {SRC}"


def test_json_escaped_source_repaired():
    escaped = json.dumps({"url": SRC})  # slashes escaped as \/ in the payload
    got, _ = _fix(escaped, BROKEN)
    assert got == SRC


def test_exact_source_hit_no_events():
    # Reply already equals one exact source -> untouched, no events at all.
    path_slash = S.join(["a", "b-c"])
    path_hyphen = H.join(["a", "b-c"])
    src_text = f"https://d.example.com/{path_slash} https://d.example.com/{path_hyphen}"
    reply = f"https://d.example.com/{path_hyphen}"
    got, events = _fix(src_text, reply)
    assert got == reply
    assert events == []


def test_non_url_text_untouched():
    text = f"nothing here https://a.example.com/path with prose {BROKEN} end"
    got, _ = _fix(SRC, text)
    assert re.sub(r"https?://\S+", "U", got) == re.sub(r"https?://\S+", "U", text)


# ---------- only date separators are restored ----------

def _not_date(src: str, reply: str):
    got, events = _fix(src, reply)
    assert got == reply
    assert [e["kind"] for e in events] == ["not_date"]
    assert events[0]["candidate"] == src


def test_repo_owner_collision_not_touched():
    # Two different repos of two different owners: foo/bar-baz vs foo-bar/baz.
    gh = "https://github.com/"
    _not_date(gh + S.join(["foo", "bar-baz"]), gh + S.join(["foo-bar", "baz"]))


def test_package_path_without_date_not_touched():
    npm = "https://www.npmjs.com/package/"
    _not_date(npm + H.join(["react", "dom"]), npm + S.join(["react", "dom"]))


def test_slug_without_date_not_touched():
    docs = "https://docs.example.com/v2/"
    _not_date(docs + H.join(["getting", "started"]), docs + S.join(["getting", "started"]))


def test_digits_that_are_not_a_date_not_touched():
    # v2/3-4 has digits on both sides of the separator but is no date.
    _not_date(HOST + "/v" + S.join(["2", "3-4"]), HOST + "/v" + H.join(["2", "3-4"]))
    _not_date(HOST + "/a?x=" + H.join(["1", "2"]), HOST + "/a?x=" + S.join(["1", "2"]))


def test_host_change_not_touched():
    # "-" inside the host name: swapping it moves the host boundary.
    src = "https://" + H.join(["my", "site.com"]) + S.join(["", "2026", "11", "17", "post"])
    reply = "https://" + S.join(["my", "site.com"]) + S.join(["", "2026", "11", "17", "post"])
    _not_date(src, reply)


def test_hyphen_date_source_restored_from_slashes():
    # Reverse direction: the source uses hyphens, the model wrote slashes.
    src = HOST + "/" + H.join(["2026", "11", "17"]) + "/post"
    reply = HOST + "/" + S.join(["2026", "11", "17"]) + "/post"
    got, events = _fix(src, reply)
    assert got == src
    assert events[0]["kind"] == "repaired"


def test_year_last_and_partial_dates_restored():
    for seg in (["17", "11", "2026"], ["2026", "11"], ["2026", "1", "7"]):
        src = HOST + "/news/" + S.join(seg) + "/item"
        got, _ = _fix(src, HOST + "/news/" + H.join(seg) + "/item")
        assert got == src, seg


def test_not_date_is_logged():
    uf = _load_plugin()
    gh = "https://github.com/"
    src, reply = gh + S.join(["foo", "bar-baz"]), gh + S.join(["foo-bar", "baz"])
    uf._on_post_tool_call(result=src, session_id="s5")
    assert uf._on_transform_llm_output(response_text=reply, session_id="s5") is None
    logged = [json.loads(l) for l in uf._LOG.read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "not_date" and e["url"] == reply for e in logged)


# ---------- hooks end to end (no Hermes runtime) ----------

def test_unknown_session_not_touched():
    uf = _load_plugin()
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="never-seen") is None


def test_dict_tool_result_is_indexed():
    uf = _load_plugin()
    uf._on_post_tool_call(result={"links": [SRC]}, session_id="dict-result")
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="dict-result") == SRC


def test_session_isolation():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="s1")
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="s2") is None


def test_disable_env_var():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="s3")
    os.environ["URL_DATE_SLASH_RESTORE_DISABLE"] = "1"
    try:
        assert uf._on_transform_llm_output(response_text=BROKEN, session_id="s3") is None
    finally:
        del os.environ["URL_DATE_SLASH_RESTORE_DISABLE"]


def test_repair_is_logged():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="s4")
    uf._on_transform_llm_output(response_text=BROKEN, session_id="s4")
    logged = [json.loads(l) for l in uf._LOG.read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "repaired" and e["to"] == SRC for e in logged)


# ---------- tool-call arguments (pre_tool_call) ----------

def test_repair_value_nested():
    from url_date_slash_restore.matcher import SourceIndex, repair_value
    idx = SourceIndex()
    idx.add_text(SRC)
    args = {"url": BROKEN, "opts": {"urls": [BROKEN, "x"], "n": 3}, "flag": True}
    fixed, events = repair_value(args, idx)
    assert fixed == {"url": SRC, "opts": {"urls": [SRC, "x"], "n": 3}, "flag": True}
    assert [e["kind"] for e in events] == ["repaired", "repaired"]
    assert args["url"] == BROKEN  # input not mutated


def test_repair_value_unchanged_is_same_object():
    from url_date_slash_restore.matcher import SourceIndex, repair_value
    idx = SourceIndex()
    idx.add_text(SRC)
    args = {"url": SRC, "q": "no links", "list": [1, 2]}
    fixed, events = repair_value(args, idx)
    assert fixed is args and events == []


def test_pre_tool_call_modifies_only_changed_keys():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="a1")
    out = uf._on_pre_tool_call(tool_name="web_fetch", session_id="a1",
                               args={"url": BROKEN, "timeout": 10, "note": SRC})
    assert out == {"action": "modify", "args": {"url": SRC}}
    logged = [json.loads(l) for l in uf._LOG.read_text(encoding="utf-8").splitlines()]
    assert any(e["where"] == "tool_args" and e["tool"] == "web_fetch" and e["to"] == SRC for e in logged)


def test_pre_tool_call_url_inside_command_string():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="a2")
    out = uf._on_pre_tool_call(tool_name="terminal", session_id="a2",
                               args={"command": f"curl -sL '{BROKEN}' | head"})
    assert out == {"action": "modify", "args": {"command": f"curl -sL '{SRC}' | head"}}


def test_pre_tool_call_nothing_to_do():
    uf = _load_plugin()
    assert uf._on_pre_tool_call(tool_name="t", session_id="unknown", args={"url": BROKEN}) is None
    uf._on_post_tool_call(result=SRC, session_id="a3")
    assert uf._on_pre_tool_call(tool_name="t", session_id="a3", args={"url": SRC}) is None
    assert uf._on_pre_tool_call(tool_name="t", session_id="a3", args=None) is None


def test_pre_tool_call_disabled():
    uf = _load_plugin()
    uf._on_post_tool_call(result=SRC, session_id="a4")
    os.environ["URL_DATE_SLASH_RESTORE_DISABLE"] = "1"
    try:
        assert uf._on_pre_tool_call(tool_name="t", session_id="a4", args={"url": BROKEN}) is None
    finally:
        del os.environ["URL_DATE_SLASH_RESTORE_DISABLE"]


# ---------- per-turn indexing (pre_llm_call) ----------

def test_user_message_url_is_indexed():
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="b1", user_message=f"please open {SRC}", conversation_history=[])
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="b1") == SRC


def test_history_tool_results_indexed_after_restart():
    # A fresh process has no index; the history Hermes reloads still holds the tool result.
    uf = _load_plugin()
    history = [
        {"role": "user", "content": "find the article"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"links": [SRC]})},
    ]
    uf._on_pre_llm_call(session_id="b2", user_message="and the link?", conversation_history=history)
    assert uf._on_pre_tool_call(tool_name="web_fetch", session_id="b2",
                                args={"url": BROKEN}) == {"action": "modify", "args": {"url": SRC}}


def test_assistant_messages_not_indexed():
    # An earlier broken reply must not become a "source" that shields the URL from repair.
    uf = _load_plugin()
    history = [
        {"role": "tool", "content": SRC},
        {"role": "assistant", "content": f"here: {BROKEN}"},
    ]
    uf._on_pre_llm_call(session_id="b3", user_message="again?", conversation_history=history)
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="b3") == SRC


def test_multipart_content_indexed():
    uf = _load_plugin()
    history = [{"role": "user", "content": [{"type": "text", "text": f"see {SRC}"}]}]
    uf._on_pre_llm_call(session_id="b4", user_message="", conversation_history=history)
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="b4") == SRC


# ---------- provenance: user-typed vs trusted sources ----------

def test_user_broken_paste_never_breaks_a_good_url():
    # Only the user's broken (hyphen) spelling is known; the model writes the slash
    # form. Restoring "toward" the user's spelling would break a good link.
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p1", user_message=f"this 404s: {BROKEN}", conversation_history=[])
    assert uf._on_transform_llm_output(response_text=f"OK {SRC}", session_id="p1") is None
    assert uf._on_pre_tool_call(tool_name="web_fetch", session_id="p1", args={"url": SRC}) is None
    logged = [json.loads(l) for l in uf._LOG.read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "wrong_direction" for e in logged)


def test_user_broken_paste_does_not_shield_tool_spelling():
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p2", user_message=f"this 404s: {BROKEN}",
                        conversation_history=[{"role": "tool", "content": SRC}])
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="p2") == SRC
    out = uf._on_pre_tool_call(tool_name="web_fetch", session_id="p2", args={"url": BROKEN})
    assert out == {"action": "modify", "args": {"url": SRC}}


def test_user_broken_paste_then_tool_result_later():
    # Same as above but the tool result arrives after the user message (post_tool_call).
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p3", user_message=BROKEN, conversation_history=[])
    uf._on_post_tool_call(result=SRC, session_id="p3")
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="p3") == SRC


def test_user_slash_url_restored_from_model_hyphens():
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p4", user_message=f"open {SRC}", conversation_history=[])
    assert uf._on_pre_tool_call(tool_name="web_fetch", session_id="p4",
                                args={"url": BROKEN}) == {"action": "modify", "args": {"url": SRC}}


def test_user_exact_spelling_left_alone():
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p5", user_message=BROKEN, conversation_history=[])
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="p5") is None


def test_url_upgraded_to_trusted():
    from url_date_slash_restore.matcher import SourceIndex
    idx = SourceIndex()
    assert idx.add_text(SRC, trusted=False) == 1
    assert SRC not in idx.trusted
    assert idx.add_text(SRC, trusted=True) == 0  # not new, but now trusted
    assert SRC in idx.trusted


def test_history_messages_indexed_once():
    uf = _load_plugin()
    history = [{"role": "tool", "content": SRC}]
    calls = []
    real = uf._add
    uf._add = lambda sid, texts: (calls.append(list(texts)), real(sid, texts))[1]
    try:
        uf._on_pre_llm_call(session_id="p6", user_message="", conversation_history=history)
        uf._on_pre_llm_call(session_id="p6", user_message="", conversation_history=history)
    finally:
        uf._add = real
    assert len(calls[0]) == 1 and calls[1] == []


def test_user_typed_slash_not_turned_into_tool_hyphens():
    # The user typed the slash form; a tool result happens to carry a hyphen spelling.
    # The model copying the user exactly must not be "repaired" into hyphens.
    uf = _load_plugin()
    uf._on_pre_llm_call(session_id="p7", user_message=f"want {SRC}",
                        conversation_history=[{"role": "tool", "content": BROKEN}])
    assert uf._on_transform_llm_output(response_text=SRC, session_id="p7") is None
    assert uf._on_pre_tool_call(tool_name="web_fetch", session_id="p7", args={"url": SRC}) is None


def test_eviction_between_lookup_and_add_keeps_urls_on_live_index():
    # Simulate another thread evicting the session right after any unlocked lookup.
    # An _add that resolves the index outside the lock would write to the evicted object.
    uf = _load_plugin()
    real_index = uf._index

    def racing_index(session_id, create):
        idx = real_index(session_id, create)
        with uf._lock:
            uf._sessions.pop(session_id, None)  # concurrent eviction
        return idx

    uf._index = racing_index
    try:
        uf._add("e1", [(SRC, True)])
    finally:
        uf._index = real_index
    assert SRC in uf._sessions["e1"].trusted
    assert uf._on_transform_llm_output(response_text=BROKEN, session_id="e1") == SRC

def test_seen_cache_bounded():
    uf = _load_plugin()
    uf._MAX_SEEN = 5
    history = [{"role": "tool", "content": f"msg {i}"} for i in range(4)]
    uf._on_pre_llm_call(session_id="c1", user_message="", conversation_history=history)
    assert len(uf._seen["c1"]) == 4
    # Compaction: old messages leave, more arrive; past the cap only live fingerprints stay.
    history = history[2:] + [{"role": "tool", "content": f"more {i}"} for i in range(4)]
    uf._on_pre_llm_call(session_id="c1", user_message="", conversation_history=history)
    assert len(uf._seen["c1"]) == len(history) == 6


def test_history_over_cap_not_rescanned_every_turn():
    uf = _load_plugin()
    uf._MAX_SEEN = 5
    history = [{"role": "tool", "content": f"msg {i}"} for i in range(8)] + [{"role": "tool", "content": SRC}]
    calls = []
    real = uf._add
    uf._add = lambda sid, texts: (calls.append(len(list(texts))), real(sid, []))[1]
    try:
        for _ in range(3):
            uf._on_pre_llm_call(session_id="c2", user_message="", conversation_history=history)
    finally:
        uf._add = real
    assert calls == [9, 0, 0]

def test_register_registers_all_hooks():
    uf = _load_plugin()
    names = []

    class Ctx:
        def register_hook(self, name, cb):
            names.append(name)

    uf.register(Ctx())
    assert sorted(names) == ["post_tool_call", "pre_llm_call", "pre_tool_call", "transform_llm_output"]


def _register_with(env_value, ctx):
    uf = _load_plugin()
    old = os.environ.pop("URL_DATE_SLASH_RESTORE_HOLD_STREAM", None)
    try:
        if env_value is not None:
            os.environ["URL_DATE_SLASH_RESTORE_HOLD_STREAM"] = env_value
        uf.register(ctx)
    finally:
        os.environ.pop("URL_DATE_SLASH_RESTORE_HOLD_STREAM", None)
        if old is not None:
            os.environ["URL_DATE_SLASH_RESTORE_HOLD_STREAM"] = old


class _NewCtx:
    """Hermes with hold_stream support; records the keyword per hook."""
    def __init__(self):
        self.calls = []

    def register_hook(self, name, cb, *, hold_stream=False):
        self.calls.append((name, hold_stream))


class _OldCtx:
    """Hermes before hold_stream: the keyword is a TypeError."""
    def __init__(self):
        self.calls = []

    def register_hook(self, name, cb):
        self.calls.append(name)


def test_hold_stream_off_by_default():
    for value in (None, "", "0", "no"):
        ctx = _NewCtx()
        _register_with(value, ctx)
        assert ("transform_llm_output", False) in ctx.calls, value
        assert all(not held for _, held in ctx.calls), value


def test_hold_stream_opt_in():
    for value in ("1", "true", "YES", " on "):
        ctx = _NewCtx()
        _register_with(value, ctx)
        assert ("transform_llm_output", True) in ctx.calls, value
        assert [n for n, _ in ctx.calls].count("transform_llm_output") == 1, value
        assert all(not held for n, held in ctx.calls if n != "transform_llm_output"), value


def test_hold_stream_not_held_when_disabled():
    old = os.environ.get("URL_DATE_SLASH_RESTORE_DISABLE")
    os.environ["URL_DATE_SLASH_RESTORE_DISABLE"] = "1"
    try:
        ctx = _NewCtx()
        _register_with("1", ctx)
    finally:
        if old is None:
            os.environ.pop("URL_DATE_SLASH_RESTORE_DISABLE", None)
        else:
            os.environ["URL_DATE_SLASH_RESTORE_DISABLE"] = old
    assert ("transform_llm_output", False) in ctx.calls
    assert all(not held for _, held in ctx.calls)


def test_hold_stream_unrelated_type_error_propagates():
    class BrokenCtx(_NewCtx):
        def register_hook(self, name, cb, *, hold_stream=False):
            if hold_stream:
                raise TypeError("callback must be callable")
            super().register_hook(name, cb, hold_stream=hold_stream)

    ctx = BrokenCtx()
    try:
        _register_with("1", ctx)
    except TypeError as exc:
        assert "callable" in str(exc)
    else:
        raise AssertionError("unrelated TypeError was swallowed")
    assert [n for n, _ in ctx.calls].count("transform_llm_output") == 0


def test_hold_stream_falls_back_on_old_hermes():
    ctx = _OldCtx()
    _register_with("1", ctx)
    assert sorted(ctx.calls) == ["post_tool_call", "pre_llm_call", "pre_tool_call", "transform_llm_output"]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                failures += 1
                print("FAIL", name, repr(e))
    print("result:", "all passed" if not failures else f"{failures} failed")
    sys.exit(1 if failures else 0)
