"""Recorded outcomes and the vendor performance derived from them [Phase 4].

The rules this module exists to enforce, all covered by tests:

* **Outcomes are user-entered facts, never inferred.** Nothing here reads contract text,
  extracted fields or AI output. If nobody recorded an outcome, there is no performance
  information, and the answer says so rather than guessing from the contract.
* **[R4] Historical only.** An outcome may only describe a signed agreement. Attaching one to
  a proposal is refused in the service and again by a database CHECK constraint.
* **Vendor performance is derived, never stored.** There is no vendor score column. Every
  figure is computed on demand by joining outcomes through ``vendor_id``, and only over
  contracts the caller may see.
* **Small samples are reported as such.** Below ``MIN_OUTCOME_SAMPLE`` recorded outcomes a
  statistic is returned as "insufficient data" instead of a number, and every figure carries
  the sample size it came from.
* **Currencies are never summed across.** Actual spend is grouped by currency, like everywhere
  else in DealWise.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from dealwise.constants import (
    ISSUE_CATEGORIES, ISSUE_SEVERITIES, MIN_OUTCOME_SAMPLE, OUTCOME_STATUSES, ROLE_HISTORICAL,
)  # fmt: skip
from dealwise.db.models import Contract, Outcome, OutcomeIssue, Vendor, utcnow
from dealwise.security.context import UserContext
from dealwise.services.access import audit, can_edit, visible_clause
from dealwise.services.errors import Forbidden, NotFound, ValidationError
from sqlmodel import Session, select

INSUFFICIENT = "insufficient data"


@dataclass
class IssueView:
    id: str
    category: str
    severity: str
    description: str
    occurred_on: Optional[date]


@dataclass
class OutcomeView:
    id: str
    contract_id: str
    contract_title: str
    vendor_id: Optional[str]
    vendor_name: Optional[str]
    status: str
    delivered_on_time: Optional[bool]
    delivered_in_budget: Optional[bool]
    quality_rating: Optional[int]
    would_use_again: Optional[bool]
    actual_spend: Optional[Decimal]
    currency: Optional[str]
    ended_on: Optional[date]
    notes: Optional[str]
    recorded_by: Optional[str]
    recorded_at: object
    issues: list[IssueView] = field(default_factory=list)


@dataclass
class Rate:
    """A proportion plus the sample it came from, so a figure is never shown bare."""

    yes: int
    n: int

    @property
    def known(self) -> bool:
        return self.n >= MIN_OUTCOME_SAMPLE

    @property
    def pct(self) -> Optional[float]:
        return round(100.0 * self.yes / self.n, 1) if (self.n and self.known) else None

    def describe(self, label: str) -> str:
        if not self.n:
            return f"{label}: not recorded."
        if not self.known:
            return (f"{label}: {INSUFFICIENT} ({self.n} outcome(s) recorded; "
                    f"at least {MIN_OUTCOME_SAMPLE} are needed).")
        return f"{label}: {self.pct:.0f}% of {self.n} recorded outcome(s)."


@dataclass
class VendorPerformance:
    """Derived on demand. Never stored, never a single score."""

    vendor_id: str
    vendor_name: str
    contracts_visible: int           # agreements the caller can see for this vendor
    outcomes_recorded: int           # of those, how many have a recorded outcome
    on_time: Rate
    in_budget: Rate
    would_use_again: Rate
    quality_ratings: list[int] = field(default_factory=list)
    spend_by_currency: dict[str, Decimal] = field(default_factory=dict)
    issues_by_category: dict[str, int] = field(default_factory=dict)
    issues_by_severity: dict[str, int] = field(default_factory=dict)
    terminated_early: int = 0

    @property
    def has_enough_data(self) -> bool:
        return self.outcomes_recorded >= MIN_OUTCOME_SAMPLE

    @property
    def average_quality(self) -> Optional[float]:
        if len(self.quality_ratings) < MIN_OUTCOME_SAMPLE:
            return None
        return round(sum(self.quality_ratings) / len(self.quality_ratings), 1)

    @property
    def coverage_note(self) -> str:
        """What the numbers are based on, and what they are not."""
        if self.outcomes_recorded == 0:
            return ("No outcomes have been recorded for this vendor, so DealWise has nothing to "
                    "report on their performance. Performance is only ever derived from outcomes "
                    "somebody recorded; it is never inferred from contract text.")
        base = (f"Based on {self.outcomes_recorded} recorded outcome(s) out of "
                f"{self.contracts_visible} agreement(s) you can see.")
        if not self.has_enough_data:
            return (base + f" That is below the minimum sample of {MIN_OUTCOME_SAMPLE}, so rates "
                    "are reported as insufficient data rather than as percentages.")
        return base + " Figures cover recorded outcomes only, not agreements without one."


class OutcomeService:
    def __init__(self, engine, user: UserContext):
        self.engine = engine
        self.user = user

    def _session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    # ------------------------------------------------------------ helpers --------------------
    def _contract(self, session, contract_id: str, *, edit: bool = False) -> Contract:
        c = session.exec(
            select(Contract).where(Contract.id == contract_id, visible_clause(self.user))
        ).first()
        if c is None:
            raise NotFound("Contract not found.")
        if edit and not can_edit(self.user, c):
            raise Forbidden("Only the owner of a contract (or an administrator) can record its outcome.")
        return c

    @staticmethod
    def _validate(status, quality, spend, currency, issues):
        if status not in OUTCOME_STATUSES:
            raise ValidationError(f"Status must be one of: {', '.join(OUTCOME_STATUSES)}.")
        if quality is not None and not (1 <= int(quality) <= 5):
            raise ValidationError("Quality rating must be between 1 and 5.")
        if spend is not None and not currency:
            raise ValidationError("A 3-letter currency code is required with actual spend.")
        if spend is not None and Decimal(str(spend)) < 0:
            raise ValidationError("Actual spend cannot be negative.")
        for it in issues or []:
            if it.get("category") not in ISSUE_CATEGORIES:
                raise ValidationError(f"Issue category must be one of: {', '.join(ISSUE_CATEGORIES)}.")
            if it.get("severity", "medium") not in ISSUE_SEVERITIES:
                raise ValidationError(f"Issue severity must be one of: {', '.join(ISSUE_SEVERITIES)}.")
            if not str(it.get("description", "")).strip():
                raise ValidationError("Each issue needs a description.")

    # ------------------------------------------------------------ write ----------------------
    def record(self, contract_id: str, *, status: str = "completed", delivered_on_time=None,
               delivered_in_budget=None, quality_rating=None, would_use_again=None,
               actual_spend=None, currency=None, ended_on=None, notes=None,
               issues: list[dict] | None = None) -> OutcomeView:
        """Create or replace the outcome for one contract the caller may edit."""
        self._validate(status, quality_rating, actual_spend, currency, issues)
        with self._session() as session:
            c = self._contract(session, contract_id, edit=True)
            if c.role != ROLE_HISTORICAL:
                raise ValidationError(
                    "Outcomes can only be recorded against signed, historical agreements. "
                    "This document is a proposal."
                )
            row = session.exec(select(Outcome).where(Outcome.contract_id == contract_id)).first()
            if row is None:
                row = Outcome(org_id=c.org_id, contract_id=contract_id,
                              recorded_by=self.user.user_id)
            row.contract_role = c.role  # re-read every time: it can never drift to 'proposal'
            row.status = status
            row.delivered_on_time = delivered_on_time
            row.delivered_in_budget = delivered_in_budget
            row.quality_rating = int(quality_rating) if quality_rating is not None else None
            row.would_use_again = would_use_again
            row.actual_spend = Decimal(str(actual_spend)) if actual_spend is not None else None
            row.currency = (currency or "").strip().upper() or None
            row.ended_on = ended_on
            row.notes = (notes or "").strip() or None
            row.updated_at = utcnow()
            session.add(row)
            session.flush()

            for old in session.exec(
                select(OutcomeIssue).where(OutcomeIssue.outcome_id == row.id)
            ).all():
                session.delete(old)
            session.flush()
            for it in issues or []:
                session.add(OutcomeIssue(
                    org_id=c.org_id, outcome_id=row.id, contract_id=contract_id,
                    category=it["category"], severity=it.get("severity", "medium"),
                    description=str(it["description"]).strip()[:2000],
                    occurred_on=it.get("occurred_on")))
            audit(session, self.user, "outcome.record", "contract", contract_id,
                  {"status": status, "issues": len(issues or [])})
            session.commit()
        return self.get(contract_id)

    def delete(self, contract_id: str) -> None:
        with self._session() as session:
            self._contract(session, contract_id, edit=True)
            row = session.exec(select(Outcome).where(Outcome.contract_id == contract_id)).first()
            if row is None:
                raise NotFound("No outcome has been recorded for this contract.")
            for it in session.exec(
                select(OutcomeIssue).where(OutcomeIssue.outcome_id == row.id)
            ).all():
                session.delete(it)
            session.delete(row)
            audit(session, self.user, "outcome.delete", "contract", contract_id)
            session.commit()

    # ------------------------------------------------------------ read -----------------------
    def _view(self, session, row: Outcome, c: Contract, vendors: dict) -> OutcomeView:
        issues = [IssueView(i.id, i.category, i.severity, i.description, i.occurred_on)
                  for i in session.exec(
                      select(OutcomeIssue).where(OutcomeIssue.outcome_id == row.id)).all()]
        issues.sort(key=lambda i: ({"high": 0, "medium": 1, "low": 2}[i.severity], i.category))
        return OutcomeView(row.id, c.id, c.title, c.vendor_id, vendors.get(c.vendor_id),
                           row.status, row.delivered_on_time, row.delivered_in_budget,
                           row.quality_rating, row.would_use_again, row.actual_spend,
                           row.currency, row.ended_on, row.notes, row.recorded_by,
                           row.recorded_at, issues)

    def get(self, contract_id: str) -> Optional[OutcomeView]:
        with self._session() as session:
            c = self._contract(session, contract_id)
            row = session.exec(select(Outcome).where(Outcome.contract_id == contract_id)).first()
            if row is None:
                return None
            return self._view(session, row, c, self._vendors(session))

    def _vendors(self, session) -> dict:
        return {v.id: v.name for v in
                session.exec(select(Vendor).where(Vendor.org_id == self.user.org_id)).all()}

    def list(self, *, vendor_id: str | None = None) -> list[OutcomeView]:
        """Every recorded outcome on a contract the caller may see, newest first."""
        with self._session() as session:
            contracts = {
                c.id: c for c in session.exec(
                    select(Contract).where(visible_clause(self.user),
                                           Contract.role == ROLE_HISTORICAL)).all()
                if vendor_id is None or c.vendor_id == vendor_id
            }
            if not contracts:
                return []
            vendors = self._vendors(session)
            rows = [r for r in session.exec(select(Outcome)).all() if r.contract_id in contracts]
            out = [self._view(session, r, contracts[r.contract_id], vendors) for r in rows]
            return sorted(out, key=lambda o: o.recorded_at, reverse=True)

    def contracts_awaiting_outcome(self) -> list[Contract]:
        """Historical agreements the caller may edit that have no outcome recorded yet."""
        with self._session() as session:
            rows = session.exec(
                select(Contract).where(visible_clause(self.user),
                                       Contract.role == ROLE_HISTORICAL)).all()
            have = {r.contract_id for r in session.exec(select(Outcome)).all()}
            return sorted([c for c in rows if c.id not in have and can_edit(self.user, c)],
                          key=lambda c: c.title.lower())

    # ------------------------------------------------------------ performance ----------------
    def vendor_performance(self, vendor_id: str) -> VendorPerformance:
        """Derived from recorded outcomes only, over contracts the caller may see.

        Nothing is inferred from contract text. With no outcomes the result is an empty
        report whose ``coverage_note`` says so.
        """
        with self._session() as session:
            vendors = self._vendors(session)
            if vendor_id not in vendors:
                raise NotFound("Vendor not found.")
            contracts = {
                c.id: c for c in session.exec(
                    select(Contract).where(visible_clause(self.user),
                                           Contract.role == ROLE_HISTORICAL,
                                           Contract.vendor_id == vendor_id)).all()
            }
            rows = [r for r in session.exec(select(Outcome)).all() if r.contract_id in contracts]
            issues = [i for i in session.exec(select(OutcomeIssue)).all()
                      if i.contract_id in contracts]

        def rate(attr) -> Rate:
            vals = [getattr(r, attr) for r in rows if getattr(r, attr) is not None]
            return Rate(sum(1 for v in vals if v), len(vals))

        spend: dict[str, Decimal] = {}
        for r in rows:
            if r.actual_spend is not None and r.currency:
                spend[r.currency] = spend.get(r.currency, Decimal(0)) + Decimal(r.actual_spend)

        return VendorPerformance(
            vendor_id=vendor_id,
            vendor_name=vendors[vendor_id],
            contracts_visible=len(contracts),
            outcomes_recorded=len(rows),
            on_time=rate("delivered_on_time"),
            in_budget=rate("delivered_in_budget"),
            would_use_again=rate("would_use_again"),
            quality_ratings=[r.quality_rating for r in rows if r.quality_rating is not None],
            spend_by_currency=spend,
            issues_by_category=dict(Counter(i.category for i in issues)),
            issues_by_severity=dict(Counter(i.severity for i in issues)),
            terminated_early=sum(1 for r in rows if r.status == "terminated_early"),
        )

    def all_vendor_performance(self) -> list[VendorPerformance]:
        """Performance for every vendor the caller can see an agreement for."""
        with self._session() as session:
            vendor_ids = {
                c.vendor_id for c in session.exec(
                    select(Contract).where(visible_clause(self.user),
                                           Contract.role == ROLE_HISTORICAL)).all()
                if c.vendor_id
            }
        out = [self.vendor_performance(v) for v in vendor_ids]
        return sorted(out, key=lambda p: (-p.outcomes_recorded, p.vendor_name.lower()))
