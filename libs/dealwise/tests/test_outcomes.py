"""Phase 4: recorded outcomes and derived vendor performance.

The rules under test are the data-integrity ones from [R4]: outcomes are user-entered facts,
they may only describe historical agreements, vendor performance is derived rather than
stored, and a small sample is reported as insufficient rather than as a number.
"""

import pytest
from decimal import Decimal

from dealwise.constants import MIN_OUTCOME_SAMPLE, ROLE_PROPOSAL
from dealwise.db.models import Outcome
from dealwise.services import NotFound, ValidationError
from dealwise.services.errors import Forbidden
from dealwise.services.outcomes import INSUFFICIENT, OutcomeService
from sqlmodel import Session, select


@pytest.fixture()
def outcomes(engine):
    def make(user):
        return OutcomeService(engine, user)

    return make


@pytest.fixture()
def signed(svc_for, admin, add):
    """A signed historical agreement."""
    return add(svc_for(admin), "Managed services 2024", "Calder Systems",
               start_date="2024-01-01", end_date="2024-12-31")


# ---------------------------------------------------------------- recording -------------------
def test_record_and_read_back_an_outcome(outcomes, admin, signed):
    svc = outcomes(admin)
    svc.record(signed.id, status="completed", delivered_on_time=True, delivered_in_budget=False,
               quality_rating=4, would_use_again=True, actual_spend="125000", currency="usd",
               notes="Late start, recovered well.")
    got = svc.get(signed.id)
    assert got.status == "completed" and got.quality_rating == 4
    assert got.delivered_on_time is True and got.delivered_in_budget is False
    assert Decimal(got.actual_spend) == Decimal("125000") and got.currency == "USD"
    assert got.contract_title == "Managed services 2024"


def test_recording_twice_replaces_rather_than_duplicates(outcomes, admin, signed, engine):
    svc = outcomes(admin)
    svc.record(signed.id, quality_rating=2)
    svc.record(signed.id, quality_rating=5)
    assert svc.get(signed.id).quality_rating == 5
    with Session(engine) as s:
        assert len(s.exec(select(Outcome).where(Outcome.contract_id == signed.id)).all()) == 1


def test_issues_are_stored_and_sorted_by_severity(outcomes, admin, signed):
    svc = outcomes(admin)
    svc.record(signed.id, issues=[
        {"category": "billing", "severity": "low", "description": "Invoice format wrong"},
        {"category": "delivery", "severity": "high", "description": "Missed go-live by 6 weeks"},
        {"category": "support", "severity": "medium", "description": "Slow ticket response"},
    ])
    got = svc.get(signed.id)
    assert [i.severity for i in got.issues] == ["high", "medium", "low"]
    assert got.issues[0].category == "delivery"


def test_replacing_an_outcome_replaces_its_issues(outcomes, admin, signed):
    svc = outcomes(admin)
    svc.record(signed.id, issues=[{"category": "quality", "severity": "high", "description": "Bad"}])
    svc.record(signed.id, issues=[{"category": "support", "severity": "low", "description": "Minor"}])
    got = svc.get(signed.id)
    assert len(got.issues) == 1 and got.issues[0].category == "support"


def test_get_returns_none_when_nothing_was_recorded(outcomes, admin, signed):
    assert outcomes(admin).get(signed.id) is None


def test_delete_removes_the_outcome_and_its_issues(outcomes, admin, signed):
    svc = outcomes(admin)
    svc.record(signed.id, issues=[{"category": "quality", "severity": "low", "description": "x"}])
    svc.delete(signed.id)
    assert svc.get(signed.id) is None
    with pytest.raises(NotFound):
        svc.delete(signed.id)


# ---------------------------------------------------------------- [R4] integrity --------------
def test_an_outcome_cannot_be_recorded_against_a_proposal(outcomes, svc_for, admin, add):
    proposal = add(svc_for(admin), "Shiny new offer", "Calder Systems", role=ROLE_PROPOSAL,
                   start_date="2026-01-01")
    with pytest.raises(ValidationError, match="proposal"):
        outcomes(admin).record(proposal.id, status="completed")


