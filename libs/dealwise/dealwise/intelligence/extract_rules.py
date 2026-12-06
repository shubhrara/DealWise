"""Deterministic, evidence-first extraction of contract fields.

Each extractor returns Candidates whose ``excerpt`` is a verbatim slice of the page text, so the
evidence check in extraction.py can always find it. Nothing here guesses: when a pattern does not
match, nothing is returned and the field is reported as 'not_found'.

These are heuristics for English-language contracts. They find what is there, with a confidence
that only RANKS competing candidates (it is not a probability that the value is correct).
"""

from __future__ import annotations

import re
from functools import lru_cache
from dataclasses import dataclass
from datetime import date
from typing import Callable

from dealwise.intelligence.evidence import Page, normalize, sentence_around, sentence_with_context, tidy
from dealwise.intelligence.schema import find_dates, parse_count


@lru_cache(maxsize=512)
def _flat(text: str) -> str:
    """Line breaks replaced by single spaces, with the LENGTH PRESERVED.

    Real contracts wrap clauses mid-phrase ("the courts of Hennepin\nCounty, Minnesota";
    "shall not exceed Four\nHundred and Eighty Thousand"), which stops a pattern from
    matching across the break. Flattening fixes every rule at once, and because the
    substitution is one character for one, every offset still points at the same character
    in the stored page text, so evidence excerpts stay exact.
    """
    return text.replace("\r", " ").replace("\n", " ")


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
        for m in pattern.finditer(_flat(pg.text)):
            v = value(m, _flat(pg.text))
            if v is None:
                continue
            out.append(_cand(key, v, pg, _flat(pg.text), m.start(), m.end(), conf))
            if first:
                return out
    return out


def _sentence_value(m, t):
    return tidy(sentence_with_context(t, m.start(), m.end()), 600)


# ----------------------------------------------------------------------------- dates -------------
# A contract states its EXECUTION date first, in the preamble ("entered into on 17 April"), and
# its COMMENCEMENT date later, in the term clause ("shall commence on 1 May (the 'Effective
# Date')"). Taking the first match therefore picks the signing date, which is a different fact
# (it is stored separately as the contract's signed_date). Commencement wording outranks
# execution wording wherever both appear, and an explicit "(the 'Effective Date')" label
# outranks both.
_EFF_STRONG = re.compile(r"(?:effective\s+(?:as\s+of|from)|effective\s+date\s*(?:of|is|:|shall\s+be)|"
                         r"commenc\w+\s+(?:on|as\s+of)|shall\s+(?:begin|start|commence)\s+on|"
                         r"(?:shall\s+)?takes?\s+effect\s+(?:on|from)|(?:begins?|starts?)\s+on)", re.I)
_EFF_WEAK = re.compile(r"(?:dated\s+(?:as\s+of\s+)?|entered\s+into\s+(?:on|as\s+of)|"
                       r"made\s+(?:and\s+entered\s+into\s+)?(?:on|as\s+of)|executed\s+on)", re.I)
# Contracts label the start date in several ways; all of them are the same fact.
_EFF_LABEL = re.compile(r"[(\s]the\s+[\"“]?(?:effective|commencement|start)\s+date[\"”]?", re.I)
_EXPIRY = re.compile(r"(?:expir\w+|expiration\s+date|end\s+date|(?:shall\s+)?terminates?\s+on|"
                     r"shall\s+end\s+on|(?:remain\s+in\s+force|continue)\s+until|"
                     r"(?:completed|delivered|performed)\s+(?:no\s+later\s+than|by)|until|through)\b", re.I)


def _dates_after(pattern: re.Pattern, pages: list[Page]):
    """Every (page, match, date, end offset) the pattern introduces, in document order."""
    for pg in pages:
        for m in pattern.finditer(_flat(pg.text)):
            found = find_dates(_flat(pg.text)[m.end(): m.end() + 90])
            if found:
                yield pg, m, found[0][0], m.end() + found[0][2]


def _date_after(pattern: re.Pattern, key: str, conf: float, pages: list[Page]) -> list[Candidate]:
    for pg, m, d, end in _dates_after(pattern, pages):
        return [_cand(key, d.isoformat(), pg, _flat(pg.text), m.start(), end, conf)]
    return []


