"""Deal evaluation [Phase 3]: find comparable historical contracts for a proposal and
build an evidence-referenced, per-category comparison.

Two hard rules, both covered by tests:

* **Visibility.** Candidates come only from the contracts the caller may see. A proposal is
  never compared against a contract hidden from the caller, and a hidden contract never
  appears in a reference list or a verdict.
* **[R4] Historical only.** Candidate retrieval filters ``role == 'historical'`` in the query
  itself. A proposal is never used as a reference for another proposal.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from dealwise.constants import ROLE_HISTORICAL, ROLE_PROPOSAL
from dealwise.db.models import Contract, Vendor
from dealwise.intelligence.comparison import ComparisonReport, ReferenceContract, build_report
from dealwise.intelligence.extraction import ExtractionService
from dealwise.security.context import UserContext
from dealwise.services.access import audit, visible_clause
from dealwise.services.errors import ValidationError
from dealwise.services.lifecycle import is_base
from dealwise.intelligence.base import IntelligenceBase
from sqlmodel import select

MAX_REFERENCES = 5

# Ranking weights. Deliberately simple and explainable: every point a candidate scores
# produces a sentence in ``reasons`` so the user can see why it was chosen.
W_SAME_VENDOR = 100.0
W_SAME_CATEGORY = 40.0
W_SAME_CURRENCY = 10.0
W_VALUE_CLOSE = 25.0
W_RECENT = 15.0


@dataclass
class Candidate:
    contract: Contract
    vendor_name: str | None
    score: float
    reasons: list[str]


class EvaluationService(IntelligenceBase):
    """Retrieval + comparison for one proposal."""

    # ------------------------------------------------------------ retrieval ------------------
    def find_references(self, proposal_id: str, limit: int = MAX_REFERENCES) -> list[Candidate]:
        """Historical contracts worth comparing against, best first.

        The caller's visibility and ``role='historical'`` are both applied in the SQL query,
        so a hidden or proposal document can never reach the ranking step.
        """
        with self._session() as session:
            proposal = self._contract(session, proposal_id)
            vendors = {
                v.id: v.name
                for v in session.exec(select(Vendor).where(Vendor.org_id == self.user.org_id)).all()
            }
            rows = session.exec(
                select(Contract).where(
                    visible_clause(self.user),              # only what the caller may see
                    Contract.role == ROLE_HISTORICAL,       # [R4] never a proposal
                    Contract.id != proposal_id,
                )
            ).all()

        today = date.today()
        out: list[Candidate] = []
        for c in rows:
            if not is_base(c):
                continue  # amendments are not separate agreements; compare against the base
            score, reasons = 0.0, []
            if proposal.vendor_id and c.vendor_id == proposal.vendor_id:
                score += W_SAME_VENDOR
                reasons.append(f"same vendor ({vendors.get(c.vendor_id, 'unknown')})")
            if proposal.category and c.category and c.category == proposal.category:
                score += W_SAME_CATEGORY
                reasons.append(f"same category ({c.category})")
            if proposal.currency and c.currency == proposal.currency:
                score += W_SAME_CURRENCY
                reasons.append(f"same currency ({c.currency})")
                if proposal.contract_value and c.contract_value:
                    pv, cv = Decimal(proposal.contract_value), Decimal(c.contract_value)
                    if cv > 0:
                        ratio = abs(pv - cv) / cv
                        if ratio <= Decimal("0.5"):
                            score += W_VALUE_CLOSE * float(1 - ratio)
                            reasons.append(f"similar value ({c.currency} {cv:,.0f})")
            anchor = c.end_date or c.start_date or c.signed_date
            if anchor:
                years = abs((today - anchor).days) / 365.0
                if years <= 5:
                    score += W_RECENT * (1 - years / 5)
                    reasons.append(f"recent ({anchor.isoformat()})")
            if score > 0:
                out.append(Candidate(c, vendors.get(c.vendor_id), score, reasons))
        out.sort(key=lambda x: (-x.score, x.contract.title.lower()))
        return out[: max(0, limit)]

    # ------------------------------------------------------------ comparison -----------------
    def evaluate(self, proposal_id: str, *, limit: int = MAX_REFERENCES) -> ComparisonReport:
        """Build the per-category comparison report for a proposal.

        Raises ValidationError when the document is not a proposal, or when it has not been
        analysed yet (there is nothing to compare without extracted, evidence-backed fields).
        """
        with self._session() as session:
            proposal = self._contract(session, proposal_id)
            if proposal.role != ROLE_PROPOSAL:
                raise ValidationError(
                    "Only a document marked as a proposal can be evaluated. Change its role to "
                    "'proposal' first, or upload it as one."
                )
            title = proposal.title

        ext = ExtractionService(self.engine, self.user, self.root)
        p_fields = {f.key: f for f in ext.list_fields(proposal_id) if f.item_index == 0}
        notes: list[str] = []
        if not p_fields:
            raise ValidationError(
                "Analyse the proposal first (Contract Intelligence > Analyse) so there are "
                "evidence-backed terms to compare."
            )

        candidates = self.find_references(proposal_id, limit=limit)
        references = [
            ReferenceContract(c.contract.id, c.contract.title, c.vendor_name, c.reasons, c.score)
            for c in candidates
        ]
        ref_fields: dict[str, dict] = {}
        for ref in references:
            ref_fields[ref.contract_id] = {
                f.key: f for f in ext.list_fields(ref.contract_id) if f.item_index == 0
            }
        if not references:
            notes.append(
                "No comparable historical contract was found that you can access. Add historical "
                "contracts for this vendor or category, then evaluate again."
            )
        else:
            missing = [r.title for r in references if not ref_fields.get(r.contract_id)]
            if missing:
                notes.append(
                    "These reference contracts have not been analysed, so their terms could not be "
                    "compared: " + ", ".join(missing) + "."
                )

        with self._session() as session:
            self._contract(session, proposal_id)
            audit(session, self.user, "contract.evaluate", "contract", proposal_id,
                  {"references": len(references)})
            session.commit()

        return build_report(proposal_id, title, p_fields, references, ref_fields, notes)
