"""Field catalogue and validation for structured contract extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

STATUS_EVIDENCE = "evidence_found"
STATUS_NO_EVIDENCE = "no_evidence"
STATUS_NOT_FOUND = "not_found"
STATUSES = (STATUS_EVIDENCE, STATUS_NO_EVIDENCE, STATUS_NOT_FOUND)

KIND_TEXT, KIND_DATE, KIND_MONEY, KIND_DAYS, KIND_BOOL, KIND_LIST = (
    "text", "date", "money", "days", "bool", "list",
)  # fmt: skip


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    kind: str
    repeated: bool = False  # may produce several rows (e.g. obligations)


FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec("contract_title", "Contract title", KIND_TEXT),
    FieldSpec("contract_type", "Contract type", KIND_TEXT),
    FieldSpec("parties", "Parties", KIND_LIST),
    FieldSpec("vendor", "Vendor", KIND_TEXT),
    FieldSpec("effective_date", "Effective date", KIND_DATE),
    FieldSpec("expiry_date", "Expiry date", KIND_DATE),
    FieldSpec("auto_renewal", "Automatic renewal", KIND_BOOL),
    FieldSpec("renewal_terms", "Renewal terms", KIND_TEXT),
    FieldSpec("contract_value", "Contract value", KIND_MONEY),
    FieldSpec("payment_terms", "Payment terms", KIND_TEXT),
    FieldSpec("termination_clauses", "Termination clause", KIND_TEXT),
    FieldSpec("notice_period_days", "Termination notice period (days)", KIND_DAYS),
    FieldSpec("liability_limitation", "Limitation of liability", KIND_TEXT),
    FieldSpec("indemnification", "Indemnification", KIND_TEXT),
    FieldSpec("confidentiality", "Confidentiality", KIND_TEXT),
    FieldSpec("governing_law", "Governing law", KIND_TEXT),
    FieldSpec("jurisdiction", "Jurisdiction / venue", KIND_TEXT),
    FieldSpec("obligations", "Key obligations", KIND_TEXT, repeated=True),
)
SPEC_BY_KEY = {s.key: s for s in FIELD_SPECS}
FIELD_KEYS = tuple(SPEC_BY_KEY)

_CURRENCY = re.compile(r"^[A-Z]{3}$")


def validate_value(kind: str, value: Any) -> Any:
    """Return the canonical JSON-able form of ``value`` or raise ValueError.

    This is the gate every extracted value passes through, whether it came from a rule or a
    language model: wrong types, impossible dates and absurd numbers are rejected here.
    """
    if kind == KIND_TEXT:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("text value must be a non-empty string")
        return value.strip()[:2000]
    if kind == KIND_DATE:
        if isinstance(value, date):
            return value.isoformat()
        try:
            return date.fromisoformat(str(value).strip()).isoformat()
        except ValueError:
            raise ValueError("date must be an ISO date (YYYY-MM-DD)")
    if kind == KIND_DAYS:
        if isinstance(value, bool):
            raise ValueError("days must be a number")
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError("days must be a whole number")
        if not 0 <= n <= 3650:
            raise ValueError("days out of range")
        return n
    if kind == KIND_BOOL:
        if not isinstance(value, bool):
            raise ValueError("flag must be true or false")
        return value
    if kind == KIND_MONEY:
        if not isinstance(value, dict):
            raise ValueError("money must be {amount, currency}")
        cur = str(value.get("currency", "")).upper()
        if not _CURRENCY.match(cur):
            raise ValueError("currency must be a 3-letter code")
        try:
            amt = Decimal(str(value.get("amount")).replace(",", ""))
        except InvalidOperation:
            raise ValueError("amount must be a number")
        if not amt.is_finite() or amt < 0 or amt >= Decimal(10) ** 15:
            raise ValueError("amount out of range")
        return {"amount": format(amt.quantize(Decimal("0.01")), "f"), "currency": cur}
    if kind == KIND_LIST:
        if not isinstance(value, list) or not value:
            raise ValueError("list must be non-empty")
        items = [str(v).strip() for v in value if str(v).strip()]
        if not items:
            raise ValueError("list must contain text")
        return [i[:300] for i in items[:20]]
    raise ValueError(f"unknown field kind {kind!r}")


def display(kind: str, value: Any) -> str:
    """Human-readable form of a canonical value."""
    if value is None:
        return ""
    if kind == KIND_MONEY:
        return f"{value['currency']} {Decimal(value['amount']):,.2f}"
    if kind == KIND_LIST:
        return "; ".join(value)
    if kind == KIND_BOOL:
        return "Yes" if value else "No"
    if kind == KIND_DAYS:
        return f"{value} days"
    return str(value)


# ---------------------------------------------------------------- parsing helpers ------------
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], 1)}  # fmt: skip
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MONTHS["sept"] = 9

_DATE_PATTERNS = (
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b"),
    re.compile(r"\b(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})\b"),
    re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:day\s+of\s+)?(?P<mon>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})\b"),
)  # fmt: skip


def find_dates(text: str) -> list[tuple[date, int, int]]:
    """Unambiguous dates in ``text`` as (date, start, end). Purely numeric day/month dates such as
    03/04/2024 are deliberately NOT parsed: they are ambiguous and DealWise never guesses."""
    out = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            gd = m.groupdict()
            try:
                month = int(gd["m"]) if "m" in gd and gd.get("m") else _MONTHS[gd["mon"].lower()]
                out.append((date(int(gd["y"]), month, int(gd["d"])), m.start(), m.end()))
            except (KeyError, ValueError):
                continue
    return sorted(out, key=lambda t: t[1])


_NUMBER_WORDS = {w: i for i, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
     "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])}  # fmt: skip
_NUMBER_WORDS.update({"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
                      "seventy": 70, "eighty": 80, "ninety": 90})  # fmt: skip


def parse_count(token: str) -> int | None:
    """'30', 'thirty', 'thirty (30)', 'sixty-five' -> int; otherwise None."""
    t = token.strip().lower().replace("-", " ")
    m = re.search(r"\((\d+)\)", t) or re.match(r"^(\d+)$", t)
    if m:
        return int(m.group(1))
    words = t.split()
    if not words:
        return None
    if words[0] == "one" and len(words) > 1 and words[1] == "hundred":
        return 100 + (_NUMBER_WORDS.get(words[2], 0) if len(words) > 2 else 0)
    total = 0
    for w in words:
        if w in _NUMBER_WORDS:
            total += _NUMBER_WORDS[w]
        else:
            return None
    return total or None