def effective_date(pages, **_):
    """The date the agreement starts, not the date it was signed."""
    best: tuple[float, object] | None = None
    for strength, pattern in ((2.0, _EFF_STRONG), (1.0, _EFF_WEAK)):
        for pg, m, d, end in _dates_after(pattern, pages):
            score = strength
            # "... on 1 May 2023 (the 'Effective Date')" is the clearest statement there is.
            if _EFF_LABEL.search(_flat(pg.text)[end: end + 60]):
                score += 2.0
            if best is None or score > best[0]:
                conf = 0.85 if score >= 2.0 else 0.6
                best = (score, _cand("effective_date", d.isoformat(), pg, _flat(pg.text), m.start(), end, conf))
    return [best[1]] if best else []


def expiry_date(pages, **_):
    return _date_after(_EXPIRY, "expiry_date", 0.65, pages)


# --------------------------------------------------------------------------- renewal -------------
_AUTO = re.compile(r"automatically\s+renew\w*|auto-?renew\w*|renew\w*\s+(?:automatically|for\s+successive)|"
                   r"shall\s+renew\s+for|continue\s+automatically|"
                   r"(?:continue|roll(?:s|ing)?\s+over)\s+(?:automatically\s+)?on\s+a\s+rolling", re.I)
_NEG = re.compile(r"(?:not|no|nor|without)\s+(?:\w+\s+){0,3}$", re.I)


def auto_renewal(pages, **_):
    for pg in pages:
        for m in _AUTO.finditer(_flat(pg.text)):
            before = _flat(pg.text)[max(0, m.start() - 40): m.start()]
            negated = bool(_NEG.search(before))
            return [_cand("auto_renewal", not negated, pg, _flat(pg.text), m.start(), m.end(), 0.75)]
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
# A figure followed by "per annum" / "each month" is a rate, not the value of the agreement.
_RATE_TAIL = re.compile(r"\s*(?:per|each|a|an|/)\s*(?:annum|year|month|quarter|week|day|hour|user|seat)", re.I)


def contract_value(pages, **_):
    best: tuple[float, Candidate] | None = None
    for pg in pages:
        for m in _MONEY.finditer(_flat(pg.text)):
            raw = m.group("a1") or m.group("a2") or m.group("a3")
            cur = m.group("c1") or m.group("c3") or _SYM[m.group("s")]
            try:
                amount = float(raw.replace(",", ""))
            except ValueError:
                continue
            tail = _flat(pg.text)[m.end(): m.end() + 2]
            if amount < 1 or tail.strip().startswith("%"):
                continue
            flat = _flat(pg.text)
            sent = sentence_around(flat, m.start(), m.end())
            score = 0.35 + (0.3 if _STRONG.search(sent) else 0.0) + (0.1 if _WEAK.search(sent) else 0.0)
            if m.group("s") == "$":
                score -= 0.1  # "$" does not say which dollar
            # One sentence often holds a rate AND a total ("an annual charge of GBP 185,000 per
            # annum, giving a total of GBP 555,000"). Both match the same sentence cues, so the
            # amount standing nearest a "total"/"not to exceed" cue wins, and a figure that is
            # explicitly a rate is pushed down.
            near = min((abs(m.start() - (s.start() + flat.index(sent) if sent in flat else 0))
                        for s in _STRONG.finditer(sent)), default=None)
            if near is not None:
                score += 0.12 if near <= 60 else 0.0
            if _RATE_TAIL.match(flat[m.end(): m.end() + 24]):
                score -= 0.25  # "per annum" / "per month": a rate, not the contract value
            c = _cand("contract_value", {"amount": raw, "currency": cur}, pg, flat, m.start(), m.end(), round(score, 2))
            if best is None or c.confidence > best[0]:
                best = (c.confidence, c)
    return [best[1]] if best else []


