"""Regression tests for amendment / revision lifecycle semantics.

Semantics under test (see DEALWISE_AUDIT.md [R1]):
* An amendment's *validity window* is effective_from..effective_to. effective_to
  is NEVER taken from end_date.
* An amendment's contract_value / end_date are the REVISED AGREEMENT's terms.
  They apply while the amendment is in force; after effective_to the terms revert
  to the next applicable layer (earlier amendment, else the base document).
* Several amendments are layered field-by-field: later effective_from wins, ties
  go to the higher version number.
* A revision supersedes its parent only from its own effective date.
"""

from datetime import date
from decimal import Decimal

import pytest
from dealwise.db.models import Contract
from dealwise.services import ValidationError
from dealwise.services import lifecycle as lc
from dealwise.services.metrics import compute_dashboard

D = date.fromisoformat


def doc(id, rel="original", parent=None, ver=1, **kw):
    return Contract(id=id, title=id, lineage_id="o", owner_id="u", relation_type=rel,
                    parent_contract_id=parent, version_number=ver, **kw)  # fmt: skip


def base(**kw):
    d = dict(start_date=D("2023-01-01"), end_date=D("2023-12-31"),
             contract_value=Decimal("1000"), currency="USD")  # fmt: skip
    d.update(kw)
    return doc("o", **d)


def terms(docs, on):
    return lc.resolve_terms(docs[0], docs, on)


# ---- 1. amendment becomes effective ------------------------------------------
def test_amendment_applies_from_its_effective_date():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-06-01"),
             contract_value=Decimal("1500"), end_date=D("2024-06-30"), currency="USD")  # fmt: skip
    docs = [base(), a1]
    before, on = terms(docs, D("2023-05-31")), terms(docs, D("2023-06-01"))
    assert (before.value, before.end_date) == (Decimal("1000"), D("2023-12-31"))
    assert (on.value, on.end_date) == (Decimal("1500"), D("2024-06-30"))


# ---- 2. amendment reaches its effective end -----------------------------------
def test_expired_amendment_stops_affecting_terms():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"),
             effective_to=D("2023-05-31"), contract_value=Decimal("1200"), currency="USD")  # fmt: skip
    docs = [base(), a1]
    assert terms(docs, D("2023-05-31")).value == Decimal("1200")  # last day: still in force
    after = terms(docs, D("2023-06-01"))
    assert after.value == Decimal("1000") and after.amendment_ids == []  # reverts to base


def test_amendment_end_date_is_not_its_validity_period():
    """end_date (revised agreement end) must not be mistaken for the amendment's validity."""
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-06-01"), end_date=D("2024-06-30"))
    docs = [base(), a1]
    # permanent amendment: still in force long after its end_date value has passed
    assert terms(docs, D("2025-01-01")).end_date == D("2024-06-30")
    av = lc.active_version_on(docs, D("2024-03-01"))
    assert av.base is not None and av.base.id == "o", "extension amendment must keep the contract active"
    assert [a.id for a in av.amendments] == ["a1"]
    assert av.terms.end_date == D("2024-06-30")
    late = lc.active_version_on(docs, D("2024-09-01"))
    assert late.base is None  # contract really ended on the amended date
    assert any("ended" in n for n in late.notes)


def test_explicit_effective_to_on_base_caps_its_period():
    docs = [base(effective_to=D("2023-06-30"))]
    assert lc.active_version_on(docs, D("2023-07-15")).base is None


# ---- 3. multiple amendments ---------------------------------------------------
def test_multiple_amendments_are_layered_field_by_field_in_order():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), contract_value=Decimal("1200"), currency="USD")  # fmt: skip
    a2 = doc("a2", "amendment", "o", 3, effective_from=D("2023-07-01"), end_date=D("2024-12-31"))
    a3 = doc("a3", "amendment", "o", 4, effective_from=D("2023-09-01"), contract_value=Decimal("2000"), currency="USD")  # fmt: skip
    docs = [base(), a3, a1, a2]  # input order must not matter
    t = terms(docs, D("2023-08-01"))
    assert (t.value, t.end_date, t.amendment_ids) == (Decimal("1200"), D("2024-12-31"), ["a1", "a2"])
    t = terms(docs, D("2023-10-01"))
    assert (t.value, t.end_date) == (Decimal("2000"), D("2024-12-31"))


def test_amendment_of_an_amendment_applies_to_the_base():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), contract_value=Decimal("1200"), currency="USD")  # fmt: skip
    a2 = doc("a2", "amendment", "a1", 3, effective_from=D("2023-04-01"), contract_value=Decimal("1300"), currency="USD")  # fmt: skip
    assert terms([base(), a1, a2], D("2023-05-01")).value == Decimal("1300")


