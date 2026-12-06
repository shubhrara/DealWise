"""Per-category comparison of a proposal against historical contracts [R3].

Design rules, enforced by tests:

* Terms are compared **per category** and never collapsed into a single score.
* Every compared term is classified as
  ``direct``   - same unit and type, values can be placed side by side;
  ``caveat``   - comparable but with a stated reservation (different currency, free text);
  ``none``     - structurally different or missing on one side: both texts shown, no verdict.
* A verdict (``favourable`` / ``unfavourable``) is only produced where there is a defensible
  direction, and it always carries a reason **and** the evidence it is based on.
* Nothing is invented: a value that was never extracted with evidence is reported as missing,
  never guessed, and currencies are never converted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from dealwise.intelligence.schema import (
    KIND_BOOL, KIND_DATE, KIND_DAYS, KIND_MONEY, SPEC_BY_KEY, display,
)  # fmt: skip

# ---------------------------------------------------------------- categories ------------------
# (key, label, field keys in display order). Categories are fixed so a comparison is always
# reported the same way, and an empty category is still shown (as "nothing to compare").
CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("financial", "Financial", ("contract_value",)),
    ("payment", "Payment", ("payment_terms",)),
    ("term", "Term and renewal", ("effective_date", "expiry_date", "auto_renewal", "renewal_terms")),
    ("termination", "Termination", ("termination_clauses", "notice_period_days")),
    ("liability", "Liability and indemnity", ("liability_limitation", "indemnification")),
    ("legal", "Legal and governance", ("governing_law", "jurisdiction", "confidentiality")),
    ("obligations", "Obligations and service levels", ("obligations",)),
)
CATEGORY_LABEL = {k: label for k, label, _ in CATEGORIES}

COMPARABILITY = ("direct", "caveat", "none")
VERDICTS = ("favourable", "unfavourable", "neutral", None)

# How much two money amounts must differ before the difference is called material.
MATERIAL_MONEY_RATIO = Decimal("0.05")  # 5%
# How many days two notice periods must differ by before the difference is called material.
MATERIAL_DAYS = 5


@dataclass(frozen=True)
class Side:
    """One side of a comparison: the value and the evidence it came from."""

    contract_id: str
    title: str
    value: object
    display: str
    locator: Optional[str]
    excerpt: Optional[str]
    present: bool  # False => the field was never extracted with evidence on this side
    term_days: Optional[int] = None   # length of the agreement, for annualising money
    clause_text: Optional[str] = None  # related clause text, e.g. the termination clause


@dataclass
class TermComparison:
    """One field compared between the proposal and one historical contract."""

    field_key: str
    label: str
    category: str
    comparability: str  # direct | caveat | none
    proposal: Side
    reference: Side
    verdict: Optional[str] = None  # favourable | unfavourable | neutral | None
    reason: str = ""
    caveat: str = ""

    @property
    def has_verdict(self) -> bool:
        return self.verdict in ("favourable", "unfavourable", "neutral")


@dataclass
class CategoryComparison:
    key: str
    label: str
    terms: list[TermComparison] = field(default_factory=list)

    @property
    def compared(self) -> int:
        return sum(1 for t in self.terms if t.comparability != "none")


@dataclass
class ReferenceContract:
    """A historical contract used as a reference, with why it was chosen."""

    contract_id: str
    title: str
    vendor_name: Optional[str]
    reasons: list[str] = field(default_factory=list)
    score: float = 0.0


@dataclass
class ComparisonReport:
    proposal_id: str
    proposal_title: str
    references: list[ReferenceContract] = field(default_factory=list)
    categories: list[CategoryComparison] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def terms_compared(self) -> int:
        return sum(c.compared for c in self.categories)

    @property
    def verdict_counts(self) -> dict[str, int]:
        """Counts per verdict. Deliberately NOT reduced to one score (see [R3])."""
        out: dict[str, int] = {}
        for cat in self.categories:
            for t in cat.terms:
                if t.has_verdict:
                    out[t.verdict] = out.get(t.verdict, 0) + 1
        return out


# ---------------------------------------------------------------- helpers --------------------
def _term_days(fields: dict) -> Optional[int]:
    """Length of the agreement in days, from the extracted start and end dates."""
    try:
        start = fields["effective_date"]
        end = fields["expiry_date"]
        if not (start.is_fact and end.is_fact):
            return None
        a = date.fromisoformat(str(start.value))
        b = date.fromisoformat(str(end.value))
        days = (b - a).days
        return days if days > 0 else None
    except (KeyError, AttributeError, ValueError, TypeError):
        return None


def _clause_text(fields: dict) -> Optional[str]:
    """The termination clause as extracted, used to tell a mutual right from a one-sided one."""
    fv = fields.get("termination_clauses")
    if fv is None or not getattr(fv, "is_fact", False):
        return None
    return str(fv.value or fv.excerpt or "")


def _side(contract_id: str, title: str, fv, *, term_days=None, clause_text=None) -> Side:
    """Build a Side from a FieldView (or None when the field is absent)."""
    if fv is None or not fv.is_fact:
        return Side(contract_id, title, None, "", None, None, False, term_days, clause_text)
    value = fv.corrected_value if fv.review_status == "corrected" else fv.value
    return Side(contract_id, title, value, fv.display_value or "", fv.locator, fv.excerpt, True,
                term_days, clause_text)


def _money(value) -> tuple[Optional[Decimal], Optional[str]]:
    if not isinstance(value, dict):
        return None, None
    try:
        return Decimal(str(value.get("amount"))), str(value.get("currency") or "").upper()
    except (InvalidOperation, TypeError):
        return None, None


def _evidence_note(a: Side, b: Side) -> str:
    """Where the compared values came from, so a verdict can be traced."""
    bits = []
    if a.present and a.locator:
        bits.append(f"proposal {a.locator}")
    if b.present and b.locator:
        bits.append(f"reference {b.locator}")
    return "; ".join(bits)


# ---------------------------------------------------------------- per-field rules ------------
def _compare_money(t: TermComparison) -> None:
    pa, pc = _money(t.proposal.value)
    ra, rc = _money(t.reference.value)
    if pa is None or ra is None:
        t.comparability = "none"
        t.caveat = "One side has no machine-readable amount."
        return
    if pc != rc:
        # Currencies are NEVER converted (audit section 7). Side by side only.
        t.comparability = "caveat"
        t.caveat = (f"Different currencies ({pc} vs {rc}); DealWise does not convert currencies, "
                    "so the amounts are shown side by side without a verdict.")
        return
    if ra == 0:
        t.comparability = "caveat"
        t.reason = "The reference amount is zero, so no percentage difference can be stated."
        return

    # Contracts routinely run for different lengths, so the headline totals are not
    # comparable on their own: a three-year 624,000 deal is cheaper per year than a
    # one-year 400,000 one. Where both sides state a term, compare the yearly cost and
    # say so; otherwise fall back to the totals and keep the caveat prominent.
    basis = "total contract value"
    pv, rv = pa, ra
    if t.proposal.term_days and t.reference.term_days:
        py = Decimal(t.proposal.term_days) / Decimal(365)
        ry = Decimal(t.reference.term_days) / Decimal(365)
        if py > 0 and ry > 0 and abs(py - ry) > Decimal("0.1"):
            pv, rv = pa / py, ra / ry
            basis = "annualised cost"
            t.comparability = "direct"
            t.caveat = (f"Compared per year because the terms differ "
                        f"({t.proposal.term_days} vs {t.reference.term_days} days): "
                        f"{pc} {pv:,.0f}/yr against {rc} {rv:,.0f}/yr. "
                        "Assumes a comparable scope of work, which DealWise does not verify.")
    if basis == "total contract value":
        t.comparability = "caveat"
        t.caveat = ("Assumes the two agreements cover a comparable scope of work and a "
                    "comparable term; DealWise does not verify either.")

    diff = (pv - rv) / rv
    pct = abs(diff) * 100
    where = _evidence_note(t.proposal, t.reference)
    if abs(diff) < MATERIAL_MONEY_RATIO:
        t.verdict = "neutral"
        t.reason = (f"On {basis}, {t.proposal.display} is within "
                    f"{MATERIAL_MONEY_RATIO * 100:.0f}% of {t.reference.display} "
                    f"({pct:.1f}% difference). Evidence: {where}.")
    elif diff < 0:
        t.verdict = "favourable"
        t.reason = (f"On {basis}, {t.proposal.display} is {pct:.1f}% lower than "
                    f"{t.reference.display}. Evidence: {where}.")
    else:
        t.verdict = "unfavourable"
        t.reason = (f"On {basis}, {t.proposal.display} is {pct:.1f}% higher than "
                    f"{t.reference.display}. Evidence: {where}.")


# "Either party may terminate" is a mutual right; "Supplier may terminate" is not. Whether the
# right is mutual decides what a longer notice period MEANS, so it is read from the clause
# rather than assumed.
_MUTUAL = re.compile(r"either\s+party|both\s+parties|each\s+party", re.I)
_ONE_SIDED = re.compile(r"\b(?:the\s+)?(?:supplier|vendor|provider|licensor|lessor|contractor|"
                        r"company|customer|client|subscriber|licensee|lessee)\s+may\s+terminate", re.I)


def _mutuality(side: Side) -> bool | None:
    """True if the termination right is mutual, False if one-sided, None if unclear."""
    text = f"{side.excerpt or ''} {side.clause_text or ''}"
    if _MUTUAL.search(text):
        return True
    if _ONE_SIDED.search(text):
        return False
    return None


def _compare_days(t: TermComparison) -> None:
    try:
        p, r = int(t.proposal.value), int(t.reference.value)
    except (TypeError, ValueError):
        t.comparability = "none"
        t.caveat = "One side has no machine-readable number of days."
        return
    t.comparability = "direct"
    where = _evidence_note(t.proposal, t.reference)
    if abs(p - r) <= MATERIAL_DAYS:
        t.verdict = "neutral"
        t.reason = (f"Both require a similar notice period ({p} vs {r} days). Evidence: {where}.")
        return

    p_mutual, r_mutual = _mutuality(t.proposal), _mutuality(t.reference)
    easier = p < r
    direction = "easier" if easier else "harder"
    base = (f"The proposal needs {p} days' notice against {r} in the reference, so it is "
            f"{direction} to exit. Evidence: {where}.")
    if p_mutual is False or r_mutual is False:
        # A one-sided right to terminate does not mean what a mutual one means, so the
        # difference is reported without a verdict rather than scored the wrong way round.
        t.comparability = "caveat"
        t.reason = base
        t.caveat = ("At least one termination clause gives the right to one party only, so a "
                    "longer or shorter notice period does not straightforwardly favour either "
                    "side. Read both clauses.")
        return
    t.verdict = "favourable" if easier else "unfavourable"
    t.reason = base
    if p_mutual and r_mutual:
        t.caveat = "Both clauses give either party the right to terminate, so the comparison is like for like."
    else:
        t.caveat = ("Assumes the notice obligation is mutual; the clause text does not say so "
                    "explicitly, so check it.")


def _compare_bool(t: TermComparison) -> None:
    p, r = bool(t.proposal.value), bool(t.reference.value)
    t.comparability = "direct"
    where = _evidence_note(t.proposal, t.reference)
    if t.field_key != "auto_renewal":
        t.verdict = "neutral" if p == r else None
        t.reason = f"Proposal: {display(KIND_BOOL, p)}; reference: {display(KIND_BOOL, r)}."
        return
    if p == r:
        t.verdict = "neutral"
        t.reason = (f"Both {'renew automatically' if p else 'require an explicit renewal'}. "
                    f"Evidence: {where}.")
    elif p and not r:
        t.verdict = "unfavourable"
        t.reason = ("The proposal renews automatically while the reference does not, which creates "
                    f"lock-in unless notice is given in time. Evidence: {where}.")
    else:
        t.verdict = "favourable"
        t.reason = ("The proposal does not renew automatically while the reference does, so there is "
                    f"no automatic lock-in. Evidence: {where}.")


def _compare_text(t: TermComparison) -> None:
    """Free text is shown side by side. Identical wording is the only safe verdict."""
    p = (t.proposal.display or "").strip().lower()
    r = (t.reference.display or "").strip().lower()
    if p and p == r:
        t.comparability = "direct"
        t.verdict = "neutral"
        t.reason = f"Both state the same: {t.proposal.display}. Evidence: {_evidence_note(t.proposal, t.reference)}."
        return
    t.comparability = "caveat"
    t.caveat = ("Free-text clauses are not reduced to a verdict; read both excerpts and decide. "
                "DealWise does not interpret legal wording.")


def _compare_date(t: TermComparison) -> None:
    """Dates are directly comparable, but neither is inherently better.

    Calling a date 'free text' would be wrong, and calling a later expiry 'favourable' would
    be a judgement DealWise cannot support: a longer term is good value or unwanted lock-in
    depending on the deal. The difference is stated as a fact, with no verdict.
    """
    try:
        p = date.fromisoformat(str(t.proposal.value))
        r = date.fromisoformat(str(t.reference.value))
    except (TypeError, ValueError):
        t.comparability = "none"
        t.caveat = "One side has no machine-readable date."
        return
    t.comparability = "direct"
    days = (p - r).days
    if days == 0:
        t.reason = f"Both are {p.isoformat()}."
        return
    later = "later" if days > 0 else "earlier"
    span = abs(days)
    human = f"{span} day(s)" if span < 90 else f"about {span / 365:.1f} year(s)"
    t.reason = (f"The proposal's {t.label.lower()} is {human} {later} than the reference "
                f"({p.isoformat()} against {r.isoformat()}). Evidence: "
                f"{_evidence_note(t.proposal, t.reference)}.")
    t.caveat = ("Stated as a difference only: a later or earlier date is neither good nor bad "
                "on its own.")


_RULES = {KIND_MONEY: _compare_money, KIND_DAYS: _compare_days, KIND_BOOL: _compare_bool,
          KIND_DATE: _compare_date}


def compare_field(field_key: str, category: str, proposal: Side, reference: Side) -> TermComparison:
    """Compare one field. Missing on either side => not comparable, never guessed."""
    spec = SPEC_BY_KEY[field_key]
    t = TermComparison(field_key, spec.label, category, "none", proposal, reference)
    if not proposal.present and not reference.present:
        t.caveat = "Neither document states this term with evidence."
        return t
    if not proposal.present:
        t.caveat = "The proposal does not state this term (or it was not found with evidence)."
        return t
    if not reference.present:
        t.caveat = "The reference contract does not state this term (or it was not found with evidence)."
        return t
    _RULES.get(spec.kind, _compare_text)(t)
    return t


def build_report(proposal_id: str, proposal_title: str, proposal_fields: dict,
                 references: list[ReferenceContract], reference_fields: dict[str, dict],
                 notes: list[str] | None = None) -> ComparisonReport:
    """Assemble the per-category report.

    ``proposal_fields`` / ``reference_fields[contract_id]`` map field_key -> FieldView.
    Each field is compared against the FIRST reference that states it, so every verdict can
    name the exact contract and page it came from.
    """
    report = ComparisonReport(proposal_id, proposal_title, references, [], list(notes or []))
    # Context a single field cannot carry on its own: how long each agreement runs (so money
    # can be annualised) and the termination wording (so mutuality can be read, not assumed).
    p_term = _term_days(proposal_fields)
    p_clause = _clause_text(proposal_fields)
    for cat_key, cat_label, keys in CATEGORIES:
        cat = CategoryComparison(cat_key, cat_label)
        for key in keys:
            p_side = _side(proposal_id, proposal_title, proposal_fields.get(key),
                           term_days=p_term, clause_text=p_clause)
            chosen: Optional[TermComparison] = None
            for ref in references:
                r_fields = reference_fields.get(ref.contract_id, {})
                r_fv = r_fields.get(key)
                r_side = _side(ref.contract_id, ref.title, r_fv,
                               term_days=_term_days(r_fields), clause_text=_clause_text(r_fields))
                term = compare_field(key, cat_key, p_side, r_side)
                if term.comparability != "none":
                    chosen = term
                    break
                chosen = chosen or term
            if chosen is None:  # no references at all
                chosen = compare_field(key, cat_key, p_side,
                                       Side("", "", None, "", None, None, False))
            cat.terms.append(chosen)
        report.categories.append(cat)
    return report
