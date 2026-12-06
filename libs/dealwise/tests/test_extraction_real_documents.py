"""Regression tests for bugs found by running the rules over realistic contract documents.

Every case here comes from a formatting or drafting pattern that appears in real contracts
and that the rules got WRONG before. Clean hand-written test strings did not catch any of
them, because real documents wrap lines mid-phrase, state several dates and amounts in one
clause, and start sentences with the keyword the pattern was looking for.
"""

import pytest
from dealwise.intelligence.evidence import Page
from dealwise.intelligence.extract_rules import (
    auto_renewal, contract_value, effective_date, expiry_date, jurisdiction,
    liability_limitation, notice_period_days, payment_terms,
)  # fmt: skip


def page(text, n=1):
    return [Page(n, n, f"p. {n}", text)]


def one(cands):
    return cands[0].value if cands else None


# ── the execution date is not the commencement date ────────────────────────────
@pytest.mark.parametrize("text,want", [
    # the preamble date comes FIRST in the document; the real start date comes later
    ('This Agreement is entered into on April 17, 2023 by and between A and B.\n'
     '1.1 This Agreement shall commence on May 1, 2023 (the "Effective Date").', "2023-05-01"),
    ('THIS AGREEMENT is dated 12 March 2024 and is made BETWEEN A and B.\n'
     'A.1 This Agreement shall take effect on 1 June 2024 (the "Commencement Date").', "2024-06-01"),
    ('made as of August 5, 2024, by and between A and B.\n'
     '1.1 The term shall begin on September 1, 2024 (the "Start Date").', "2024-09-01"),
    ('This Contract is made on the 14th day of October 2024 between A and B.\n'
     '1.1 This Contract takes effect on 1 November 2024 and expires on 31 October 2027.', "2024-11-01"),
])
def test_effective_date_prefers_commencement_over_execution(text, want):
    assert one(effective_date(page(text))) == want


def test_effective_date_falls_back_to_execution_when_there_is_no_commencement_clause():
    assert one(effective_date(page("This Agreement is entered into on April 17, 2023."))) == "2023-04-17"


# ── a clause can wrap across a line break ──────────────────────────────────────
def test_jurisdiction_is_found_when_the_place_wraps_across_lines():
    # exactly how PyMuPDF returns a justified paragraph
    text = ("5.1 This Agreement shall be governed by the laws of the State of Minnesota and the "
            "courts of Hennepin\nCounty, Minnesota shall have exclusive jurisdiction.")
    assert "Hennepin" in str(one(jurisdiction(page(text))))


def test_contract_value_is_found_when_the_amount_wraps_across_lines():
    text = ("2.1 The aggregate charges payable under this Agreement shall not exceed Four\n"
            "Hundred and Eighty Thousand United States Dollars (USD 480,000.00), exclusive of tax.")
    assert one(contract_value(page(text))) == {"amount": "480,000.00", "currency": "USD"}


# ── jurisdiction phrasings that occur in real drafting ─────────────────────────
@pytest.mark.parametrize("text,want", [
    # the word "jurisdiction" comes LAST, and the place carries a comma
    ("the federal and state courts located in the Borough of Manhattan, City of New York shall "
     "have exclusive jurisdiction to settle any dispute.", "New York"),
    # sentence starts with the keyword: the pattern used to be case-sensitive
    ("6.1 This Lease shall be governed by the laws of Oregon. Venue shall be in Multnomah "
     "County, Oregon.", "Multnomah"),
    # "courts at X" is standard Indian and Commonwealth drafting
    ("The courts at Bengaluru shall have exclusive jurisdiction over any dispute hereunder.",
     "Bengaluru"),
])
def test_jurisdiction_phrasings(text, want):
    assert want in str(one(jurisdiction(page(text))))


