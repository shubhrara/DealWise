"""Pure lifecycle logic over lists of Contract rows (no database access).

Two concepts are kept strictly apart (DEALWISE_AUDIT.md section 4, [R1]):

1. A document's VALIDITY WINDOW: ``effective_from`` .. ``effective_to``. It says
   when the document's changes are in force.
     * base documents (original / renewal / revision): the window defaults to
       ``start_date`` .. ``end_date`` (their own term);
     * amendments: the window defaults to ``signed_date`` .. open-ended. An
       amendment's ``end_date`` is NEVER used as its validity end.

2. The REVISED AGREEMENT TERMS an amendment states: ``contract_value`` (the full
   revised value, not a delta) and ``end_date`` (the revised contract end). They
   apply to the base document only while the amendment is in force. When an
   amendment's window closes, terms fall back to the next applicable layer.

Layering: all amendments in force on date D are applied field by field, ordered
by (effective_from, version_number); the latest one that states a field wins.

Supersession is date-aware: a revision replaces its parent from the revision's
own effective date, and is "scheduled" (not counted) before that.

Amendments, revisions and renewals with no determinable effective date cannot be
placed in time. They are never guessed: amendments are not applied, revisions do
not supersede, and both are reported to the caller.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from dealwise.constants import (
    BASE_RELATIONS,
    REL_AMENDMENT,
    REL_ORIGINAL,
    REL_REVISION,
    STATUS_SCHEDULED,
    STATUS_SUPERSEDED,
)


def is_base(c) -> bool:
    return c.relation_type in BASE_RELATIONS


def eff_from(c) -> Optional[date]:
    """First day the document is in force (None = cannot be placed in time)."""
    if is_base(c):
        return c.effective_from or c.start_date
    return c.effective_from or c.signed_date


def eff_to(c) -> Optional[date]:
    """Last day the document is in force (None = open-ended).

    For amendments this is ONLY ``effective_to``; ``end_date`` is the revised
    contract end date, a different concept.
    """
    if is_base(c):
        return c.effective_to or c.end_date
    return c.effective_to


def in_force(c, on: date) -> bool:
    start, end = eff_from(c), eff_to(c)
    return start is not None and start <= on and (end is None or on <= end)


def is_pending(c, as_of: date) -> bool:
    """Non-original document that only takes effect after ``as_of``."""
    start = eff_from(c)
    return c.relation_type != REL_ORIGINAL and start is not None and start > as_of


def superseded_ids(contracts, as_of: date) -> set[str]:
    """Documents replaced by a revision that is already effective on ``as_of``."""
    out = set()
    for c in contracts:
        if c.relation_type == REL_REVISION and c.parent_contract_id:
            start = eff_from(c)
            if start is not None and start <= as_of:
                out.add(c.parent_contract_id)
    return out


def root_base(c, by_id: dict):
    """Walk parent links up to the base document an amendment applies to."""
    seen = set()
    cur = c
    while cur is not None and not is_base(cur) and cur.id not in seen:
        seen.add(cur.id)
        cur = by_id.get(cur.parent_contract_id)
    return cur if cur is not None and is_base(cur) else None


@dataclass
class ResolvedTerms:
    value: Optional[Decimal]
    currency: Optional[str]
    end_date: Optional[date]
    amendment_ids: list[str] = field(default_factory=list)  # contributing, in order applied
    unplaced_ids: list[str] = field(default_factory=list)  # amendments with no effective date


def _amendments_of(base, contracts):
    by_id = {c.id: c for c in contracts}
    out = []
    for a in contracts:
        if a.relation_type != REL_AMENDMENT:
            continue
        rb = root_base(a, by_id)
        if rb is not None and rb.id == base.id:
            out.append(a)
    return out


def resolve_terms(base, contracts, as_of: date) -> ResolvedTerms:
    """Value / currency / end date of an agreement on ``as_of``."""
    mine = _amendments_of(base, contracts)
    unplaced = [a.id for a in mine if eff_from(a) is None]
    active = [a for a in mine if in_force(a, as_of)]
    active.sort(key=lambda a: (eff_from(a), a.version_number))
    value, currency, end = base.contract_value, base.currency, base.end_date
    used: list[str] = []
    for a in active:
        contributed = False
        if a.contract_value is not None:
            value, currency = a.contract_value, a.currency or currency
            contributed = True
        if a.end_date is not None:
            end = a.end_date
            contributed = True
        if contributed:
            used.append(a.id)
    return ResolvedTerms(value, currency, end, used, unplaced)


def effective_status(c, as_of: date, superseded: set[str], end: Optional[date] = None) -> str:
    """Computed status. ``end`` is the resolved contract end date for base documents."""
    if c.id in superseded:
        return STATUS_SUPERSEDED
    if c.status in ("draft", "terminated"):
        return c.status
    if is_pending(c, as_of):
        return STATUS_SCHEDULED
    if is_base(c):
        end = end if end is not None else c.end_date
        if end is not None and end < as_of:
            return "expired"
    else:  # amendment: its own validity window, not the revised contract end
        if c.effective_to is not None and c.effective_to < as_of:
            return "expired"
    return c.status


def lifecycle_label(c) -> str:
    if c.relation_type == "original":
        return "Original"
    return f"{c.relation_type.capitalize()} v{c.version_number}"


def current_agreements(contracts, as_of: date) -> list:
    """Base documents in play on ``as_of``: not replaced by an effective revision and
    not still scheduled. Amendments are not agreements in their own right."""
    sup = superseded_ids(contracts, as_of)
    return [c for c in contracts if is_base(c) and c.id not in sup and not is_pending(c, as_of)]


@dataclass
class ActiveVersion:
    base: Optional[object]
    amendments: list
    notes: list[str]
    terms: Optional[ResolvedTerms] = None  # terms on the requested date


def active_version_on(lineage_docs, on: date) -> ActiveVersion:
    notes: list[str] = []
    undated_amendments = [
        c for c in lineage_docs if c.relation_type == REL_AMENDMENT and eff_from(c) is None
    ]
    undated_bases = [c for c in lineage_docs if is_base(c) and eff_from(c) is None]
    if undated_amendments:
        notes.append(
            f"{len(undated_amendments)} amendment(s) have no effective date and were not applied."
        )
    if undated_bases:
        notes.append(
            f"{len(undated_bases)} document(s) have no start/effective date and were ignored."
        )

    bases = [c for c in lineage_docs if is_base(c) and eff_from(c) is not None and eff_from(c) <= on]
    if not bases:
        notes.append("No base document is effective on this date.")
        return ActiveVersion(None, [], notes)
    chosen = max(bases, key=lambda c: (eff_from(c), c.version_number))

    terms = resolve_terms(chosen, lineage_docs, on)
    # An explicit effective_to on the base caps its period; otherwise the (possibly
    # amended) contract end date decides.
    governing_end = chosen.effective_to if chosen.effective_to is not None else terms.end_date
    if governing_end is not None and governing_end < on:
        notes.append(
            f"The latest base document ended on {governing_end.isoformat()}; "
            "no version is recorded as active on this date."
        )
        return ActiveVersion(None, [], notes)

    by_id = {c.id: c for c in lineage_docs}
    amends = [
        a
        for a in lineage_docs
        if a.relation_type == REL_AMENDMENT
        and in_force(a, on)
        and (rb := root_base(a, by_id)) is not None
        and rb.id == chosen.id
    ]
    amends.sort(key=lambda a: (eff_from(a), a.version_number))
    return ActiveVersion(chosen, amends, notes, terms)
