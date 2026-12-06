"""Phase 5: evidence-gated recommendations and the deal report.

The guarantee under test: a recommendation appears only when evidence supports it, it always
carries that evidence, and anything that could not be assessed is reported as a gap rather
than passed over in silence.
"""

import types
from pathlib import Path

import pytest
from dealwise.constants import MIN_OUTCOME_SAMPLE, ROLE_PROPOSAL
from dealwise.intelligence import recommendations as rec_mod
from dealwise.intelligence.comparison import ReferenceContract, build_report
from dealwise.services import ValidationError
from dealwise.services.outcomes import OutcomeService
from dealwise.services.report import ReportService

from ._samples import SAMPLE_PAGES
from .test_evaluation import PROPOSAL_PAGES


# ---------------------------------------------------------------- unit-level gating ----------
def _fv(value, disp, locator="p. 1", excerpt="x" * 30):
    f = types.SimpleNamespace()
    f.value, f.display_value, f.locator, f.excerpt = value, disp, locator, excerpt
    f.review_status, f.corrected_value, f.is_fact = "unreviewed", None, True
    return f


def _report_with(proposal, reference):
    return build_report("p", "Prop", proposal, [ReferenceContract("r", "Ref", "V")],
                        {"r": reference})


def _risk(rule_id, kind="present", excerpt="quoted text from the contract", severity="high"):
    return types.SimpleNamespace(rule_id=rule_id, title=f"Title for {rule_id}", kind=kind,
                                 severity=severity, explanation="Because of the clause.",
                                 locator="p. 2", excerpt=excerpt)


def _perf(n=0, **kw):
    """A stand-in VendorPerformance with the parts the engine reads."""
    from dealwise.services.outcomes import Rate, VendorPerformance
    base = dict(vendor_id="v", vendor_name="Acme", contracts_visible=max(n, 1),
                outcomes_recorded=n, on_time=Rate(n, n), in_budget=Rate(n, n),
                would_use_again=Rate(n, n), quality_ratings=[4] * n, spend_by_currency={},
                issues_by_category={}, issues_by_severity={}, terminated_early=0)
    base.update(kw)
    return VendorPerformance(**base)


def test_an_unfavourable_verdict_produces_a_recommendation_with_its_evidence():
    report = _report_with(
        {"notice_period_days": _fv(120, "120 days"),
         "termination_clauses": _fv("Either party may terminate.", "Either party may terminate.")},
        {"notice_period_days": _fv(60, "60 days"),
         "termination_clauses": _fv("Either party may terminate.", "Either party may terminate.")})
    out = rec_mod.build(report, risks=[], performance=None)
    rec = next(r for r in out.recommendations if "notice" in r.headline.lower())
    assert rec.priority == "medium" and rec.evidence
    assert "comparison" in rec.sources and "120 days" in rec.evidence[0].description


def test_a_term_with_no_verdict_never_becomes_a_recommendation():
    """Free text is shown side by side and judged by a human, not turned into advice."""
    report = _report_with({"governing_law": _fv("Delaware", "Delaware")},
                          {"governing_law": _fv("New York", "New York")})
    out = rec_mod.build(report, risks=[], performance=None)
    assert not any("governing" in r.headline.lower() for r in out.recommendations)
    assert any("without a verdict" in g.topic for g in out.gaps)


def test_a_favourable_verdict_produces_no_negotiation_ask():
    report = _report_with({"notice_period_days": _fv(30, "30 days")},
                          {"notice_period_days": _fv(90, "90 days")})
    out = rec_mod.build(report, risks=[], performance=None)
    assert not any(r.kind == rec_mod.KIND_NEGOTIATE for r in out.recommendations)


def test_a_risk_recommendation_quotes_the_clause_it_read():
    report = _report_with({}, {})
    out = rec_mod.build(report, risks=[_risk("R-UNLIMITED-LIABILITY")], performance=None)
    rec = next(r for r in out.recommendations if "liability cap" in r.headline.lower())
    assert rec.priority == "high" and rec.evidence[0].excerpt


def test_a_present_risk_with_no_excerpt_is_refused():
    """A finding that claims the document says something must be able to quote it."""
    report = _report_with({}, {})
    out = rec_mod.build(report, risks=[_risk("R-UNLIMITED-LIABILITY", excerpt=None)],
                        performance=None)
    assert not any("liability cap" in r.headline.lower() for r in out.recommendations)


def test_a_missing_clause_risk_needs_no_excerpt():
    report = _report_with({}, {})
    out = rec_mod.build(report, risks=[_risk("R-NO-LIABILITY-CAP", kind="missing", excerpt=None)],
                        performance=None)
    assert any("liability cap" in r.headline.lower() for r in out.recommendations)


