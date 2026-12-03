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
