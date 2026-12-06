"""Phase 3: proposal evaluation — retrieval, per-category comparison, evidence and isolation."""

import pytest
from dealwise.constants import ROLE_PROPOSAL
from dealwise.intelligence.comparison import (
    CATEGORIES, Side, build_report, compare_field,
)  # fmt: skip
from dealwise.services import NotFound, ValidationError
from dealwise.services.evaluation import EvaluationService

from ._samples import CANARY, SAMPLE_PAGES

# A proposal that differs from SAMPLE_PAGES in ways the comparison must notice.
PROPOSAL_PAGES = [
    """MASTER SERVICES AGREEMENT (PROPOSAL)

This Master Services Agreement is entered into on January 1, 2026 by and between Acme Holdings Inc. and Northwind Cloud Ltd.

1. Term. This Agreement is effective as of January 1, 2026 and shall expire on December 31, 2028. The Agreement shall automatically renew for successive one-year terms unless either party gives sixty (60) days' written notice of non-renewal.

2. Fees and Payment. The total fees under this Agreement shall not exceed USD 300,000.00. Invoices are payable within forty-five (45) days of receipt of invoice.""",
    """3. Termination. Either party may terminate this Agreement for convenience upon ninety (90) days prior written notice, or for cause upon material breach that remains uncured.

4. Limitation of Liability. In no event shall either party's aggregate liability exceed the fees paid in the preceding six months.

6. Governing Law. This Agreement shall be governed by the laws of the State of Delaware, without regard to conflict of laws.""",
]


@pytest.fixture()
def evaluation(engine, root):
    def make(user):
        return EvaluationService(engine, user, root)

    return make


@pytest.fixture()
def pair(svc_for, intel, admin, add_doc, evaluation):
    """A historical contract and a proposal, both ingested and analysed."""
    hist = add_doc(svc_for(admin), SAMPLE_PAGES, title="Historical MSA", vendor="Northwind Cloud Ltd",
                   category="Cloud", contract_value="240000", currency="USD", start_date="2024-03-01",
                   end_date="2027-02-28")
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Northwind Renewal Proposal",
                   vendor="Northwind Cloud Ltd", category="Cloud", contract_value="300000",
                   currency="USD", role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    for c in (hist, prop):
        ing.ingest(c.id)
        ext.run(c.id)
    return hist, prop, evaluation(admin)


# ---------------------------------------------------------------- retrieval -------------------
def test_references_are_historical_only(pair, svc_for, admin, add_doc):
    hist, prop, ev = pair
    other_proposal = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Another proposal",
                             vendor="Northwind Cloud Ltd", role=ROLE_PROPOSAL, start_date="2026-01-01")
    found = {c.contract.id for c in ev.find_references(prop.id)}
    assert hist.id in found
    assert other_proposal.id not in found  # [R4] proposals are never references


def test_references_exclude_the_proposal_itself(pair):
    _, prop, ev = pair
    assert prop.id not in {c.contract.id for c in ev.find_references(prop.id)}


def test_references_are_ranked_with_reasons(pair):
    hist, prop, ev = pair
    refs = ev.find_references(prop.id)
    top = refs[0]
    assert top.contract.id == hist.id and top.score > 0
    assert any("same vendor" in r for r in top.reasons)


def test_references_never_include_a_contract_the_caller_cannot_see(svc_for, intel, admin, bob,
                                                                   carol, add_doc, evaluation):
    # admin makes the vendor visible to everyone through an org-wide contract
    shared = add_doc(svc_for(admin), SAMPLE_PAGES, title="Org-wide MSA", vendor="Shared Vendor",
                     start_date="2024-01-01")
    secret = add_doc(svc_for(bob), [f"SECRET AGREEMENT {CANARY}"], title="Bob secret",
                     vendor="Shared Vendor", visibility="private", start_date="2024-01-01")
    prop = add_doc(svc_for(carol), PROPOSAL_PAGES, title="Carol proposal", vendor="Shared Vendor",
                   role=ROLE_PROPOSAL, start_date="2026-01-01")
    intel(bob)[0].ingest(secret.id)
    intel(carol)[0].ingest(prop.id)
    found = {c.contract.id for c in evaluation(carol).find_references(prop.id)}
    assert shared.id in found       # the org-wide one is a valid reference
    assert secret.id not in found   # Bob's private one is not


