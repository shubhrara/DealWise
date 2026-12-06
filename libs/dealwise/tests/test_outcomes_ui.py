"""Outcomes tab handlers: recording, the performance table and isolation."""

import types

import pytest
from dealwise.constants import MIN_OUTCOME_SAMPLE, ROLE_PROPOSAL
from dealwise.services.outcomes import INSUFFICIENT, OutcomeService
from dealwise.ui import common
from dealwise.ui import outcomes as ui_mod


@pytest.fixture()
def page(monkeypatch, engine):
    for mod in (common, ui_mod):
        monkeypatch.setattr(mod, "get_engine", lambda: engine)
    p = ui_mod.OutcomesPage.__new__(ui_mod.OutcomesPage)
    p._app = types.SimpleNamespace(f_user_management=True)
    return p


@pytest.fixture()
def signed(svc_for, admin, add):
    return add(svc_for(admin), "Managed services 2024", "Calder Systems",
               start_date="2024-01-01", end_date="2024-12-31")


def test_refresh_offers_contracts_awaiting_an_outcome(page, admin, signed):
    out = page.refresh(admin.user_id, None)
    labels = [label for label, _ in out[0]["choices"]]
    assert any("Managed services 2024" in s and "not yet recorded" in s for s in labels)


def test_refresh_signed_out_shows_the_sign_in_message(page):
    assert page.refresh(None, None)[1] == common.SIGN_IN_MSG


def test_proposals_are_never_offered(page, svc_for, admin, add, signed):
    add(svc_for(admin), "Shiny proposal", "Calder Systems", role=ROLE_PROPOSAL,
        start_date="2026-01-01")
    labels = [label for label, _ in page.refresh(admin.user_id, None)[0]["choices"]]
    assert not any("Shiny proposal" in s for s in labels)


def test_save_records_an_outcome_and_updates_the_tables(page, admin, signed, engine):
    out = page.save(admin.user_id, signed.id, "completed", 4, "yes", "no", "yes",
                    "125000", "USD", "2024-12-31", "Recovered well", "")
    assert "Outcome saved" in out[0]
    row = out[1][0]
    assert row[0] == "Managed services 2024" and row[3] == "Yes" and row[4] == "No"
    assert "USD 125,000.00" in row[7]
    assert OutcomeService(engine, admin).get(signed.id).quality_rating == 4


def test_save_parses_issue_lines(page, admin, signed, engine):
    page.save(admin.user_id, signed.id, "completed", 3, "", "", "", "", "", "",
              "", "delivery | high | Missed go-live by six weeks\nbilling | low | Wrong PO number")
    got = OutcomeService(engine, admin).get(signed.id)
    assert [(i.category, i.severity) for i in got.issues] == [("delivery", "high"), ("billing", "low")]


def test_a_malformed_issue_line_is_explained_not_swallowed(page, admin, signed):
    out = page.save(admin.user_id, signed.id, "completed", None, "", "", "", "", "", "",
                    "", "this line has no pipes")
    assert "Not saved" in out[0] and "category | severity | description" in out[0]


def test_an_invalid_value_is_reported(page, admin, signed):
    out = page.save(admin.user_id, signed.id, "completed", None, "", "", "", "1000", "", "", "", "")
    assert "Not saved" in out[0] and "currency" in out[0]


def test_saving_without_choosing_a_contract_warns(page, admin):
    assert "Choose a contract" in page.save(admin.user_id, None, "completed", None, "", "", "",
                                             "", "", "", "", "")[0]


def test_on_select_loads_an_existing_outcome_into_the_form(page, admin, signed):
    page.save(admin.user_id, signed.id, "terminated_early", 2, "no", "no", "no",
              "50000", "EUR", "2024-06-30", "Ended early", "support | medium | Slow responses")
    form = page.on_select(admin.user_id, signed.id)
    assert form[0] == "terminated_early" and form[1] == 2
    assert form[2] == "no" and form[6] == "EUR" and form[7] == "2024-06-30"
    assert "support | medium | Slow responses" in form[9]


def test_on_select_clears_the_form_for_a_contract_with_no_outcome(page, admin, signed):
    assert page.on_select(admin.user_id, signed.id) == ["completed", None, "", "", "", "", "", "", "", ""]


def test_delete_removes_the_record(page, admin, signed, engine):
    page.save(admin.user_id, signed.id, "completed", 5, "", "", "", "", "", "", "", "")
    out = page.remove(admin.user_id, signed.id)
    assert "deleted" in out[0]
    assert OutcomeService(engine, admin).get(signed.id) is None


def test_performance_table_reports_small_samples_honestly(page, svc_for, admin, add):
    c = add(svc_for(admin), "Only one", "Lonely Vendor", start_date="2024-01-01")
    page.save(admin.user_id, c.id, "completed", 5, "yes", "yes", "yes", "", "", "", "", "")
    out = page.refresh(admin.user_id, None)
    perf = {r[0]: r for r in out[3]}
    assert INSUFFICIENT in perf["Lonely Vendor"][2]        # on-time rate
    assert str(MIN_OUTCOME_SAMPLE) in out[4]               # the note explains why


def test_performance_table_shows_rates_once_there_is_enough_data(page, svc_for, admin, add):
    for i, ok in enumerate([True, True, False], start=1):
        c = add(svc_for(admin), f"Deal {i}", "Busy Vendor", start_date=f"202{i}-01-01")
        page.save(admin.user_id, c.id, "completed", 4, "yes" if ok else "no", "", "", "", "", "", "", "")
    perf = {r[0]: r for r in page.refresh(admin.user_id, None)[3]}
    assert "67% (n=3)" in perf["Busy Vendor"][2]
    assert INSUFFICIENT not in perf["Busy Vendor"][2]


def test_a_vendor_without_outcomes_is_described_not_scored(page, svc_for, admin, add):
    add(svc_for(admin), "Never reviewed", "Silent Vendor", start_date="2024-01-01")
    perf = {r[0]: r for r in page.refresh(admin.user_id, None)[3]}
    assert perf["Silent Vendor"][2] == "not recorded"
    assert "never inferred from contract text" in perf["Silent Vendor"][8]


def test_another_users_private_outcome_never_shows(page, svc_for, bob, carol, add, engine):
    hidden = add(svc_for(bob), "Hidden deal", "Split Vendor", visibility="private",
                 start_date="2024-01-01")
    OutcomeService(engine, bob).record(hidden.id, quality_rating=5, notes="SECRET-NOTE")
    out = page.refresh(carol.user_id, None)
    assert "SECRET-NOTE" not in str(out) and "Hidden deal" not in str(out)