# ---- 4. overlapping effective periods -------------------------------------------
def test_overlapping_amendments_later_start_wins_then_reverts_to_earlier_layer():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), effective_to=D("2023-12-31"),
             contract_value=Decimal("1200"), currency="USD")  # fmt: skip
    a2 = doc("a2", "amendment", "o", 3, effective_from=D("2023-06-01"), effective_to=D("2023-08-31"),
             contract_value=Decimal("1800"), currency="USD")  # fmt: skip
    docs = [base(), a1, a2]
    assert terms(docs, D("2023-04-15")).value == Decimal("1200")
    assert terms(docs, D("2023-07-15")).value == Decimal("1800")
    assert terms(docs, D("2023-09-15")).value == Decimal("1200")  # a2 over: back to a1, not base
    assert terms(docs, D("2024-01-15")).value == Decimal("1000")  # both over


def test_overlap_with_same_start_higher_version_wins():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), contract_value=Decimal("1200"), currency="USD")  # fmt: skip
    a2 = doc("a2", "amendment", "o", 3, effective_from=D("2023-03-01"), contract_value=Decimal("1300"), currency="USD")  # fmt: skip
    assert terms([base(), a1, a2], D("2023-04-01")).value == Decimal("1300")


def test_active_version_lists_only_amendments_in_force():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), effective_to=D("2023-05-31"))
    a2 = doc("a2", "amendment", "o", 3, effective_from=D("2023-04-01"))
    av = lc.active_version_on([base(), a1, a2], D("2023-07-01"))
    assert [a.id for a in av.amendments] == ["a2"]
    assert [a.id for a in lc.active_version_on([base(), a1, a2], D("2023-04-15")).amendments] == ["a1", "a2"]


# ---- 5. undated / future amendments --------------------------------------------
def test_undated_amendment_is_not_applied_and_is_reported():
    a1 = doc("a1", "amendment", "o", 2, contract_value=Decimal("9999"), currency="USD")  # no dates at all
    t = terms([base(), a1], D("2023-06-01"))
    assert t.value == Decimal("1000") and t.unplaced_ids == ["a1"]
    assert any("no effective date" in n for n in lc.active_version_on([base(), a1], D("2023-06-01")).notes)


def test_signed_date_is_the_default_effective_date_for_amendments():
    a1 = doc("a1", "amendment", "o", 2, signed_date=D("2023-06-01"), contract_value=Decimal("1500"), currency="USD")  # fmt: skip
    assert terms([base(), a1], D("2023-07-01")).value == Decimal("1500")


def test_future_amendment_not_applied_yet():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2030-01-01"), contract_value=Decimal("1"), currency="USD")  # fmt: skip
    assert terms([base(), a1], D("2025-01-01")).value == Decimal("1000")


# ---- 6. revisions ---------------------------------------------------------------
def test_revision_supersedes_only_from_its_effective_date():
    rev = doc("r", "revision", "o", 2, start_date=D("2024-01-01"), end_date=D("2024-12-31"))
    docs = [base(), rev]
    assert lc.superseded_ids(docs, D("2023-12-31")) == set()
    assert lc.superseded_ids(docs, D("2024-01-01")) == {"o"}


def test_future_revision_is_scheduled_not_double_counted():
    rev = doc("r", "revision", "o", 2, start_date=D("2024-01-01"), end_date=D("2024-12-31"))
    docs = [base(), rev]
    today = D("2023-11-01")
    sup = lc.superseded_ids(docs, today)
    assert lc.effective_status(rev, today, sup) == "scheduled"
    assert lc.effective_status(docs[0], today, sup) == "active"
    assert [c.id for c in lc.current_agreements(docs, today)] == ["o"]
    assert [c.id for c in lc.current_agreements(docs, D("2024-02-01"))] == ["r"]


def test_undated_revision_does_not_supersede():
    rev = doc("r", "revision", "o", 2)
    assert lc.superseded_ids([base(), rev], D("2025-01-01")) == set()


def test_amendment_status_reflects_its_own_window():
    a1 = doc("a1", "amendment", "o", 2, effective_from=D("2023-03-01"), effective_to=D("2023-05-31"),
             end_date=D("2030-01-01"))  # fmt: skip
    sup = set()
    assert lc.effective_status(a1, D("2023-04-01"), sup) == "active"
    assert lc.effective_status(a1, D("2023-06-01"), sup) == "expired"  # window over, whatever end_date says


# ---- service + dashboard ----------------------------------------------------------
@pytest.fixture()
def dash(engine, admin, root):
    return lambda on, user=admin: compute_dashboard(engine, user, on, root)


def test_dashboard_value_follows_temporary_amendment(svc_for, admin, add, dash):
    s = svc_for(admin)
    o = add(s, "MSA", start_date="2024-01-01", end_date="2026-12-31", contract_value="1000", currency="USD")
    add(s, "Temp uplift", relation_type="amendment", parent_contract_id=o.id, effective_from="2024-06-01",
        effective_to="2025-01-15", contract_value="1500", currency="USD")
    assert dash(D("2024-05-01")).value_by_currency == {"USD": Decimal("1000.00")}
    assert dash(D("2024-12-01")).value_by_currency == {"USD": Decimal("1500.00")}
    assert dash(D("2025-02-01")).value_by_currency == {"USD": Decimal("1000.00")}