def test_amendments_are_not_used_as_references(pair, svc_for, admin, add):
    hist, prop, ev = pair
    amd = add(svc_for(admin), "Amendment 1", "Northwind Cloud Ltd", relation_type="amendment",
              parent_contract_id=hist.id, signed_date="2025-01-01")
    assert amd.id not in {c.contract.id for c in ev.find_references(prop.id)}


# ---------------------------------------------------------------- evaluation ------------------
def test_only_a_proposal_can_be_evaluated(pair):
    hist, _, ev = pair
    with pytest.raises(ValidationError, match="proposal"):
        ev.evaluate(hist.id)


def test_unanalysed_proposal_is_refused(svc_for, intel, admin, add_doc, evaluation):
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Fresh", role=ROLE_PROPOSAL,
                   start_date="2026-01-01")
    intel(admin)[0].ingest(prop.id)  # ingested but never analysed
    with pytest.raises(ValidationError, match="Analyse"):
        evaluation(admin).evaluate(prop.id)


def test_stranger_cannot_evaluate_someone_elses_proposal(svc_for, intel, bob, carol, add_doc,
                                                         evaluation):
    prop = add_doc(svc_for(bob), PROPOSAL_PAGES, title="Bob proposal", role=ROLE_PROPOSAL,
                   visibility="private", start_date="2026-01-01")
    intel(bob)[0].ingest(prop.id)
    intel(bob)[1].run(prop.id)
    with pytest.raises(NotFound):
        evaluation(carol).evaluate(prop.id)


def test_report_has_every_category_and_names_its_references(pair):
    hist, prop, ev = pair
    report = ev.evaluate(prop.id)
    assert [c.key for c in report.categories] == [k for k, _, _ in CATEGORIES]
    assert [r.contract_id for r in report.references][0] == hist.id
    assert report.references[0].reasons  # why this contract was chosen


def test_value_difference_is_reported_with_percentage_and_evidence(pair):
    _, prop, ev = pair
    report = ev.evaluate(prop.id)
    term = next(t for c in report.categories for t in c.terms if t.field_key == "contract_value")
    assert term.verdict == "unfavourable"  # 300k proposal vs 240k reference
    assert "25.0% higher" in term.reason
    assert "scope" in term.caveat.lower()  # the scope assumption is stated


def test_notice_period_difference_is_reported(pair):
    _, prop, ev = pair
    report = ev.evaluate(prop.id)
    term = next(t for c in report.categories for t in c.terms if t.field_key == "notice_period_days")
    assert term.comparability == "direct"
    assert term.verdict == "unfavourable"  # 90 days proposal vs 60 reference: harder to exit
    assert "90" in term.reason and "60" in term.reason


def test_free_text_terms_get_no_verdict(pair):
    _, prop, ev = pair
    report = ev.evaluate(prop.id)
    gl = next(t for c in report.categories for t in c.terms if t.field_key == "governing_law")
    # Delaware vs New York: different free text => shown side by side, no verdict
    assert gl.verdict is None and gl.comparability == "caveat"
    assert gl.proposal.display != gl.reference.display


def test_every_verdict_carries_a_reason(pair):
    _, prop, ev = pair
    report = ev.evaluate(prop.id)
    for cat in report.categories:
        for t in cat.terms:
            if t.has_verdict:
                assert t.reason.strip(), f"{t.field_key} has a verdict with no reason"


def test_report_is_not_collapsed_into_one_score(pair):
    """[R3]: results are per category; there is no single overall score attribute."""
    _, prop, ev = pair
    report = ev.evaluate(prop.id)
    assert not hasattr(report, "score")
    assert not hasattr(report, "overall")
    counts = report.verdict_counts
    assert isinstance(counts, dict) and sum(counts.values()) >= 1


def test_evaluation_with_no_references_says_so(svc_for, intel, admin, add_doc, evaluation):
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Lonely proposal",
                   vendor="Nobody Else Ltd", role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    ing.ingest(prop.id)
    ext.run(prop.id)
    report = evaluation(admin).evaluate(prop.id)
    assert report.references == []
    assert any("No comparable historical contract" in n for n in report.notes)
    # every term is reported as not comparable, never guessed
    assert all(t.comparability == "none" for c in report.categories for t in c.terms)


