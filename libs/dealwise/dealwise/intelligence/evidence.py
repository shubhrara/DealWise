"""Evidence handling: turn an extracted excerpt into a verifiable citation.

A claimed excerpt is only accepted if it occurs in the stored document text (after whitespace and
case normalisation). This is what stops a language model from presenting an invented quotation
as contract evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WS = re.compile(r"\s+")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")
MAX_EXCERPT = 600


def normalize(text: str) -> str:
    """Lower-case, join hyphenated line breaks, collapse whitespace and unify quotes/dashes."""
    t = _HYPHEN_BREAK.sub(r"\1\2", text or "")
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    t = t.replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ")
    return _WS.sub(" ", t).strip().lower()


def tidy(text: str, limit: int = MAX_EXCERPT) -> str:
    """Excerpt for display: single-spaced, trimmed, never longer than ``limit``."""
    t = _WS.sub(" ", text or "").strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


@dataclass(frozen=True)
class Page:
    seq: int
    page_number: int | None
    locator: str
    text: str


@dataclass(frozen=True)
class Located:
    page_number: int | None
    locator: str
    excerpt: str  # the text as it appears in the document (tidied), not the model's wording


def locate(pages: list[Page], excerpt: str) -> Located | None:
    """Find ``excerpt`` in ``pages``. Returns None if it is not present (=> no evidence)."""
    needle = normalize(excerpt).rstrip("….").strip()
    if len(needle) < 8:  # too short to be meaningful evidence
        return None
    for pg in pages:
        hay = normalize(pg.text)
        pos = hay.find(needle)
        if pos >= 0:
            return Located(pg.page_number, pg.locator, tidy(excerpt))
    return None


def sentence_with_context(text: str, start: int, end: int, limit: int = MAX_EXCERPT) -> str:
    """Like sentence_around, but a bare heading ("Limitation of Liability.") is extended with the
    sentence that follows it so the excerpt actually contains the clause. Still a verbatim slice."""
    first = sentence_around(text, start, end, limit)
    if len(first) >= 60:
        return first
    pos = text.find(first)
    if pos < 0:
        return first
    after = pos + len(first)
    nxt = sentence_around(text, after + 1, after + 2, limit - len(first) - 1) if after + 2 <= len(text) else ""
    joined = text[pos : text.find(nxt, after) + len(nxt)] if nxt and text.find(nxt, after) >= 0 else first
    return joined if len(joined) <= limit else first


def sentence_around(text: str, start: int, end: int, limit: int = MAX_EXCERPT) -> str:
    """The sentence(s) in ``text`` that contain [start, end), as a verbatim slice."""
    left = max(text.rfind(". ", 0, start), text.rfind("\n\n", 0, start), text.rfind(";\n", 0, start))
    s = 0 if left < 0 else left + 2
    cands = [i for i in (text.find(". ", end), text.find("\n\n", end)) if i >= 0]
    e = min(cands) + 1 if cands else len(text)
    snippet = text[s:e].strip()
    # the next clause's number ("... months. 5.") belongs to the following clause: drop it
    snippet = re.sub(r"(?<=[.;:])\s+\d{1,2}\.$", "", snippet)
    if len(snippet) > limit:  # keep the matched part centred
        mid = (start + end) // 2 - s
        a = max(0, mid - limit // 2)
        snippet = snippet[a : a + limit].strip()
    return snippet
