"""Deterministic, evidence-first extraction of contract fields.

Each extractor returns Candidates whose ``excerpt`` is a verbatim slice of the page text, so the
evidence check in extraction.py can always find it. Nothing here guesses: when a pattern does not
match, nothing is returned and the field is reported as 'not_found'.

These are heuristics for English-language contracts. They find what is there, with a confidence
that only RANKS competing candidates (it is not a probability that the value is correct).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Callable

from dealwise.intelligence.evidence import Page, normalize, sentence_around, sentence_with_context, tidy
from dealwise.intelligence.schema import find_dates, parse_count


@dataclass
class Candidate:
    field_key: str
    value: object
    page_number: int | None
    locator: str
    excerpt: str
    confidence: float
    method: str = "rule"
    model: str | None = None
    item_index: int = 0


def _cand(key, value, page: Page, text, start, end, conf, idx=0) -> Candidate:
    return Candidate(key, value, page.page_number, page.locator, tidy(sentence_with_context(text, start, end)), conf, item_index=idx)


def _scan(pages: list[Page], pattern: re.Pattern, key: str, conf: float, value=lambda m, t: None, first=True, flags=0):
    out = []
    for pg in pages:
        for m in pattern.finditer(pg.text):
            v = value(m, pg.text)
            if v is None:
                continue
            out.append(_cand(key, v, pg, pg.text, m.start(), m.end(), conf))
            if first:
                return out
    return out


def _sentence_value(m, t):
    return tidy(sentence_with_context(t, m.start(), m.end()), 600)


# ----------------------------------------------------------------------------- dates -------------
_EFFECTIVE = re.compile(r"(?:effective\s+(?:as\s+of|date)|commenc\w+\s+(?:on|as\s+of)|dated\s+(?:as\s+of)?|"
                        r"entered\s+into\s+(?:on|as\s+of)|made\s+(?:and\s+entered\s+into\s+)?(?:on|as\s+of))", re.I)
_EXPIRY = re.compile(r"(?:expir\w+|expiration\s+date|end\s+date|(?:shall\s+)?terminates?\s+on|until|through)\b", re.I)


def _date_after(pattern: re.Pattern, key: str, conf: float, pages: list[Page]) -> list[Candidate]:
    for pg in pages:
        for m in pattern.finditer(pg.text):
            window = pg.text[m.end(): m.end() + 90]
            found = find_dates(window)
            if found:
                d: date = found[0][0]
                return [_cand(key, d.isoformat(), pg, pg.text, m.start(), m.end() + found[0][2], conf)]
    return []


def effective_date(pages, **_):
    return _date_after(_EFFECTIVE, "effective_date", 0.8, pages)


def expiry_date(pages, **_):
    return _date_after(_EXPIRY, "expiry_date", 0.65, pages)


# --------------------------------------------------------------------------- renewal -------------
_AUTO = re.compile(r"automatically\s+renew\w*|auto-?renew\w*|renew\w*\s+(?:automatically|for\s+successive)|"
                   r"shall\s+renew\s+for", re.I)
_NEG = re.compile(r"(?:not|no|nor|without)\s+(?:\w+\s+){0,3}$", re.I)


def auto_renewal(pages, **_):
    for pg in pages:
        for m in _AUTO.finditer(pg.text):
            before = pg.text[max(0, m.start() - 40): m.start()]
            negated = bool(_NEG.search(before))
            return [_cand("auto_renewal", not negated, pg, pg.text, m.start(), m.end(), 0.75)]
    return []


def renewal_terms(pages, **_):
    return _scan(pages, re.compile(r"\brenew\w*", re.I), "renewal_terms", 0.6, _sentence_value)


# ----------------------------------------------------------------------------- money -------------
_CUR = r"USD|EUR|GBP|INR|CAD|AUD|CHF|JPY|SGD|AED|CNY|SEK|NZD"
_MONEY = re.compile(rf"(?:(?P<c1>{_CUR})\s?(?P<a1>\d[\d,]*(?:\.\d+)?)|(?P<s>[$€£₹])\s?(?P<a2>\d[\d,]*(?:\.\d+)?)|"
                    rf"(?P<a3>\d[\d,]*(?:\.\d+)?)\s?(?P<c3>{_CUR})\b)")
_SYM = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}
_STRONG = re.compile(r"total|aggregate|contract\s+(?:value|price|sum)|not\s+to\s+exceed|purchase\s+price|"
                     r"annual\s+fees?|consideration", re.I)
_WEAK = re.compile(r"fees?|price|amount|charges?|payable|pay\b", re.I)


def contract_value(pages, **_):
    best: tuple[float, Candidate] | None = None
    for pg in pages:
        for m in _MONEY.finditer(pg.text):
            raw = m.group("a1") or m.group("a2") or m.group("a3")
            cur = m.group("c1") or m.group("c3") or _SYM[m.group("s")]
            try:
                amount = float(raw.replace(",", ""))
            except ValueError:
                continue
            tail = pg.text[m.end(): m.end() + 2]
            if amount < 1 or tail.strip().startswith("%"):
                continue
            sent = sentence_around(pg.text, m.start(), m.end())
            score = 0.35 + (0.3 if _STRONG.search(sent) else 0.0) + (0.1 if _WEAK.search(sent) else 0.0)
            if m.group("s") == "$":
                score -= 0.1  # "$" does not say which dollar
            c = _cand("contract_value", {"amount": raw, "currency": cur}, pg, pg.text, m.start(), m.end(), round(score, 2))
            if best is None or c.confidence > best[0]:
                best = (c.confidence, c)
    return [best[1]] if best else []


_PAY = re.compile(r"\bnet\s+\d{1,3}\b|(?:payable|due)\s+within\s+\w+(?:\s*\(\d+\))?\s+(?:calendar\s+|business\s+)?days|"
                  r"within\s+\w+(?:\s*\(\d+\))?\s+(?:calendar\s+|business\s+)?days\s+(?:of|after|from)\s+(?:the\s+)?"
                  r"(?:date\s+of\s+)?(?:receipt\s+of\s+)?(?:the\s+)?invoice|invoices?\s+(?:shall\s+be\s+)?(?:paid|due|payable)", re.I)


def payment_terms(pages, **_):
    return _scan(pages, _PAY, "payment_terms", 0.7, _sentence_value)


# -------------------------------------------------------------------------- termination ----------
_TERM = re.compile(r"terminat\w+", re.I)
_TERM_CTX = re.compile(r"for\s+convenience|for\s+cause|upon\s+(?:\w+\s+){0,2}notice|material\s+breach|"
                       r"may\s+terminate|right\s+to\s+terminate|terminate\s+this\s+agreement", re.I)


def termination_clauses(pages, **_):
    best = None
    for pg in pages:
        for m in _TERM.finditer(pg.text):
            sent = sentence_with_context(pg.text, m.start(), m.end())
            score = len(_TERM_CTX.findall(sent))
            if score and (best is None or score > best[0]):
                best = (score, pg, m, sent)
    if not best:
        return []
    _, pg, m, sent = best
    return [_cand("termination_clauses", tidy(sent, 600), pg, pg.text, m.start(), m.end(), 0.65)]


_PERIOD = re.compile(r"(?P<tok>\d{1,3}|[a-z]+(?:[- ][a-z]+)?)(?:\s*\((?P<dg>\d{1,3})\))?\s+"
                     r"(?:(?:calendar|business|working)\s+)?(?P<unit>days?|weeks?|months?)\b", re.I)
_NOTICE_CTX = re.compile(r"terminat|cancel", re.I)  # termination notice only; non-renewal notice is a renewal term
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}


def notice_period_days(pages, **_):
    for pg in pages:
        for m in re.finditer(r"\bnotice\b", pg.text, re.I):
            sent = sentence_with_context(pg.text, m.start(), m.end())
            if not _NOTICE_CTX.search(sent):
                continue
            for pm in _PERIOD.finditer(sent):
                n = parse_count(pm.group("dg") or pm.group("tok"))
                if n is None:
                    continue
                days = n * _UNIT_DAYS[pm.group("unit").lower().rstrip("s")]
                return [_cand("notice_period_days", days, pg, pg.text, m.start(), m.end(), 0.7)]
    return []


# -------------------------------------------------------------------------- clauses -------------
def _first_sentence(key, pattern, conf):
    def fn(pages, **_):
        return _scan(pages, re.compile(pattern, re.I), key, conf, _sentence_value)
    return fn


liability_limitation = _first_sentence(
    "liability_limitation",
    r"limitation\s+of\s+liability|in\s+no\s+event\s+shall|aggregate\s+liability|liability\s+(?:shall|will)\s+not\s+exceed|"
    r"(?:shall|will)\s+not\s+be\s+liable\s+for\s+(?:any\s+)?(?:indirect|consequential|special)", 0.7)
indemnification = _first_sentence("indemnification", r"indemnif\w+", 0.7)
confidentiality = _first_sentence(
    "confidentiality", r"confidential\s+information|non-?disclosure|(?:keep|hold)\s+[^.]{0,40}confidential", 0.7)

def _place(name: str) -> str:
    return rf"(?P<{name}>[A-Z][A-Za-z.&' -]{{2,60}}?)(?=\s*(?:[,.;:]|\s(?:without|and|excluding|applicable|shall|will|for|to|in)\b|$))"


def _picked(m) -> str:
    """The text of whichever place group matched (each alternative has its own group name)."""
    val = next(v for k, v in m.groupdict().items() if k.startswith("j") and v)
    return re.sub(r"\s+", " ", val).strip(" .,")
_GOV = re.compile(rf"governed\s+by(?:\s+and\s+(?:construed|interpreted)\s+(?:in\s+accordance\s+)?with)?\s+the\s+laws?\s+of\s+(?:the\s+)?{_place('j1')}|"
                  rf"governing\s+law\s*[:\-]\s*{_place('j2')}")
_JUR = re.compile(rf"(?:exclusive\s+|non-exclusive\s+)?jurisdiction\s+of\s+(?:the\s+)?(?:(?:state\s+and\s+federal\s+)?courts?\s+(?:of|in|located\s+in|sitting\s+in)\s+)?(?:the\s+)?{_place('j1')}|"
                  rf"venue\s+(?:shall\s+be|lies|will\s+be)\s+(?:in|at)\s+(?:the\s+)?{_place('j2')}|"
                  rf"arbitration[^.]{{0,60}}?(?:seated\s+in|in|at)\s+{_place('j3')}|"
                  rf"courts?\s+(?:of|in|located\s+in|sitting\s+in)\s+(?:the\s+)?{_place('j4')}(?=\s+(?:shall|will|have|has)\b)")


def governing_law(pages, **_):
    return _scan(pages, _GOV, "governing_law", 0.8, lambda m, t: _picked(m))


def jurisdiction(pages, **_):
    return _scan(pages, _JUR, "jurisdiction", 0.75, lambda m, t: _picked(m))


# ---------------------------------------------------------------------------- parties ------------
_PARTIES = re.compile(r"between\s+(?P<a>[A-Z][^,;()\n]{1,100}?)(?:,?\s*(?:a|an)\s+[^,()]{2,60})?\s*(?:\([^)]*\))?\s*,?\s*"
                      r"and\s+(?P<b>[A-Z][^,;()\n]{1,100}?)(?:,?\s*(?:a|an)\s+[^,()]{2,60})?\s*(?:\(|,|\.\s|\n|$)")


def parties(pages, **_):
    for pg in pages[:2]:
        for m in _PARTIES.finditer(pg.text):
            a, b = (re.sub(r"\s+", " ", m.group(k)).strip(" .,") for k in ("a", "b"))
            if re.search(r"\b(parties|terms|conditions|schedule)\b", a + " " + b, re.I) or a.lower() == b.lower():
                continue
            return [_cand("parties", [a, b], pg, pg.text, m.start(), m.end(), 0.6)]
    return []


_TYPES = (
    (r"master\s+services?\s+agreement", "Master Services Agreement"),
    (r"statement\s+of\s+work", "Statement of Work"),
    (r"non-?disclosure|confidentiality\s+agreement|\bnda\b", "Non-Disclosure Agreement"),
    (r"software\s+as\s+a\s+service|\bsaas\b", "SaaS Agreement"),
    (r"licen[cs]e\s+agreement|software\s+licen[cs]e", "License Agreement"),
    (r"services?\s+agreement", "Services Agreement"),
    (r"purchase\s+(?:order|agreement)|supply\s+agreement", "Purchase / Supply Agreement"),
    (r"lease", "Lease"),
    (r"employment\s+agreement", "Employment Agreement"),
    (r"consulting\s+agreement", "Consulting Agreement"),
    (r"amendment|addendum", "Amendment"),
)
_TITLE_WORDS = re.compile(r"agreement|contract|terms|order|statement\s+of\s+work|lease|licen[cs]e|nda|non-?disclosure|"
                          r"amendment|addendum", re.I)


def contract_title(pages, **_):
    if not pages:
        return []
    pg = pages[0]
    for line in pg.text.splitlines():
        line = line.strip()
        if len(line) < 4:
            continue
        if len(line) <= 120 and _TITLE_WORDS.search(line):
            return [Candidate("contract_title", line, pg.page_number, pg.locator, tidy(line), 0.6)]
        break  # the first non-empty line is not a title: do not hunt further
    return []


def contract_type(pages, **_):
    if not pages:
        return []
    pg = pages[0]
    head = pg.text[:800]
    for pat, label in _TYPES:
        m = re.search(pat, head, re.I)
        if m:
            return [_cand("contract_type", label, pg, head, m.start(), m.end(), 0.6)]
    return []


def vendor(pages, vendor_name: str | None = None, **_):
    """The vendor on the DealWise record, reported only if the document actually NAMES it.

    Matching uses the FULL name as recorded (e.g. "Northwind Cloud Ltd"), or its name without a
    trailing legal suffix when that leaves at least two words. A single remaining word is far too
    generic ("Other Co" -> "other" would match "the other party"), so single-word names must match
    exactly as written (or in capitals). A false match here would present an unrelated sentence as
    evidence, so when in doubt this returns nothing.
    """
    from dealwise.services.vendors import normalize_name

    name = re.sub(r"\s+", " ", (vendor_name or "")).strip()
    if not name:
        return []
    words = [w for w in re.split(r"\s+", name) if w]
    core_words = normalize_name(name).split()
    patterns: list[re.Pattern] = []

    def words_pattern(ws, flags):
        return re.compile(r"(?<![A-Za-z0-9])" + r"[\s,.-]+".join(re.escape(w.strip(".,")) for w in ws) + r"(?![A-Za-z0-9])", flags)

    if len(words) >= 2:
        patterns.append(words_pattern(words, re.I))
        if len(core_words) >= 2 and core_words != [w.lower() for w in words]:
            patterns.append(words_pattern(core_words, re.I))
    else:  # one word: exact case as recorded, or ALL CAPS, never a lower-case common word
        patterns += [words_pattern(words, 0), words_pattern([words[0].upper()], 0)]
    for pg in pages:
        for pat in patterns:
            m = pat.search(pg.text)
            if m:
                return [_cand("vendor", vendor_name, pg, pg.text, m.start(), m.end(), 0.7)]
    return []


_OBLIG = re.compile(r"\b(?:shall|must|agrees?\s+to|is\s+required\s+to)\s+(?:\w+\s+){0,2}?"
                    r"(?:deliver|provide|pay|perform|maintain|notify|ensure|comply|supply|complete|remit|keep|return|report|"
                    r"indemnify|protect|issue|submit|support)\w*", re.I)


def obligations(pages, limit: int = 8, **_):
    out, seen = [], set()
    for pg in pages:
        for m in _OBLIG.finditer(pg.text):
            sent = tidy(sentence_around(pg.text, m.start(), m.end()), 400)
            key = normalize(sent)
            if key in seen or len(sent) < 25:
                continue
            seen.add(key)
            out.append(Candidate("obligations", sent, pg.page_number, pg.locator, sent, 0.4, item_index=len(out) + 1))
            if len(out) >= limit:
                return out
    return out


EXTRACTORS: dict[str, Callable] = {
    "contract_title": contract_title, "contract_type": contract_type, "parties": parties, "vendor": vendor,
    "effective_date": effective_date, "expiry_date": expiry_date, "auto_renewal": auto_renewal,
    "renewal_terms": renewal_terms, "contract_value": contract_value, "payment_terms": payment_terms,
    "termination_clauses": termination_clauses, "notice_period_days": notice_period_days,
    "liability_limitation": liability_limitation, "indemnification": indemnification,
    "confidentiality": confidentiality, "governing_law": governing_law, "jurisdiction": jurisdiction,
    "obligations": obligations,
}  # fmt: skip


def run_rules(pages: list[Page], vendor_name: str | None = None) -> list[Candidate]:
    out: list[Candidate] = []
    for key, fn in EXTRACTORS.items():
        out.extend(fn(pages, vendor_name=vendor_name))
    return out