def test_unanalysed_reference_is_reported_not_silently_skipped(svc_for, intel, admin, add_doc,
                                                               evaluation):
    hist = add_doc(svc_for(admin), SAMPLE_PAGES, title="Never analysed", vendor="Northwind Cloud Ltd",
                   start_date="2024-01-01")
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Prop", vendor="Northwind Cloud Ltd",
                   role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    ing.ingest(prop.id)
    ext.run(prop.id)
    report = evaluation(admin).evaluate(prop.id)
    assert any("not been analysed" in n for n in report.notes)
    assert hist.c.title in " ".join(report.notes)


# ---------------------------------------------------------------- comparison unit tests -------
def _side(value, disp, present=True, locator="p. 1"):
    return Side("c1", "T", value, disp, locator, "excerpt text", present)


def test_missing_on_either_side_is_never_guessed():
    for p, r in (((None, "", False), ({"amount": "1", "currency": "USD"}, "USD 1.00", True)),
                 (({"amount": "1", "currency": "USD"}, "USD 1.00", True), (None, "", False)),
                 ((None, "", False), (None, "", False))):
        t = compare_field("contract_value", "financial", _side(*p), _side(*r))
        assert t.comparability == "none" and t.verdict is None and t.caveat


def test_different_currencies_are_never_converted():
    t = compare_field("contract_value", "financial",
                      _side({"amount": "100000", "currency": "EUR"}, "EUR 100,000.00"),
                      _side({"amount": "100000", "currency": "USD"}, "USD 100,000.00"))
    assert t.comparability == "caveat" and t.verdict is None
    assert "does not convert" in t.caveat


def test_similar_values_are_neutral_not_favourable():
    t = compare_field("contract_value", "financial",
                      _side({"amount": "102000", "currency": "USD"}, "USD 102,000.00"),
                      _side({"amount": "100000", "currency": "USD"}, "USD 100,000.00"))
    assert t.verdict == "neutral" and "2.0%" in t.reason


def test_auto_renewal_verdict_explains_lock_in():
    t = compare_field("auto_renewal", "term", _side(True, "Yes"), _side(False, "No"))
    assert t.verdict == "unfavourable" and "lock-in" in t.reason
    t2 = compare_field("auto_renewal", "term", _side(False, "No"), _side(True, "Yes"))
    assert t2.verdict == "favourable"


def test_identical_text_is_the_only_text_verdict():
    same = compare_field("governing_law", "legal", _side("State of New York", "State of New York"),
                         _side("State of New York", "State of New York"))
    assert same.verdict == "neutral" and same.comparability == "direct"
    diff = compare_field("governing_law", "legal", _side("Delaware", "Delaware"),
                         _side("New York", "New York"))
    assert diff.verdict is None and diff.comparability == "caveat"


def test_verdicts_quote_the_evidence_locators():
    t = compare_field("notice_period_days", "termination",
                      Side("p1", "Proposal", 90, "90 days", "p. 2", "ninety (90) days", True),
                      Side("r1", "Reference", 60, "60 days", "p. 3", "sixty (60) days", True))
    assert "p. 2" in t.reason and "p. 3" in t.reason


def test_build_report_picks_the_first_reference_that_states_a_term():
    from dealwise.intelligence.comparison import ReferenceContract

    class FV:  # minimal FieldView stand-in
        def __init__(self, value, disp):
            self.value = value
            self.display_value = disp
            self.locator = "p. 1"
            self.excerpt = "x" * 20
            self.review_status = "unreviewed"
            self.corrected_value = None
            self.is_fact = True

    refs = [ReferenceContract("r1", "Ref one", "V"), ReferenceContract("r2", "Ref two", "V")]
    report = build_report("p1", "Prop", {"notice_period_days": FV(30, "30 days")}, refs,
                          {"r1": {}, "r2": {"notice_period_days": FV(60, "60 days")}})
    term = next(t for c in report.categories for t in c.terms if t.field_key == "notice_period_days")
    assert term.reference.contract_id == "r2"  # r1 had nothing to compare
    assert term.verdict == "favourable"
