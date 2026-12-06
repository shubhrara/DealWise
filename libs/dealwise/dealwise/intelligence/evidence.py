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


# A running header or footer repeats on most pages ("Master Services Agreement — Meridian /
# Calder", "CONFIDENTIAL", "Page 3"). PyMuPDF returns it inline with the body, where it lands
# in the middle of extracted clause text and shows up in the evidence a user is asked to
# trust. Such lines are blanked with spaces of the SAME length, so every offset into the page
# still points at the same character and excerpts stay exact.
_PAGE_NUMBERISH = re.compile(r"^(?:page\s+)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?$", re.I)
_EDGE_LINES = 5  # how many lines at each end of a page can be a header or footer
_MAX_EDGE_LEN = 120
_MAX_DROP_RATIO = 0.4  # never blank more than this share of a page


def _edges(pages: list["Page"]) -> tuple[list[set[str]], list[set[str]]]:
    tops, bottoms = [], []
    for pg in pages:
        lines = [s.strip() for s in pg.text.splitlines()]
        tops.append({s for s in lines[:_EDGE_LINES] if s and len(s) <= _MAX_EDGE_LEN})
        bottoms.append({s for s in lines[-_EDGE_LINES:] if s and len(s) <= _MAX_EDGE_LEN})
    return tops, bottoms


def strip_running_headers(pages: list["Page"]) -> list["Page"]:
    """Blank out lines that repeat at the SAME edge (top or bottom) across pages.

    Position matters: a phrase that happens to appear twice in the body is not a header,
    but one that sits at the top of every page is. On a two-page document the line must
    appear on both pages; on longer ones, on at least 60% of them.
    """
    if len(pages) < 2:
        return pages
    tops, bottoms = _edges(pages)
    need = len(pages) if len(pages) == 2 else max(2, int(len(pages) * 0.6))

    def repeated(sets: list[set[str]]) -> set[str]:
        counts: dict[str, int] = {}
        for s in sets:
            for line in s:
                counts[line] = counts.get(line, 0) + 1
        return {k for k, v in counts.items() if v >= need}

    head, foot = repeated(tops), repeated(bottoms)
    if not head and not foot:
        return pages

    def _drops(pg: "Page") -> list[bool]:
        lines = pg.text.splitlines()
        n = len(lines)
        out = []
        for i, line in enumerate(lines):
            s = line.strip()
            at_top, at_bottom = i < _EDGE_LINES, i >= n - _EDGE_LINES
            out.append(bool(s) and ((at_top and s in head) or (at_bottom and s in foot)
                                    or ((at_top or at_bottom) and bool(_PAGE_NUMBERISH.match(s)))))
        return out

    # Safety valve, applied per page: on a short page every line sits inside the edge window,
    # so a page whose body genuinely repeats could be erased completely. Losing real clauses
    # is far worse than leaving a header in an excerpt, so a page that would lose too large a
    # share of its content is left exactly as it was while the others are still cleaned.
    out = []
    for pg in pages:
        lines = pg.text.splitlines()
        plan = _drops(pg)
        content = sum(1 for line in lines if line.strip())
        if content and sum(plan) / content > _MAX_DROP_RATIO:
            out.append(pg)
            continue
        kept = [" " * len(line) if drop else line  # same length: offsets stay valid
                for line, drop in zip(lines, plan)]
        out.append(Page(pg.seq, pg.page_number, pg.locator, "\n".join(kept)))
    return out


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
