"""Pure URL-repair functions (no Hermes dependency, unit-testable).

Rule: a URL in the reply that is not an exact match for any indexed source
URL, but matches exactly one source URL once "/" and "-" are treated as the
same character, is replaced back to that source URL. Multiple matches
(ambiguous) or zero matches: leave the reply untouched.
"""
from __future__ import annotations

import re
from typing import Dict, List, Set, Tuple

# A URL ends at whitespace, quotes, angle brackets, closing brackets,
# CJK punctuation, or a backslash.
# Backslash matters because tool results often arrive as JSON strings,
# where the URL is immediately followed by \n or \" escapes; without this
# the escape tail would be swallowed into the URL.
# CJK ideographs, fullwidth forms, curly quotes, ellipsis and em dash also end
# a URL: Chinese/Japanese replies often glue text straight onto a link with no
# space, and swallowing it made the URL miss its source. Trade-off: an IRI with
# raw ideographs in its path is cut at the first one (source and reply are cut
# by the same rule, so this cannot cause a wrong repair); percent-encoded URLs
# are unaffected.
_CJK_STOP = (
    "\u2018\u2019\u201c\u201d\u2014\u2026"
    "\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
)
URL_RE = re.compile(r"https?://[^\s<>\"'`)\]}\\" + _CJK_STOP + "]+")
_TRAIL = ".,;:!?"
_SEP = re.compile(r"[/-]")


def _strip(u: str) -> str:
    return u.rstrip(_TRAIL)


def key(u: str) -> str:
    return _SEP.sub("\0", u)


def extract(text: str) -> List[str]:
    if not text:
        return []
    text = text.replace("\\/", "/")  # some tools return JSON-escaped slashes
    return [_strip(m.group(0)) for m in URL_RE.finditer(text)]


class SourceIndex:
    """Source URLs seen in one session's tool results."""

    def __init__(self, max_urls: int = 20000):
        self.exact: Set[str] = set()
        self.by_key: Dict[str, Set[str]] = {}
        self.max_urls = max_urls

    def add_text(self, text: str) -> int:
        n = 0
        for u in extract(text):
            if u in self.exact or len(self.exact) >= self.max_urls:
                continue
            self.exact.add(u)
            self.by_key.setdefault(key(u), set()).add(u)
            n += 1
        return n


def repair(text: str, index: SourceIndex) -> Tuple[str, List[dict]]:
    """Return (repaired text, events). Event kind: repaired / ambiguous."""
    events: List[dict] = []
    if not text or not index.exact:
        return text, events

    def sub(m: "re.Match[str]") -> str:
        raw = m.group(0)
        u = _strip(raw)
        tail = raw[len(u):]
        if u in index.exact:
            return raw
        cands = index.by_key.get(key(u))
        if not cands:
            return raw
        if len(cands) > 1:
            events.append({"kind": "ambiguous", "url": u, "candidates": sorted(cands)})
            return raw
        (src,) = cands
        events.append({"kind": "repaired", "from": u, "to": src})
        return src + tail

    return URL_RE.sub(sub, text), events