def test_an_unmapped_risk_rule_produces_no_recommendation():
    report = _report_with({}, {})
    out = rec_mod.build(report, risks=[_risk("R-SOMETHING-WE-DO-NOT-ADVISE-ON")], performance=None)
    assert out.recommendations == []


# ---------------------------------------------------------------- outcome gating -------------
def test_no_outcomes_means_no_vendor_recommendation_only_a_gap():
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=_perf(0))
    assert not any("outcomes" in r.sources for r in out.recommendations)
    gap = next(g for g in out.gaps if g.topic == "Vendor track record")
    assert "never infers" in gap.reason


def test_a_sample_below_the_minimum_is_a_gap_not_a_warning():
    from dealwise.services.outcomes import Rate
    perf = _perf(1, would_use_again=Rate(0, 1), on_time=Rate(0, 1))  # 0% but n=1
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=perf)
    assert not any("outcomes" in r.sources for r in out.recommendations)
    gap = next(g for g in out.gaps if g.topic == "Vendor track record")
    assert str(MIN_OUTCOME_SAMPLE) in gap.reason


def test_a_poor_record_at_or_above_the_minimum_produces_a_cited_recommendation():
    from dealwise.services.outcomes import Rate
    perf = _perf(4, would_use_again=Rate(1, 4), on_time=Rate(1, 4), in_budget=Rate(1, 4))
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=perf)
    rec = next(r for r in out.recommendations if "relationship" in r.headline.lower())
    assert rec.evidence[0].sample_size == 4 and "n=4" in rec.evidence[0].cite()


def test_outcome_recommendations_are_phrased_as_correlation_not_cause():
    from dealwise.services.outcomes import Rate
    perf = _perf(4, on_time=Rate(1, 4), would_use_again=Rate(4, 4), in_budget=Rate(4, 4))
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=perf)
    rec = next(r for r in out.recommendations if "delivery" in r.headline.lower())
    assert "correlated" in rec.detail and "not a cause" in rec.detail


def test_a_good_record_produces_no_warning():
    perf = _perf(5)  # everything 5 of 5
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=perf)
    assert not any("outcomes" in r.sources for r in out.recommendations)


def test_early_termination_and_high_severity_issues_are_raised():
    perf = _perf(4, terminated_early=2, issues_by_severity={"high": 3},
                 issues_by_category={"delivery": 3})
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=perf)
    heads = " ".join(r.headline for r in out.recommendations).lower()
    assert "ended early" in heads and "issues recorded" in heads


def test_no_vendor_at_all_is_reported_as_a_gap():
    out = rec_mod.build(_report_with({}, {}), risks=[], performance=None)
    assert any("no vendor on record" in g.reason for g in out.gaps)


def test_every_recommendation_carries_at_least_one_evidence_reference():
    from dealwise.services.outcomes import Rate
    perf = _perf(4, would_use_again=Rate(0, 4), on_time=Rate(0, 4), in_budget=Rate(0, 4),
                 terminated_early=1, issues_by_severity={"high": 1},
                 issues_by_category={"quality": 1})
    report = _report_with({"notice_period_days": _fv(120, "120 days")},
                          {"notice_period_days": _fv(60, "60 days")})
    out = rec_mod.build(report, risks=[_risk("R-UNLIMITED-LIABILITY")], performance=perf)
    assert len(out.recommendations) >= 5
    for r in out.recommendations:
        assert r.evidence, f"{r.headline} has no evidence"
        assert all(ev.cite() for ev in r.evidence)


def test_recommendations_are_ordered_by_priority():
    from dealwise.services.outcomes import Rate
    perf = _perf(4, would_use_again=Rate(0, 4), on_time=Rate(4, 4), in_budget=Rate(4, 4))
    out = rec_mod.build(_report_with({}, {}), risks=[_risk("R-AUTO-RENEW")], performance=perf)
    priorities = [r.priority for r in out.by_priority()]
    assert priorities == sorted(priorities, key=lambda p: rec_mod._ORDER[p])


def test_no_references_is_reported_as_a_gap():
    report = build_report("p", "Prop", {}, [], {})
    out = rec_mod.build(report, risks=[], performance=None)
    assert any("Comparison with past agreements" == g.topic for g in out.gaps)


