"""Deal Evaluation tab handlers: proposal listing, evaluation output and isolation."""

import types

import pytest
from dealwise.constants import ROLE_PROPOSAL
from dealwise.ui import common
from dealwise.ui import evaluation as ui_mod

from ._samples import CANARY, SAMPLE_PAGES
from .test_evaluation import PROPOSAL_PAGES


@pytest.fixture()
def page(monkeypatch, engine, root):
    for mod in (common, ui_mod):
        monkeypatch.setattr(mod, "get_engine", lambda: engine)
    monkeypatch.setattr("dealwise.config.storage_root", lambda base=None: root)
    p = ui_mod.EvaluationPage.__new__(ui_mod.EvaluationPage)
    p._app = types.SimpleNamespace(f_user_management=True)
    return p


@pytest.fixture()
def ready(svc_for, intel, admin, add_doc):
    hist = add_doc(svc_for(admin), SAMPLE_PAGES, title="Historical MSA", vendor="Northwind Cloud Ltd",
                   category="Cloud", contract_value="240000", currency="USD", start_date="2024-03-01",
                   end_date="2027-02-28")
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Renewal Proposal",
                   vendor="Northwind Cloud Ltd", category="Cloud", contract_value="300000",
                   currency="USD", role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    for c in (hist, prop):
        ing.ingest(c.id)
        ext.run(c.id)
    return hist, prop


def test_refresh_lists_only_proposals(page, ready, admin):
    hist, prop = ready
    choices = page.refresh(admin.user_id, None)[0]["choices"]
    ids = {cid for _, cid in choices}
    assert prop.id in ids and hist.id not in ids  # historical documents are not evaluatable


def test_refresh_with_no_proposals_explains_how_to_add_one(page, svc_for, admin, add_doc):
    add_doc(svc_for(admin), SAMPLE_PAGES, title="Only historical")
    out = page.refresh(admin.user_id, None)
    assert out[0]["choices"] == [] and "role to *Proposal*" in out[1]


def test_refresh_signed_out_shows_the_sign_in_message(page):
    out = page.refresh(None, None)
    assert out[1] == common.SIGN_IN_MSG


def test_evaluate_renders_references_and_terms(page, ready, admin):
    hist, prop = ready
    status, refs, terms = page.evaluate(admin.user_id, prop.id)
    assert "Renewal Proposal" in status and "1 historical contract" in status
    assert "does not reduce a deal to one score" in status
    assert refs[0][0] == "Historical MSA" and "same vendor" in refs[0][2]
    rows = {r[1]: r for r in terms}
    assert rows["Contract value"][2].startswith("USD 300,000")
    assert rows["Contract value"][3].startswith("USD 240,000")
    assert rows["Contract value"][5] == "Unfavourable"
    assert "p." in rows["Contract value"][7]  # evidence locators are shown


def test_evaluate_shows_every_category_even_when_empty(page, ready, admin):
    _, prop = ready
    terms = page.evaluate(admin.user_id, prop.id)[2]
    labels = {r[0] for r in terms}
    assert {"Financial", "Payment", "Term and renewal", "Termination",
            "Liability and indemnity", "Legal and governance",
            "Obligations and service levels"} <= labels


def test_evaluate_without_a_selection_warns(page, admin):
    out = page.evaluate(admin.user_id, None)
    assert out[1][0][0] == "" and ui_mod.PICK_MSG in out[0]


def test_evaluate_never_shows_a_contract_the_caller_cannot_see(page, svc_for, intel, admin, bob,
                                                               carol, add_doc):
    add_doc(svc_for(admin), SAMPLE_PAGES, title="Org MSA", vendor="Shared Vendor",
            start_date="2024-01-01")
    secret = add_doc(svc_for(bob), [SAMPLE_PAGES[0] + f"\n{CANARY}"], title="Bob secret",
                     vendor="Shared Vendor", visibility="private", start_date="2024-01-01")
    prop = add_doc(svc_for(carol), PROPOSAL_PAGES, title="Carol proposal", vendor="Shared Vendor",
                   role=ROLE_PROPOSAL, start_date="2026-01-01")
    for who, cid in ((bob, secret.id), (carol, prop.id)):
        intel(who)[0].ingest(cid)
        intel(who)[1].run(cid)
    out = page.evaluate(carol.user_id, prop.id)
    assert CANARY not in str(out) and "Bob secret" not in str(out)


def test_evaluate_a_proposal_of_another_user_shows_nothing(page, svc_for, intel, bob, carol,
                                                            add_doc):
    prop = add_doc(svc_for(bob), PROPOSAL_PAGES, title="Bob proposal", role=ROLE_PROPOSAL,
                   visibility="private", start_date="2026-01-01")
    intel(bob)[0].ingest(prop.id)
    intel(bob)[1].run(prop.id)
    out = page.evaluate(carol.user_id, prop.id)
    assert "Bob proposal" not in str(out)


# ---------------------------------------------------------------- Phase 5: report -------------
def test_build_report_summarises_and_offers_a_download(page, ready, admin, tmp_path, monkeypatch):
    monkeypatch.setattr("dealwise.config.download_dir", lambda: tmp_path)
    _, prop = ready
    md, file_update = page.build_report(admin.user_id, prop.id, "html")
    assert "Renewal Proposal" in md
    assert "What could not be assessed" in md
    assert file_update["visible"] is True
    from pathlib import Path
    out = Path(file_update["value"])
    assert out.exists() and out.suffix == ".html"
    assert "Deal evaluation" in out.read_text(encoding="utf-8")


def test_report_markdown_format_is_offered_too(page, ready, admin, tmp_path, monkeypatch):
    monkeypatch.setattr("dealwise.config.download_dir", lambda: tmp_path)
    _, prop = ready
    _, file_update = page.build_report(admin.user_id, prop.id, "md")
    from pathlib import Path
    assert Path(file_update["value"]).suffix == ".md"


def test_report_without_a_selection_warns_and_offers_no_file(page, admin):
    md, file_update = page.build_report(admin.user_id, None, "html")
    assert md == "" and file_update["visible"] is False


def test_report_states_the_vendor_gap_when_no_outcomes_exist(page, ready, admin, tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr("dealwise.config.download_dir", lambda: tmp_path)
    _, prop = ready
    md, _ = page.build_report(admin.user_id, prop.id, "html")
    assert "No outcomes have been recorded" in md


def test_report_for_another_users_proposal_shows_nothing(page, svc_for, intel, bob, carol,
                                                          add_doc, tmp_path, monkeypatch):
    monkeypatch.setattr("dealwise.config.download_dir", lambda: tmp_path)
    prop = add_doc(svc_for(bob), PROPOSAL_PAGES, title="Bob secret proposal", role=ROLE_PROPOSAL,
                   visibility="private", start_date="2026-01-01")
    intel(bob)[0].ingest(prop.id)
    intel(bob)[1].run(prop.id)
    md, file_update = page.build_report(carol.user_id, prop.id, "html")
    assert md == "" and file_update["visible"] is False