def test_dashboard_expiry_follows_extension_amendment(svc_for, admin, add, dash):
    s = svc_for(admin)
    o = add(s, "MSA", start_date="2024-01-01", end_date="2025-01-20", contract_value="1", currency="USD")
    add(s, "Extension", relation_type="amendment", parent_contract_id=o.id, effective_from="2024-12-01",
        end_date="2025-12-31")
    m = dash(D("2025-01-01"))
    assert m.expiring == {30: 0, 60: 0, 90: 0} and m.by_status == {"active": 1}
    assert dash(D("2026-01-02")).by_status == {"expired": 1}


def test_dashboard_before_amendment_takes_effect_uses_original_dates(svc_for, admin, add, dash):
    s = svc_for(admin)
    o = add(s, "MSA", start_date="2024-01-01", end_date="2025-01-20", contract_value="1", currency="USD")
    add(s, "Extension", relation_type="amendment", parent_contract_id=o.id, effective_from="2025-01-10",
        end_date="2025-12-31")
    assert dash(D("2025-01-01")).expiring[30] == 1  # extension not in force yet
    assert dash(D("2025-01-11")).expiring[30] == 0


def test_dashboard_revision_supersedes_without_double_counting(svc_for, admin, add, dash):
    s = svc_for(admin)
    o = add(s, "v1", start_date="2024-01-01", end_date="2026-12-31", contract_value="100", currency="USD")
    add(s, "v2", relation_type="revision", parent_contract_id=o.id, start_date="2025-06-01",
        end_date="2027-12-31", contract_value="150", currency="USD")
    before, after = dash(D("2025-05-31")), dash(D("2025-06-01"))
    assert (before.agreements, before.value_by_currency) == (1, {"USD": Decimal("100.00")})
    assert (after.agreements, after.value_by_currency) == (1, {"USD": Decimal("150.00")})
    assert before.documents == after.documents == 2


def test_dashboard_reports_unplaced_and_scheduled_documents(svc_for, engine, admin, add, dash):
    from dealwise.db.models import Contract as C
    from sqlmodel import Session, select

    s = svc_for(admin)
    o = add(s, "MSA", start_date="2024-01-01", end_date="2026-12-31", contract_value="100", currency="USD")
    add(s, "Dated amendment", relation_type="amendment", parent_contract_id=o.id, effective_from="2024-02-01")
    add(s, "v2", relation_type="revision", parent_contract_id=o.id, start_date="2030-01-01")
    with Session(engine) as ses:  # simulate a legacy undated amendment (service now forbids creating one)
        a = ses.exec(select(C).where(C.title == "Dated amendment")).one()
        a.effective_from = None
        ses.add(a)
        ses.commit()
    m = dash(D("2025-01-01"))
    assert m.unapplied_amendments == 1 and m.scheduled == 1 and m.agreements == 1


def test_proposal_amendments_do_not_touch_historical_statistics(svc_for, admin, add, dash):
    s = svc_for(admin)
    add(s, "Signed", start_date="2024-01-01", end_date="2026-12-31", contract_value="100", currency="USD")
    p = add(s, "Proposal", role="proposal", start_date="2024-01-01", end_date="2026-12-31",
            contract_value="999", currency="USD")  # fmt: skip
    add(s, "Proposal amendment", role="proposal", relation_type="amendment", parent_contract_id=p.id,
        effective_from="2024-02-01", contract_value="5000", currency="USD", end_date="2024-03-01")
    m = dash(D("2025-01-01"))
    assert (m.agreements, m.documents) == (1, 1) and m.value_by_currency == {"USD": Decimal("100.00")}


def test_amendment_and_revision_require_an_effective_date(svc_for, admin, add):
    s = svc_for(admin)
    o = add(s, "MSA", start_date="2024-01-01", end_date="2026-12-31")
    with pytest.raises(ValidationError):
        add(s, "No date", relation_type="amendment", parent_contract_id=o.id)
    with pytest.raises(ValidationError):
        add(s, "No date rev", relation_type="revision", parent_contract_id=o.id)
    add(s, "Signed only", relation_type="amendment", parent_contract_id=o.id, signed_date="2024-05-01")  # ok


def test_active_version_lookup_reports_terms_on_that_date(svc_for, admin, add):
    s = svc_for(admin)
    o = add(s, "MSA", start_date="2023-01-01", end_date="2023-12-31", contract_value="1000", currency="USD")
    add(s, "Uplift", relation_type="amendment", parent_contract_id=o.id, effective_from="2023-06-01",
        contract_value="1500", currency="USD", end_date="2024-06-30")
    before, after = s.active_version_on(o.id, D("2023-03-01")), s.active_version_on(o.id, D("2024-03-01"))
    assert (before.terms.value, before.terms.end_date) == (Decimal("1000.00"), D("2023-12-31"))
    assert (after.terms.value, after.terms.end_date) == (Decimal("1500.00"), D("2024-06-30"))
    assert after.base.id == o.id
