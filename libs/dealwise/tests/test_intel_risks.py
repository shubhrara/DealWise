"""Risk screening: every flag is explained, and 'present' flags always carry source evidence."""

import pytest
from dealwise.intelligence.evidence import Page, normalize
from dealwise.intelligence.risks import screen

from ._samples import SAMPLE_PAGES


def pages(*texts):
    return [Page(i, i, f"p. {i}", t) for i, t in enumerate(texts, start=1)]


def ids(hits):
    return {h.rule_id for h in hits}


def test_balanced_contract_has_no_high_severity_flags_and_only_the_expected_ones():
    hits = screen(pages(*SAMPLE_PAGES))
    assert not [h for h in hits if h.severity == "high"]
    # auto-renewal is worth knowing about; a 90-day notice is NOT "long" (threshold is > 90); nothing is missing
    assert ids(hits) == {"R-AUTO-RENEW"}


def test_present_flags_always_have_excerpt_page_and_explanation_and_missing_flags_never_do():
    t = ("The Agreement shall automatically renew unless either party gives one hundred twenty (120) days' written notice of "
         "non-renewal. Vendor may terminate this Agreement at any time without cause. Vendor may increase the fees at any time. "
         "Customer shall indemnify Vendor against any and all claims. Vendor shall use reasonable efforts to respond. "
         "Liability shall be unlimited.")
    hits = screen(pages(t))
    assert {"R-AUTO-RENEW", "R-LONG-NOTICE", "R-ONE-SIDED-TERMINATION", "R-UNILATERAL-PRICE-CHANGE",
            "R-INDEMNITY-BROAD", "R-AMBIGUOUS-LANGUAGE", "R-UNLIMITED-LIABILITY"} <= ids(hits)
    for h in hits:
        assert h.explanation and h.severity in ("high", "medium", "low")
        if h.kind == "present":
            assert h.excerpt and h.page_number == 1 and normalize(h.excerpt).rstrip("….") in normalize(t), h.rule_id
        else:
            assert h.excerpt is None and "Confirm in the source document" in h.explanation


@pytest.mark.parametrize("days,severity", [("ninety (90)", None), ("one hundred twenty (120)", "medium"), ("two hundred (200)", "high")])
def test_notice_period_thresholds(days, severity):
    hit = [h for h in screen(pages(f"Either party may terminate on {days} days written notice.")) if h.rule_id == "R-LONG-NOTICE"]
    assert (hit[0].severity if hit else None) == severity


def test_mutual_termination_is_not_flagged_but_one_sided_is():
    mutual = screen(pages("Either party may terminate this Agreement for convenience on notice."))
    one = screen(pages("Supplier may terminate this Agreement for convenience at any time."))
    assert "R-ONE-SIDED-TERMINATION" not in ids(mutual) and "R-ONE-SIDED-TERMINATION" in ids(one)


def test_capped_liability_is_not_flagged_and_absence_of_a_cap_is_reported_as_missing():
    capped = screen(pages("In no event shall either party's aggregate liability exceed the fees paid."))
    assert "R-NO-LIABILITY-CAP" not in ids(capped) and "R-UNLIMITED-LIABILITY" not in ids(capped)
    none = [h for h in screen(pages("The supplier provides services.")) if h.rule_id == "R-NO-LIABILITY-CAP"]
    assert none and none[0].kind == "missing" and "scanned" in none[0].explanation


def test_mutual_indemnity_is_not_flagged_one_way_only_is_low():
    mutual = screen(pages("Each party shall indemnify the other against third-party claims."))
    one_way = screen(pages("Customer shall indemnify Vendor against third-party claims."))
    assert not ({"R-INDEMNITY-ONE-WAY", "R-INDEMNITY-BROAD"} & ids(mutual))
    assert [h.severity for h in one_way if h.rule_id == "R-INDEMNITY-ONE-WAY"] == ["low"]


def test_ambiguity_flags_are_capped_and_distinct():
    t = "Reasonable efforts. Reasonable efforts again. From time to time. At its discretion. Sole discretion. Best efforts."
    amb = [h for h in screen(pages(t)) if h.rule_id == "R-AMBIGUOUS-LANGUAGE"]
    assert len(amb) == 3 and len({h.title for h in amb}) == 3


def test_empty_document_yields_only_missing_flags_and_never_crashes():
    hits = screen([])
    assert hits and all(h.kind == "missing" for h in hits)


def test_risks_are_stored_ordered_by_severity_and_replaced_on_rerun(svc_for, intel, admin, add_doc):
    t = ("SERVICES AGREEMENT\n\nLiability shall be unlimited. Vendor shall use reasonable efforts. The agreement shall automatically renew.")
    c = add_doc(svc_for(admin), [t])
    ing, ext, _ = intel(admin)
    ing.ingest(c.id)
    ext.run(c.id)
    first = ext.list_risks(c.id)
    assert first[0].severity == "high" and first[0].rule_id == "R-UNLIMITED-LIABILITY"
    ext.run(c.id)
    assert len(ext.list_risks(c.id)) == len(first)  # replaced, not accumulated