# Real invoicing clauses say "that invoice" / "such invoice", put words between "pay" and
# "invoice" ("each correctly rendered and undisputed invoice"), spell the number out after
# "net", and use "invoices are due" as often as "invoices shall be due".
_PAY = re.compile(r"\bnet\s+(?:\d{1,3}|\w+(?:[- ]\w+)?\s*\(\d{1,3}\))\b|"
                  r"(?:payable|due)\s+within\s+\w+(?:[- ]\w+)?(?:\s*\(\d+\))?\s+(?:calendar\s+|business\s+)?days|"
                  r"within\s+\w+(?:[- ]\w+)?(?:\s*\(\d+\))?\s+(?:calendar\s+|business\s+)?days\s+(?:of|after|from)\s+"
                  r"(?:the\s+)?(?:date\s+of\s+)?"
                  # "...of receipt", "...of receipt of that invoice" and "...of the invoice" all occur
                  r"(?:receipt(?:\s+of\s+(?:the|that|such|each|its)?\s*invoice)?|(?:the|that|such|each|its)?\s*invoice)|"
                  r"invoices?\s+(?:shall\s+be\s+|are\s+|is\s+|will\s+be\s+)?(?:paid|due|payable)", re.I)


def payment_terms(pages, **_):
    return _scan(pages, _PAY, "payment_terms", 0.7, _sentence_value)


# -------------------------------------------------------------------------- termination ----------
_TERM = re.compile(r"terminat\w+", re.I)
_TERM_CTX = re.compile(r"for\s+convenience|for\s+cause|upon\s+(?:\w+\s+){0,2}notice|material\s+breach|"
                       r"may\s+terminate|right\s+to\s+terminate|terminate\s+this\s+agreement", re.I)


def termination_clauses(pages, **_):
    best = None
    for pg in pages:
        for m in _TERM.finditer(_flat(pg.text)):
            sent = sentence_with_context(_flat(pg.text), m.start(), m.end())
            score = len(_TERM_CTX.findall(sent))
            if score and (best is None or score > best[0]):
                best = (score, pg, m, sent)
    if not best:
        return []
    _, pg, m, sent = best
    return [_cand("termination_clauses", tidy(sent, 600), pg, _flat(pg.text), m.start(), m.end(), 0.65)]


_PERIOD = re.compile(r"(?P<tok>\d{1,3}|[a-z]+(?:[- ][a-z]+)?)(?:\s*\((?P<dg>\d{1,3})\))?\s+"
                     r"(?:(?:calendar|business|working)\s+)?(?P<unit>days?|weeks?|months?)\b", re.I)
_NOTICE_CTX = re.compile(r"terminat|cancel", re.I)  # termination notice only; non-renewal notice is a renewal term
_RENEWAL_CTX = re.compile(r"renew|non-?renewal|extend\w*\s+term", re.I)
_CONVENIENCE = re.compile(r"for\s+convenience|at\s+any\s+time|may\s+terminate", re.I)
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}


def notice_period_days(pages, **_):
    """Notice required to TERMINATE, not notice required to stop a renewal.

    A contract usually states both ("90 days' notice of non-renewal" in the term clause,
    "60 days' notice to terminate for convenience" in the termination clause). Taking the
    first number found picks whichever happens to come first on the page, which understates
    or overstates how hard the agreement is to exit, so candidates are scored instead.
    """
    best: tuple[float, object] | None = None
    for pg in pages:
        for m in re.finditer(r"\bnotice\b", _flat(pg.text), re.I):
            sent = sentence_with_context(_flat(pg.text), m.start(), m.end())
            if not _NOTICE_CTX.search(sent):
                continue
            renewal, terminates = bool(_RENEWAL_CTX.search(sent)), bool(re.search(r"terminat", sent, re.I))
            if renewal and not terminates:
                continue  # a pure non-renewal notice: that is a renewal term, not this field
            score = 1.0
            if terminates and not renewal:
                score += 1.0           # unambiguously about termination
            if _CONVENIENCE.search(sent):
                score += 0.5           # termination for convenience is the usual exit route
            for pm in _PERIOD.finditer(sent):
                n = parse_count(pm.group("dg") or pm.group("tok"))
                if n is None:
                    continue
                days = n * _UNIT_DAYS[pm.group("unit").lower().rstrip("s")]
                if best is None or score > best[0]:
                    best = (score, _cand("notice_period_days", days, pg, _flat(pg.text),
                                         m.start(), m.end(), 0.7))
                break
    return [best[1]] if best else []