def test_the_database_refuses_a_proposal_outcome_even_if_the_service_is_bypassed(engine, signed):
    """The CHECK constraint is the backstop behind the service-layer rule."""
    from sqlalchemy.exc import IntegrityError
    with Session(engine) as s:
        s.add(Outcome(contract_id=signed.id, contract_role=ROLE_PROPOSAL, status="completed"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_proposals_never_appear_in_the_outcome_list(outcomes, svc_for, admin, add, signed):
    add(svc_for(admin), "A proposal", "Calder Systems", role=ROLE_PROPOSAL, start_date="2026-01-01")
    outcomes(admin).record(signed.id, quality_rating=3)
    assert [o.contract_id for o in outcomes(admin).list()] == [signed.id]


# ---------------------------------------------------------------- validation ------------------
@pytest.mark.parametrize("kwargs,match", [
    ({"status": "nonsense"}, "Status must be"),
    ({"quality_rating": 0}, "between 1 and 5"),
    ({"quality_rating": 6}, "between 1 and 5"),
    ({"actual_spend": "1000"}, "currency"),
    ({"actual_spend": "-5", "currency": "USD"}, "negative"),
    ({"issues": [{"category": "weather", "description": "rain"}]}, "category must be"),
    ({"issues": [{"category": "quality", "severity": "apocalyptic", "description": "x"}]}, "severity must be"),
    ({"issues": [{"category": "quality", "description": "  "}]}, "needs a description"),
])
def test_invalid_input_is_refused(outcomes, admin, signed, kwargs, match):
    with pytest.raises(ValidationError, match=match):
        outcomes(admin).record(signed.id, **kwargs)


# ---------------------------------------------------------------- authorisation ---------------
def test_a_stranger_cannot_record_or_read_an_outcome(outcomes, svc_for, bob, carol, add):
    private = add(svc_for(bob), "Bob private", "Calder Systems", visibility="private",
                  start_date="2024-01-01")
    with pytest.raises(NotFound):
        outcomes(carol).record(private.id, quality_rating=1)
    outcomes(bob).record(private.id, quality_rating=5)
    with pytest.raises(NotFound):
        outcomes(carol).get(private.id)


def test_a_viewer_cannot_record_an_outcome_on_someone_elses_contract(outcomes, svc_for, bob,
                                                                      carol, add):
    shared = add(svc_for(bob), "Org wide", "Calder Systems", start_date="2024-01-01")
    assert outcomes(carol).get(shared.id) is None  # she can see it
    with pytest.raises(Forbidden):                 # but not record against it
        outcomes(carol).record(shared.id, quality_rating=3)


def test_outcomes_of_hidden_contracts_stay_out_of_the_list(outcomes, svc_for, bob, carol, add):
    hidden = add(svc_for(bob), "Hidden", "Calder Systems", visibility="private",
                 start_date="2024-01-01")
    outcomes(bob).record(hidden.id, quality_rating=5, notes="SECRET-NOTE")
    assert outcomes(carol).list() == []
    assert "SECRET-NOTE" not in str(outcomes(carol).all_vendor_performance())


# ---------------------------------------------------------------- vendor performance ----------
def _three_outcomes(outcomes, svc_for, admin, add, vendor="Calder Systems"):
    ids = []
    for i, (on_time, budget, quality, again) in enumerate([
        (True, True, 5, True), (True, False, 4, True), (False, False, 2, False)
    ], start=1):
        c = add(svc_for(admin), f"Contract {i}", vendor, start_date=f"202{i}-01-01",
                end_date=f"202{i}-12-31")
        outcomes(admin).record(c.id, delivered_on_time=on_time, delivered_in_budget=budget,
                               quality_rating=quality, would_use_again=again,
                               actual_spend=f"{100000 * i}", currency="USD")
        ids.append(c.id)
    return ids


def test_vendor_performance_is_derived_from_recorded_outcomes(outcomes, svc_for, admin, add,
                                                               engine):
    from dealwise.services import VendorService
    _three_outcomes(outcomes, svc_for, admin, add)
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Calder Systems"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert perf.outcomes_recorded == 3 and perf.has_enough_data
    assert perf.on_time.pct == pytest.approx(66.7, abs=0.1)   # 2 of 3
    assert perf.in_budget.pct == pytest.approx(33.3, abs=0.1)  # 1 of 3
    assert perf.average_quality == pytest.approx(3.7, abs=0.1)
    assert perf.spend_by_currency == {"USD": 600000}


def test_a_small_sample_is_reported_as_insufficient_not_as_a_number(outcomes, svc_for, admin,
                                                                     add, engine):
    from dealwise.services import VendorService
    c = add(svc_for(admin), "Only one", "Lonely Vendor", start_date="2024-01-01")
    outcomes(admin).record(c.id, delivered_on_time=True, quality_rating=5)
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Lonely Vendor"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert perf.outcomes_recorded == 1 and not perf.has_enough_data
    assert perf.on_time.pct is None and perf.average_quality is None
    assert INSUFFICIENT in perf.on_time.describe("On time")
    assert str(MIN_OUTCOME_SAMPLE) in perf.coverage_note


def test_a_vendor_with_no_outcomes_says_so_instead_of_inferring(outcomes, svc_for, admin, add,
                                                                 engine):
    from dealwise.services import VendorService
    add(svc_for(admin), "Never reviewed", "Silent Vendor", start_date="2024-01-01",
        contract_value="500000", currency="USD")
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Silent Vendor"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert perf.outcomes_recorded == 0 and perf.contracts_visible == 1
    assert "No outcomes have been recorded" in perf.coverage_note
    assert "never inferred from contract text" in perf.coverage_note
    assert perf.on_time.pct is None and perf.spend_by_currency == {}


def test_performance_is_never_stored_as_a_score():
    """[R2]/[R4]: there is no vendor score column anywhere."""
    from dealwise.db.models import Vendor
    cols = set(Vendor.__table__.columns.keys())
    assert not {"score", "rating", "performance", "quality"} & cols


def test_performance_counts_only_contracts_the_caller_may_see(outcomes, svc_for, admin, bob,
                                                               carol, add, engine):
    from dealwise.services import VendorService
    shared = add(svc_for(admin), "Shared", "Split Vendor", start_date="2024-01-01")
    hidden = add(svc_for(bob), "Hidden", "Split Vendor", visibility="private",
                 start_date="2024-02-01")
    outcomes(admin).record(shared.id, delivered_on_time=True)
    outcomes(bob).record(hidden.id, delivered_on_time=False)
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Split Vendor"][0].id
    carol_view = outcomes(carol).vendor_performance(vid)
    assert carol_view.contracts_visible == 1 and carol_view.outcomes_recorded == 1
    assert carol_view.on_time.yes == 1          # only the shared one
    admin_view = outcomes(admin).vendor_performance(vid)
    assert admin_view.outcomes_recorded == 2    # admins see both


def test_currencies_are_never_summed_together(outcomes, svc_for, admin, add, engine):
    from dealwise.services import VendorService
    for i, cur in enumerate(("USD", "EUR", "USD"), start=1):
        c = add(svc_for(admin), f"Multi {i}", "Global Vendor", start_date=f"202{i}-01-01")
        outcomes(admin).record(c.id, actual_spend="1000", currency=cur)
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Global Vendor"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert perf.spend_by_currency == {"USD": 2000, "EUR": 1000}


def test_issues_are_counted_by_category_and_severity(outcomes, svc_for, admin, add, engine):
    from dealwise.services import VendorService
    ids = _three_outcomes(outcomes, svc_for, admin, add, vendor="Issue Vendor")
    outcomes(admin).record(ids[0], issues=[
        {"category": "delivery", "severity": "high", "description": "late"},
        {"category": "delivery", "severity": "low", "description": "minor slip"},
        {"category": "billing", "severity": "high", "description": "overcharged"},
    ])
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Issue Vendor"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert perf.issues_by_category == {"delivery": 2, "billing": 1}
    assert perf.issues_by_severity == {"high": 2, "low": 1}


def test_early_termination_is_counted(outcomes, svc_for, admin, add, engine):
    from dealwise.services import VendorService
    ids = _three_outcomes(outcomes, svc_for, admin, add, vendor="Exit Vendor")
    outcomes(admin).record(ids[2], status="terminated_early")
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Exit Vendor"][0].id
    assert outcomes(admin).vendor_performance(vid).terminated_early == 1


def test_all_vendor_performance_ranks_by_how_much_is_known(outcomes, svc_for, admin, add):
    _three_outcomes(outcomes, svc_for, admin, add, vendor="Well Known")
    quiet = add(svc_for(admin), "Quiet one", "Barely Known", start_date="2024-01-01")
    outcomes(admin).record(quiet.id, quality_rating=3)
    ranked = outcomes(admin).all_vendor_performance()
    assert ranked[0].vendor_name == "Well Known" and ranked[0].outcomes_recorded == 3
    assert any(p.vendor_name == "Barely Known" for p in ranked)


def test_contracts_awaiting_outcome_excludes_ones_already_recorded(outcomes, svc_for, admin,
                                                                    add, signed):
    other = add(svc_for(admin), "Not yet reviewed", "Calder Systems", start_date="2024-01-01")
    titles = {c.title for c in outcomes(admin).contracts_awaiting_outcome()}
    assert {"Managed services 2024", "Not yet reviewed"} <= titles
    outcomes(admin).record(signed.id, quality_rating=4)
    titles = {c.title for c in outcomes(admin).contracts_awaiting_outcome()}
    assert "Managed services 2024" not in titles and other.c.title in titles


def test_awaiting_outcome_never_lists_a_proposal(outcomes, svc_for, admin, add):
    add(svc_for(admin), "A proposal", "Calder Systems", role=ROLE_PROPOSAL, start_date="2026-01-01")
    assert all(c.role != ROLE_PROPOSAL for c in outcomes(admin).contracts_awaiting_outcome())


def test_rate_describe_wording(outcomes, svc_for, admin, add, engine):
    from dealwise.services import VendorService
    _three_outcomes(outcomes, svc_for, admin, add, vendor="Wording Vendor")
    vid = [v for v in VendorService(engine, admin).list() if v.name == "Wording Vendor"][0].id
    perf = outcomes(admin).vendor_performance(vid)
    assert "67% of 3 recorded outcome(s)" in perf.on_time.describe("On time")
    assert "not recorded" in perf.on_time.__class__(0, 0).describe("Anything")


# ---------------------------------------------------------------- dashboard coverage ---------
def test_dashboard_reports_outcome_coverage(outcomes, svc_for, admin, add, engine):
    from datetime import date
    from dealwise.services.metrics import compute_dashboard
    ended = add(svc_for(admin), "Ended deal", "Calder Systems",
                start_date="2023-01-01", end_date="2023-12-31")
    add(svc_for(admin), "Still running", "Calder Systems",
        start_date="2024-01-01", end_date="2099-12-31")
    today = date(2025, 6, 1)
    m = compute_dashboard(engine, admin, today=today)
    assert m.outcomes_possible == 1 and m.outcomes_recorded == 0
    assert m.outcome_coverage_pct == 0
    outcomes(admin).record(ended.id, quality_rating=4,
                           issues=[{"category": "delivery", "severity": "high", "description": "late"}])
    m = compute_dashboard(engine, admin, today=today)
    assert m.outcomes_recorded == 1 and m.outcome_coverage_pct == 100
    assert m.issues_by_severity == {"high": 1}


def test_dashboard_coverage_ignores_contracts_the_caller_cannot_see(outcomes, svc_for, bob,
                                                                     carol, add, engine):
    from datetime import date
    from dealwise.services.metrics import compute_dashboard
    hidden = add(svc_for(bob), "Hidden ended", "Calder Systems", visibility="private",
                 start_date="2023-01-01", end_date="2023-12-31")
    outcomes(bob).record(hidden.id, quality_rating=1)
    m = compute_dashboard(engine, carol, today=date(2025, 6, 1))
    assert m.outcomes_recorded == 0 and m.outcomes_possible == 0


def test_dashboard_coverage_excludes_proposals(outcomes, svc_for, admin, add, engine):
    from datetime import date
    from dealwise.constants import ROLE_PROPOSAL
    from dealwise.services.metrics import compute_dashboard
    add(svc_for(admin), "Old proposal", "Calder Systems", role=ROLE_PROPOSAL,
        start_date="2023-01-01", end_date="2023-12-31")
    m = compute_dashboard(engine, admin, today=date(2025, 6, 1))
    assert m.outcomes_possible == 0  # a proposal is never "due for review"
