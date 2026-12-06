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

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Optional

from dealwise.intelligence.schema import (
    KIND_BOOL, KIND_DAYS, KIND_MONEY, SPEC_BY_KEY, display,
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
def _side(contract_id: str, title: str, fv) -> Side:
    """Build a Side from a FieldView (or None when the field is absent)."""
    if fv is None or not fv.is_fact:
        return Side(contract_id, title, None, "", None, None, False)
    value = fv.corrected_value if fv.review_status == "corrected" else fv.value
    return Side(contract_id, title, value, fv.display_value or "", fv.locator, fv.excerpt, True)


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
    t.comparability = "caveat"
    t.caveat = ("Assumes the two agreements cover a comparable scope of work; "
                "DealWise does not verify scope equivalence.")
    if ra == 0:
        t.reason = "The reference amount is zero, so no percentage difference can be stated."
        return
    diff = (pa - ra) / ra
    pct = abs(diff) * 100
    where = _evidence_note(t.proposal, t.reference)
    if abs(diff) < MATERIAL_MONEY_RATIO:
        t.verdict = "neutral"
        t.reason = (f"{t.proposal.display} is within {MATERIAL_MONEY_RATIO * 100:.0f}% of "
                    f"{t.reference.display} ({pct:.1f}% difference). Evidence: {where}.")
    elif diff < 0:
        t.verdict = "favourable"
        t.reason = (f"{t.proposal.display} is {pct:.1f}% lower than {t.reference.display}. "
                    f"Evidence: {where}.")
    else:
        t.verdict = "unfavourable"
        t.reason = (f"{t.proposal.display} is {pct:.1f}% higher than {t.reference.display}. "
                    f"Evidence: {where}.")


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
    elif p < r:
        t.verdict = "favourable"
        t.reason = (f"The proposal needs {p} days' notice against {r} in the reference, so it is "
                    f"easier to exit. Evidence: {where}.")
        t.caveat = "Assumes the notice obligation is mutual; a one-sided clause may read differently."
    else:
        t.verdict = "unfavourable"
        t.reason = (f"The proposal needs {p} days' notice against {r} in the reference, so it is "
                    f"harder to exit. Evidence: {where}.")
        t.caveat = "Assumes the notice obligation is mutual; a one-sided clause may read differently."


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


_RULES = {KIND_MONEY: _compare_money, KIND_DAYS: _compare_days, KIND_BOOL: _compare_bool}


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
    for cat_key, cat_label, keys in CATEGORIES:
        cat = CategoryComparison(cat_key, cat_label)
        for key in keys:
            p_side = _side(proposal_id, proposal_title, proposal_fields.get(key))
            chosen: Optional[TermComparison] = None
            for ref in references:
                r_fv = reference_fields.get(ref.contract_id, {}).get(key)
                r_side = _side(ref.contract_id, ref.title, r_fv)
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