# -------------------------------------------------------------------------- clauses -------------
def _first_sentence(key, pattern, conf):
    def fn(pages, **_):
        return _scan(pages, re.compile(pattern, re.I), key, conf, _sentence_value)
    return fn


liability_limitation = _first_sentence(
    "liability_limitation",
    r"limitation\s+of\s+liability|in\s+no\s+event\s+shall|aggregate\s+liability|"
    r"(?:total|aggregate|overall|maximum)\s+liability|liability[^.]{0,40}?(?:shall|will)\s+not\s+exceed|"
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
# A place can be written with commas ("Hennepin County, Minnesota"; "the Borough of Manhattan,
# City of New York"), and the clause often puts the word "jurisdiction" LAST
# ("the courts of X shall have exclusive jurisdiction"), so that shape needs its own pattern.
_PLACE_COMMAS = r"[A-Z][A-Za-z.&' -]{2,60}(?:,\s*[A-Z][A-Za-z.&' -]{2,40}){0,2}"
_JUR = re.compile(rf"(?i:(?:exclusive\s+|non-exclusive\s+)?jurisdiction\s+of\s+(?:the\s+)?(?:(?:state\s+and\s+federal\s+)?courts?\s+(?:of|in|at|located\s+in|sitting\s+in)\s+)?(?:the\s+)?){_place('j1')}|"
                  rf"(?i:venue\s+(?:shall\s+be|lies|will\s+be)\s+(?:in|at)\s+(?:the\s+)?){_place('j2')}|"
                  rf"(?i:arbitration[^.]{{0,60}}?(?:seated\s+in|in|at)\s+){_place('j3')}|"
                  rf"(?i:courts?\s+(?:of|in|at|located\s+in|sitting\s+in)\s+(?:the\s+)?)(?P<j5>{_PLACE_COMMAS})"
                  rf"(?i:\s+(?:shall|will)\s+have\s+(?:exclusive\s+|non-exclusive\s+)?jurisdiction)|"
                  rf"(?i:courts?\s+(?:of|in|at|located\s+in|sitting\s+in)\s+(?:the\s+)?){_place('j4')}(?=(?i:\s+(?:shall|will|have|has)\b))")


def governing_law(pages, **_):
    return _scan(pages, _GOV, "governing_law", 0.8, lambda m, t: _picked(m))


def jurisdiction(pages, **_):
    return _scan(pages, _JUR, "jurisdiction", 0.75, lambda m, t: _picked(m))


# ---------------------------------------------------------------------------- parties ------------
_PARTIES = re.compile(r"between\s+(?P<a>[A-Z][^,;()\n]{1,100}?)(?:,?\s*(?:a|an)\s+[^,()]{2,60})?\s*(?:\([^)]*\))?\s*,?\s*"
                      r"and\s+(?P<b>[A-Z][^,;()\n]{1,100}?)(?:,?\s*(?:a|an)\s+[^,()]{2,60})?\s*(?:\(|,|\.\s|\n|$)")


def parties(pages, **_):
    for pg in pages[:2]:
        for m in _PARTIES.finditer(_flat(pg.text)):
            a, b = (re.sub(r"\s+", " ", m.group(k)).strip(" .,") for k in ("a", "b"))
            if re.search(r"\b(parties|terms|conditions|schedule)\b", a + " " + b, re.I) or a.lower() == b.lower():
                continue
            return [_cand("parties", [a, b], pg, _flat(pg.text), m.start(), m.end(), 0.6)]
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
    head = _flat(pg.text)[:800]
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
            m = pat.search(_flat(pg.text))
            if m:
                return [_cand("vendor", vendor_name, pg, _flat(pg.text), m.start(), m.end(), 0.7)]
    return []


_OBLIG = re.compile(r"\b(?:shall|must|agrees?\s+to|is\s+required\s+to)\s+(?:\w+\s+){0,2}?"
                    r"(?:deliver|provide|pay|perform|maintain|notify|ensure|comply|supply|complete|remit|keep|return|report|"
                    r"indemnify|protect|issue|submit|support)\w*", re.I)


def obligations(pages, limit: int = 8, **_):
    out, seen = [], set()
    for pg in pages:
        for m in _OBLIG.finditer(_flat(pg.text)):
            sent = tidy(sentence_around(_flat(pg.text), m.start(), m.end()), 400)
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
