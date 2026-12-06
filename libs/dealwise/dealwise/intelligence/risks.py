"""Evidence-based risk screening. Deterministic rules over the stored text.

Two kinds of observation, never mixed up:
  * kind='present': a clause was found and looks unfavourable; it ALWAYS carries the excerpt and page;
  * kind='missing': an expected clause was not found; there is no excerpt (there is nothing to quote)
    and the explanation says the text may simply not contain it, e.g. scanned pages.
Rules flag things to look at. They do not decide that a clause is illegal or unfair.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from dealwise.intelligence.evidence import Page, sentence_with_context, tidy
from dealwise.intelligence.extract_rules import _PERIOD, _UNIT_DAYS, run_rules
from dealwise.intelligence.schema import parse_count


@dataclass
class RiskHit:
    rule_id: str
    title: str
    severity: str  # high | medium | low | info
    kind: str  # present | missing
    explanation: str
    page_number: int | None = None
    locator: str | None = None
    excerpt: str | None = None


def _hit(rule_id, title, severity, explanation, page: Page, text, m, kind="present") -> RiskHit:
    return RiskHit(rule_id, title, severity, kind, explanation, page.page_number, page.locator,
                   tidy(sentence_with_context(text, m.start(), m.end())))


def _first(pages, pattern, rule_id, title, severity, explanation, extra=None):
    rx = re.compile(pattern, re.I)
    for pg in pages:
        for m in rx.finditer(pg.text):
            sent = sentence_with_context(pg.text, m.start(), m.end())
            if extra is None or extra(sent):
                return [_hit(rule_id, title, severity, explanation, pg, pg.text, m)]
    return []


_MUTUAL = re.compile(r"either\s+party|each\s+party|both\s+parties|the\s+parties|mutual", re.I)


def long_notice(pages):
    out = []
    for pg in pages:
        for m in re.finditer(r"\bnotice\b", pg.text, re.I):
            sent = sentence_with_context(pg.text, m.start(), m.end())
            if not re.search(r"terminat|cancel|non-?renew|renew", sent, re.I):
                continue
            for pm in _PERIOD.finditer(sent):
                n = parse_count(pm.group("dg") or pm.group("tok"))
                if n is None:
                    continue
                days = n * _UNIT_DAYS[pm.group("unit").lower().rstrip("s")]
                if days > 90:
                    sev = "high" if days > 180 else "medium"
                    out.append(RiskHit(
                        "R-LONG-NOTICE", "Long notice period", sev, "present",
                        f"A notice period of about {days} days applies to termination or renewal. Long notice "
                        "periods make it slow and costly to exit or to stop an automatic renewal.",
                        pg.page_number, pg.locator, tidy(sent)))
                    return out
    return out


def one_sided_termination(pages):
    rx = re.compile(r"terminat\w+", re.I)
    for pg in pages:
        for m in rx.finditer(pg.text):
            sent = sentence_with_context(pg.text, m.start(), m.end())
            if re.search(r"for\s+convenience|at\s+any\s+time|without\s+cause", sent, re.I) and not _MUTUAL.search(sent):
                who = re.search(r"(?:the\s+)?([A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*)?|vendor|supplier|provider|customer|client|"
                                r"company|licensor|licensee|buyer|seller)\s+(?:may|shall\s+have\s+the\s+right\s+to|has\s+the\s+right\s+to)\s+terminat", sent, re.I)
                if who:
                    return [RiskHit(
                        "R-ONE-SIDED-TERMINATION", "Termination right may favour one party", "medium", "present",
                        f"Only '{who.group(1).strip()}' appears to be able to terminate without cause. Check whether the "
                        "other party has a comparable right.", pg.page_number, pg.locator, tidy(sent))]
    return []


def screen(pages: list[Page], vendor_name: str | None = None) -> list[RiskHit]:
    hits: list[RiskHit] = []
    found = {c.field_key: c for c in run_rules(pages, vendor_name)}

    ar = found.get("auto_renewal")
    if ar and ar.value is True:
        hits.append(RiskHit("R-AUTO-RENEW", "Automatic renewal", "medium", "present",
                            "The agreement renews by itself. If the opt-out notice date is missed you may be committed "
                            "to another term. Put the notice deadline in your calendar.",
                            ar.page_number, ar.locator, ar.excerpt))
    hits += long_notice(pages)
    hits += one_sided_termination(pages)
    hits += _first(pages,
                   r"unlimited\s+liabilit|liabilit\w*\s+(?:shall|will)\s+be\s+unlimited|without\s+(?:any\s+)?limit(?:ation)?\s+(?:of|as\s+to)\s+liabilit|"
                   r"no\s+limit(?:ation)?\s+(?:on|of)\s+(?:its\s+|their\s+)?liabilit",
                   "R-UNLIMITED-LIABILITY", "Unlimited liability", "high",
                   "Liability appears to be uncapped. An uncapped exposure can far exceed the value of the contract.")
    hits += _first(pages,
                   r"(?:vendor|supplier|provider|licensor|company|seller)\s+(?:may|reserves\s+the\s+right\s+to)\s+(?:increase|adjust|change|revise|modify)\s+"
                   r"(?:the\s+|its\s+|any\s+)?(?:fees?|prices?|pricing|rates?|charges?)",
                   "R-UNILATERAL-PRICE-CHANGE", "Price can be changed by one party", "medium",
                   "One party seems able to change fees on its own. Look for caps, notice requirements and a right to "
                   "terminate if prices rise.")
    hits += _first(pages, r"indemnif\w+[^.]{0,200}?(?:any\s+and\s+all|regardless\s+of\s+(?:fault|negligence)|own\s+negligence)",
                   "R-INDEMNITY-BROAD", "Broad indemnification", "high",
                   "The indemnity is worded very broadly (for example 'any and all' losses or regardless of fault). "
                   "Check what it covers and whether it is mutual.")
    if not any(h.rule_id == "R-INDEMNITY-BROAD" for h in hits):
        ind = [m for pg in pages for m in [re.search(r"indemnif\w+", pg.text, re.I)] if m]
        if ind and not any(_MUTUAL.search(sentence_with_context(pg.text, re.search(r"indemnif\w+", pg.text, re.I).start(), 1))
                           for pg in pages if re.search(r"indemnif\w+", pg.text, re.I)):
            pg = next(p for p in pages if re.search(r"indemnif\w+", p.text, re.I))
            m = re.search(r"indemnif\w+", pg.text, re.I)
            hits.append(_hit("R-INDEMNITY-ONE-WAY", "Indemnification may run one way", "low",
                             "Only one party appears to give an indemnity. Check whether that is intended.", pg, pg.text, m))

    vague = re.compile(r"reasonable\s+efforts|best\s+efforts|from\s+time\s+to\s+time|as\s+soon\s+as\s+(?:practicable|possible)|"
                       r"sole\s+discretion|at\s+its\s+discretion", re.I)
    seen = set()
    for pg in pages:
        for m in vague.finditer(pg.text):
            key = re.sub(r"\s+", " ", m.group(0).lower())
            if key in seen or len(seen) >= 3:
                continue
            seen.add(key)
            hits.append(_hit("R-AMBIGUOUS-LANGUAGE", f"Vague wording: '{key}'", "low",
                             "Phrases like this are open to interpretation. Consider asking for a measurable standard.", pg, pg.text, m))

    searched = f"Searched {len(pages)} page(s)/section(s) of extracted text. " if pages else ""
    caveat = ("It may also be missing from the extracted text (for example on scanned pages). ")

    def missing(rule_id, title, severity, what):
        hits.append(RiskHit(rule_id, title, severity, "missing",
                            f"No {what} was found. {searched}{caveat}Confirm in the source document.", None, None, None))

    if "payment_terms" not in found:
        missing("R-PAYMENT-UNCLEAR", "Payment terms not found", "medium", "payment due date or invoicing terms")
    if "liability_limitation" not in found:
        missing("R-NO-LIABILITY-CAP", "No limitation of liability found", "medium", "limitation-of-liability clause")
    if "termination_clauses" not in found:
        missing("R-NO-TERMINATION", "No termination clause found", "medium", "termination clause")
    if "governing_law" not in found:
        missing("R-NO-GOVERNING-LAW", "Governing law not found", "low", "governing-law clause")
    if "confidentiality" not in found:
        missing("R-NO-CONFIDENTIALITY", "No confidentiality clause found", "low", "confidentiality clause")
    if "expiry_date" not in found and not any(re.search(r"\bterm\b[^.]{0,60}\b(?:year|month)s?\b", p.text, re.I) for p in pages):
        missing("R-NO-TERM", "Contract term not found", "medium", "start/expiry date or term length")
    return hits