# ---------------------------------------------------------------- the report ------------------
@pytest.fixture()
def evaluated(svc_for, intel, admin, add_doc, engine, root):
    hist = add_doc(svc_for(admin), SAMPLE_PAGES, title="Historical MSA",
                   vendor="Northwind Cloud Ltd", category="Cloud", contract_value="240000",
                   currency="USD", start_date="2024-03-01", end_date="2027-02-28")
    prop = add_doc(svc_for(admin), PROPOSAL_PAGES, title="Northwind renewal",
                   vendor="Northwind Cloud Ltd", category="Cloud", contract_value="300000",
                   currency="USD", role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    for c in (hist, prop):
        ing.ingest(c.id)
        ext.run(c.id)
    return hist, prop, ReportService(engine, admin, root)


def test_report_builds_and_names_its_sources(evaluated):
    _, prop, svc = evaluated
    r = svc.build(prop.id)
    assert r.proposal_title == "Northwind renewal" and r.vendor_name == "Northwind Cloud Ltd"
    assert r.comparison.references and r.fields
    for rec in r.recommendations.recommendations:
        assert rec.evidence


def test_report_refuses_a_contract_that_is_not_a_proposal(evaluated):
    hist, _, svc = evaluated
    with pytest.raises(ValidationError, match="proposal"):
        svc.build(hist.id)


def test_markdown_report_has_the_sections_a_reader_needs(evaluated):
    _, prop, svc = evaluated
    md = svc.to_markdown(svc.build(prop.id))
    for heading in ("# Deal evaluation", "## Recommendations", "## What could not be assessed",
                    "## Vendor track record", "## Comparison with past agreements",
                    "## Risks found", "## Terms extracted"):
        assert heading in md
    assert "not legal advice" in md
    assert "never reduced to a single score" in md


def test_markdown_states_the_vendor_gap_when_no_outcomes_exist(evaluated):
    _, prop, svc = evaluated
    md = svc.to_markdown(svc.build(prop.id))
    assert "No outcomes have been recorded" in md


def test_report_uses_recorded_outcomes_once_they_exist(evaluated, svc_for, admin, add, engine):
    """Phase 4 feeds Phase 5: a poor record becomes a cited recommendation."""
    _, prop, svc = evaluated
    outcomes = OutcomeService(engine, admin)
    for i in range(3):
        c = add(svc_for(admin), f"Past deal {i}", "Northwind Cloud Ltd",
                start_date=f"202{i}-01-01", end_date=f"202{i}-12-31")
        outcomes.record(c.id, delivered_on_time=False, would_use_again=False, quality_rating=2)
    r = svc.build(prop.id)
    outcome_recs = [x for x in r.recommendations.recommendations if "outcomes" in x.sources]
    assert outcome_recs, "a recorded track record should produce recommendations"
    assert all(e.sample_size for x in outcome_recs for e in x.evidence)
    md = svc.to_markdown(r)
    assert "Would use again" in md and "correlated" in md


def test_html_report_is_self_contained(evaluated):
    _, prop, svc = evaluated
    page = svc.to_html(svc.build(prop.id))
    assert page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>")
    assert "<script" not in page.lower()          # no scripts
    assert "http://" not in page and "https://" not in page  # no external requests


def test_html_escapes_contract_text(evaluated, svc_for, intel, admin, add_doc, engine, root):
    """Document text must never be able to inject markup into the report."""
    nasty = add_doc(svc_for(admin),
                    ["<script>alert('x')</script> This Agreement is effective as of "
                     "January 1, 2026 and expires on December 31, 2028. This Agreement shall be "
                     "governed by the laws of <img onerror=alert(1)> Confusion."],
                    title="Nasty proposal", vendor="Northwind Cloud Ltd",
                    role=ROLE_PROPOSAL, start_date="2026-01-01")
    ing, ext, _ = intel(admin)
    ing.ingest(nasty.id)
    ext.run(nasty.id)
    svc = ReportService(engine, admin, root)
    page = svc.to_html(svc.build(nasty.id))
    assert "<script>alert" not in page and "<img onerror" not in page
    assert "&lt;script&gt;" in page or "&lt;img" in page  # the text is shown, escaped


@pytest.mark.parametrize("fmt", ["md", "html"])
def test_export_writes_a_file(evaluated, tmp_path, fmt):
    _, prop, svc = evaluated
    path = svc.export(prop.id, fmt, tmp_path / "out")
    assert path.exists() and path.suffix == f".{fmt}"
    assert "Northwind renewal" in path.read_text(encoding="utf-8")


def test_export_refuses_an_unknown_format(evaluated, tmp_path):
    _, prop, svc = evaluated
    with pytest.raises(ValidationError, match="md"):
        svc.export(prop.id, "pdf", tmp_path)


def test_a_stranger_cannot_build_a_report(evaluated, svc_for, intel, bob, carol, add_doc,
                                           engine, root):
    from dealwise.services import NotFound
    secret = add_doc(svc_for(bob), PROPOSAL_PAGES, title="Bob proposal", role=ROLE_PROPOSAL,
                     visibility="private", start_date="2026-01-01")
    intel(bob)[0].ingest(secret.id)
    intel(bob)[1].run(secret.id)
    with pytest.raises(NotFound):
        ReportService(engine, carol, root).build(secret.id)
