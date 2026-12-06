"""Evidence-gated recommendations [Phase 5].

The single rule this module exists to enforce: **a recommendation is only produced when the
evidence for it exists, and it always carries that evidence.** There is no fallback that
guesses, no default advice, and no score. If the material is missing, nothing is said about
that point and the gap is reported instead, so a reader can tell "we checked and it is fine"
apart from "we could not check".

Three sources feed it, and each one is gated differently:

* **Comparison verdicts** (Phase 3) - used only where the comparison produced a verdict.
  A free-text clause with no verdict never becomes a recommendation.
* **Risk findings** (Phase 2) - used only where the rule actually fired on this document, and
  a 'present' finding must carry the excerpt it was read from.
* **Recorded outcomes** (Phase 4) - used only at or above ``MIN_OUTCOME_SAMPLE``. Below that
  the vendor is reported as not yet having a track record, never as a bad one.

Everything derived from outcomes is phrased as an observation about recorded history, never
as a cause: past delivery is a correlation with future delivery, not a mechanism.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from dealwise.constants import MIN_OUTCOME_SAMPLE

# What a recommendation asks the reader to do.
KIND_NEGOTIATE = "negotiate"     # a specific term is worse than the reference
KIND_CLARIFY = "clarify"         # something is missing or unclear in the document
KIND_CHECK = "check"             # a matter of record worth raising before signing
KINDS = (KIND_NEGOTIATE, KIND_CLARIFY, KIND_CHECK)

PRIORITIES = ("high", "medium", "low")
_ORDER = {p: i for i, p in enumerate(PRIORITIES)}

# Where a recommendation's evidence came from. Shown to the reader so the strength of the
# basis is never hidden behind confident wording.
SOURCE_LABEL = {
    "comparison": "comparison with a historical contract",
    "risk": "a rule that matched this document's own text",
    "outcomes": "outcomes recorded by your organisation",
}


@dataclass(frozen=True)
class EvidenceRef:
    """One pointer a reader can follow to check a recommendation for themselves."""

    source: str                   # comparison | risk | outcomes
    description: str
    contract_title: Optional[str] = None
    locator: Optional[str] = None  # 'p. 3' / 'section 2'
    excerpt: Optional[str] = None
    sample_size: Optional[int] = None  # for anything derived from recorded outcomes

    def cite(self) -> str:
        bits = []
        if self.contract_title and self.locator:
            bits.append(f"{self.contract_title}, {self.locator}")
        elif self.locator:
            bits.append(self.locator)
        elif self.contract_title:
            bits.append(self.contract_title)
        if self.sample_size is not None:
            bits.append(f"n={self.sample_size}")
        return f"{SOURCE_LABEL.get(self.source, self.source)}" + (f" ({'; '.join(bits)})" if bits else "")


@dataclass
class Recommendation:
    kind: str
    priority: str
    headline: str
    detail: str
    evidence: list[EvidenceRef] = field(default_factory=list)

    @property
    def sources(self) -> set[str]:
        return {e.source for e in self.evidence}


@dataclass
class Gap:
    """Something that could NOT be assessed, and why. The counterpart to a recommendation."""

    topic: str
    reason: str


@dataclass
class RecommendationSet:
    recommendations: list[Recommendation] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)

    def by_priority(self) -> list[Recommendation]:
        return sorted(self.recommendations, key=lambda r: (_ORDER[r.priority], r.headline))

    @property
    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.recommendations:
            out[r.priority] = out.get(r.priority, 0) + 1
        return out


# ---------------------------------------------------------------- comparison-driven ----------
# Only verdicts carry enough information to ask for a change. The second element is how
# urgent the ask is when the proposal comes out worse on that term.
_FROM_VERDICT = {
    "contract_value": ("high", "Negotiate the price",
                       "The proposal costs more than the comparable agreement on the basis shown."),
    "notice_period_days": ("medium", "Negotiate the termination notice period",
                           "A longer notice period makes the agreement harder to exit."),
    "auto_renewal": ("medium", "Negotiate the automatic renewal",
                     "Automatic renewal creates lock-in unless notice is given in time."),
}

# Risk findings worth acting on, with what to ask for. A rule that is not listed here produces
# no recommendation: it is reported as a risk, which is a different claim.
_FROM_RISK = {
    "R-UNLIMITED-LIABILITY": ("high", KIND_NEGOTIATE, "Ask for a liability cap",
                              "The document does not limit liability, so exposure is open-ended."),
    "R-NO-LIABILITY-CAP": ("high", KIND_CLARIFY, "Ask for a liability cap",
                           "No limitation of liability clause was found."),
    "R-INDEMNITY-BROAD": ("high", KIND_NEGOTIATE, "Narrow the indemnity",
                          "The indemnity as drafted is broad."),
    "R-INDEMNITY-ONE-WAY": ("medium", KIND_NEGOTIATE, "Ask for a mutual indemnity",
                            "The indemnity appears to run in one direction only."),
    "R-UNILATERAL-PRICE-CHANGE": ("high", KIND_NEGOTIATE, "Cap or remove the unilateral price change",
                                  "One party can change the price without the other's agreement."),
    "R-ONE-SIDED-TERMINATION": ("medium", KIND_NEGOTIATE, "Ask for a mutual termination right",
                                "Only one party appears able to terminate."),
    "R-NO-TERMINATION": ("high", KIND_CLARIFY, "Ask for a termination clause",
                         "No termination clause was found."),
    "R-NO-GOVERNING-LAW": ("medium", KIND_CLARIFY, "Ask for a governing law clause",
                           "No governing law was found, so the applicable law is unclear."),
    "R-NO-CONFIDENTIALITY": ("medium", KIND_CLARIFY, "Ask for a confidentiality clause",
                             "No confidentiality clause was found."),
    "R-NO-TERM": ("high", KIND_CLARIFY, "Ask for a defined term",
                  "No start or end date was found, so the duration is unclear."),
    "R-PAYMENT-UNCLEAR": ("medium", KIND_CLARIFY, "Pin down the payment terms",
                          "Payment terms could not be identified in the document."),
    "R-AMBIGUOUS-LANGUAGE": ("low", KIND_CLARIFY, "Tighten vague wording",
                             "Wording was found that leaves obligations open to interpretation."),
    "R-LONG-NOTICE": ("medium", KIND_NEGOTIATE, "Shorten the notice period",
                      "The notice period required is long."),
    "R-AUTO-RENEW": ("low", KIND_CHECK, "Diarise the renewal notice deadline",
                     "The agreement renews automatically, so the notice date matters."),
}


def _from_comparison(report) -> list[Recommendation]:
    out = []
    for cat in report.categories:
        for t in cat.terms:
            if t.verdict != "unfavourable" or t.field_key not in _FROM_VERDICT:
                continue
            priority, headline, detail = _FROM_VERDICT[t.field_key]
            ev = [EvidenceRef("comparison",
                              f"{t.label}: proposal {t.proposal.display or 'not stated'} "
                              f"against {t.reference.display or 'not stated'}",
                              t.reference.title or None, t.proposal.locator,
                              t.proposal.excerpt)]
            out.append(Recommendation(
                KIND_NEGOTIATE, priority, headline,
                f"{detail} {t.reason}".strip() + (f" Caveat: {t.caveat}" if t.caveat else ""),
                ev))
    return out


def _from_risks(risks, proposal_title: str) -> list[Recommendation]:
    out = []
    for r in risks or []:
        spec = _FROM_RISK.get(r.rule_id)
        if spec is None:
            continue
        # A 'present' finding claims the document says something, so it must quote it.
        if r.kind == "present" and not r.excerpt:
            continue
        priority, kind, headline, detail = spec
        out.append(Recommendation(
            kind, priority, headline,
            f"{detail} {r.explanation}".strip(),
            [EvidenceRef("risk", r.title, proposal_title, r.locator, r.excerpt)]))
    return out


def _from_outcomes(perf) -> tuple[list[Recommendation], list[Gap]]:
    """Recorded history with this vendor. Gated on sample size, phrased as correlation."""
    if perf is None:
        return [], [Gap("Vendor track record",
                        "The proposal has no vendor on record, so past outcomes could not be looked up.")]
    if perf.outcomes_recorded == 0:
        return [], [Gap("Vendor track record",
                        f"No outcomes have been recorded for {perf.vendor_name}, so this "
                        "proposal was assessed on its wording alone. DealWise never infers "
                        "how a vendor performed from contract text.")]
    if not perf.has_enough_data:
        return [], [Gap("Vendor track record",
                        f"Only {perf.outcomes_recorded} outcome(s) are recorded for "
                        f"{perf.vendor_name}; at least {MIN_OUTCOME_SAMPLE} are needed before "
                        "DealWise will state a rate. Recorded history is shown but not used to "
                        "make a recommendation.")]

    recs, gaps = [], []
    n = perf.outcomes_recorded

    def ev(desc):
        return [EvidenceRef("outcomes", desc, sample_size=n)]

    if perf.would_use_again.known and perf.would_use_again.pct is not None and perf.would_use_again.pct < 50:
        recs.append(Recommendation(
            KIND_CHECK, "high", "Check the vendor relationship before committing",
            f"On {n} recorded outcome(s), colleagues said they would use "
            f"{perf.vendor_name} again {perf.would_use_again.pct:.0f}% of the time. This is a "
            "record of past engagements, not a prediction: ask the people who recorded them why.",
            ev(f"'would use again' {perf.would_use_again.yes} of {perf.would_use_again.n}")))

    if perf.on_time.known and perf.on_time.pct is not None and perf.on_time.pct < 70:
        recs.append(Recommendation(
            KIND_NEGOTIATE, "medium", "Ask for delivery commitments in writing",
            f"{perf.vendor_name} delivered on time in {perf.on_time.pct:.0f}% of {perf.on_time.n} "
            "recorded outcome(s). Past delivery is correlated with future delivery, not a cause "
            "of it; service levels or milestone dates would make the expectation explicit.",
            ev(f"'delivered on time' {perf.on_time.yes} of {perf.on_time.n}")))

    if perf.in_budget.known and perf.in_budget.pct is not None and perf.in_budget.pct < 70:
        recs.append(Recommendation(
            KIND_NEGOTIATE, "medium", "Ask for a change-control or cap on overruns",
            f"{perf.vendor_name} stayed in budget in {perf.in_budget.pct:.0f}% of "
            f"{perf.in_budget.n} recorded outcome(s).",
            ev(f"'delivered in budget' {perf.in_budget.yes} of {perf.in_budget.n}")))

    if perf.terminated_early:
        recs.append(Recommendation(
            KIND_CHECK, "medium", "Ask why an earlier engagement ended early",
            f"{perf.terminated_early} of {n} recorded engagement(s) with {perf.vendor_name} were "
            "ended early. The records do not say why.",
            ev(f"{perf.terminated_early} engagement(s) terminated early")))

    high = perf.issues_by_severity.get("high", 0)
    if high:
        top = ", ".join(f"{k} ({v})" for k, v in
                        sorted(perf.issues_by_category.items(), key=lambda kv: -kv[1])[:3])
        recs.append(Recommendation(
            KIND_CHECK, "medium", "Raise the issues recorded on earlier engagements",
            f"{high} high-severity issue(s) were recorded against {perf.vendor_name}"
            + (f", most often: {top}." if top else "."),
            ev(f"{high} high-severity issue(s) recorded")))
    return recs, gaps


def build(report, risks=None, performance=None) -> RecommendationSet:
    """Assemble the evidence-gated recommendations for one evaluated proposal.

    ``report`` is a Phase 3 ComparisonReport, ``risks`` the proposal's own risk findings,
    ``performance`` the Phase 4 vendor performance (or None when there is no vendor).
    """
    out = RecommendationSet()
    out.recommendations += _from_comparison(report)
    out.recommendations += _from_risks(risks, report.proposal_title)
    rec, gaps = _from_outcomes(performance)
    out.recommendations += rec
    out.gaps += gaps

    if not report.references:
        out.gaps.append(Gap(
            "Comparison with past agreements",
            "No comparable historical contract was available to you, so nothing in this "
            "proposal could be compared against what your organisation has signed before."))
    else:
        undecided = [t.label for c in report.categories for t in c.terms
                     if t.comparability == "caveat" and t.verdict is None]
        if undecided:
            out.gaps.append(Gap(
                "Terms shown without a verdict",
                "These were compared but not judged, because they are free text or carry a "
                "stated reservation: " + ", ".join(sorted(set(undecided))) +
                ". Read both excerpts in the comparison table."))
    if not risks:
        out.gaps.append(Gap(
            "Risk screening",
            "The proposal has not been analysed, or no risk rule matched it, so no "
            "clause-level risks were taken into account."))
    return out