# ── termination notice vs non-renewal notice ───────────────────────────────────
def test_notice_period_prefers_termination_over_non_renewal():
    """A contract usually states both; the field means the notice needed to TERMINATE."""
    text = ("Section 1.2 The subscription will renew automatically for additional one year terms "
            "unless Subscriber provides written notice of cancellation at least forty five (45) "
            "days prior to the end of the then current subscription term.\n"
            "Section 3.1 Either party may terminate this Agreement for convenience upon ninety "
            "(90) days written notice to the other party.")
    assert one(notice_period_days(page(text))) == 90


def test_pure_non_renewal_notice_is_not_treated_as_a_termination_notice():
    text = ("1.2 This Agreement shall automatically renew unless either Party serves written "
            "notice of its intention not to renew no later than ninety (90) days before the end "
            "of the then-current term.")
    assert one(notice_period_days(page(text))) is None


def test_notice_period_in_months_and_weeks():
    assert one(notice_period_days(page(
        "D.1 Either party may terminate this Agreement for convenience by giving the other party "
        "not less than three (3) months' prior written notice."))) == 90
    assert one(notice_period_days(page(
        "Either party may terminate this Agreement by serving eight (8) weeks' prior written "
        "notice upon the other party."))) == 56


# ── a rate is not the contract value ───────────────────────────────────────────
def test_total_wins_over_an_annual_rate_in_the_same_sentence():
    text = ("B.1 The Client shall pay the Contractor an annual charge of GBP 185,000 per annum, "
            "giving a total of GBP 555,000 over the initial period, exclusive of VAT.")
    assert one(contract_value(page(text))) == {"amount": "555,000", "currency": "GBP"}


def test_per_annum_figure_is_not_taken_as_the_contract_value():
    text = ("2.1 The Licensee shall pay licence fees of SGD 96,000 per annum, amounting to a "
            "total of SGD 288,000 over the initial term.")
    assert one(contract_value(page(text))) == {"amount": "288,000", "currency": "SGD"}


# ── payment terms wording that real invoicing clauses use ──────────────────────
@pytest.mark.parametrize("text,day", [
    ("Customer shall pay each correctly rendered and undisputed invoice within thirty (30) days "
     "of the date of receipt of that invoice.", "thirty"),
    ("Customer shall pay each correctly rendered invoice within thirty (30) days of receipt, in "
     "accordance with Section 2.2 of the Master Services Agreement.", "thirty"),
    ("All invoices are due and payable net sixty (60) days from the invoice date.", "sixty"),
])
def test_payment_terms_phrasings(text, day):
    assert day in str(one(payment_terms(page(text))))


# ── renewal and liability phrasings ────────────────────────────────────────────
def test_rolling_renewal_counts_as_automatic_renewal():
    text = ("A.2 Following the initial period this Agreement shall continue automatically on a "
            "rolling annual basis unless either party gives six (6) months' notice.")
    assert one(auto_renewal(page(text))) is True


def test_explicit_no_automatic_renewal_is_recorded_as_false():
    text = ("1.2 This Contract does not renew automatically. Any further term must be agreed in "
            "writing.")
    assert one(auto_renewal(page(text))) is False


def test_liability_cap_with_words_between_liability_and_the_cap():
    text = ("E.1 Save in respect of death or personal injury, the total liability of either party "
            "shall not exceed the charges paid in the preceding twelve months.")
    assert one(liability_limitation(page(text))) is not None


# ── the design refuses to guess ambiguous dates ────────────────────────────────
@pytest.mark.parametrize("text", [
    "The engagement shall commence on 01/03/2025 and shall remain in force until 28/02/2027.",
    "This Agreement is effective as of 09/02/2025.",
])
def test_ambiguous_numeric_dates_are_never_guessed(text):
    """01/03/2025 is 1 March or 3 January depending on the convention: refusing is correct."""
    assert one(effective_date(page(text))) is None
    assert one(expiry_date(page(text))) is None


def test_expiry_from_shall_end_on_and_completion_wording():
    assert one(expiry_date(page("1.1 The term shall end on August 31, 2027."))) == "2027-08-31"
    assert one(expiry_date(page(
        "The services shall be completed no later than July 31, 2025."))) == "2025-07-31"
