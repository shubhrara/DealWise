"""Deal evaluation reports and export [Phase 5].

Joins everything DealWise knows about one proposal into a document somebody can take into a
meeting: what it says (Phase 2), how it compares with what you have signed before (Phase 3),
what your organisation recorded about the vendor (Phase 4), and the evidence-gated
recommendations that follow (Phase 5).

Two rules carried through from the audit:

* Every claim names its source. A recommendation cites the clause, the comparison or the
  sample of recorded outcomes it rests on.
* What could NOT be assessed is reported as prominently as what could, so a reader can tell
  "checked and fine" from "not checked".
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dealwise.constants import MIN_OUTCOME_SAMPLE
from dealwise.db.models import Contract
from dealwise.intelligence import DISCLAIMER
from dealwise.intelligence import recommendations as rec_mod
from dealwise.intelligence.comparison import ComparisonReport
from dealwise.intelligence.extraction import ExtractionService
from dealwise.security.context import UserContext
from dealwise.services.access import audit, visible_clause
from dealwise.services.errors import ValidationError
from dealwise.services.evaluation import EvaluationService
from dealwise.services.outcomes import INSUFFICIENT, OutcomeService
from sqlmodel import Session, select

COMPARABILITY_LABEL = {"direct": "Directly comparable", "caveat": "With caveats",
                       "none": "Not comparable"}
VERDICT_LABEL = {"favourable": "Favourable", "unfavourable": "Unfavourable",
                 "neutral": "Similar", None: "No verdict"}


@dataclass
class DealReport:
    proposal_id: str
    proposal_title: str
    vendor_name: Optional[str]
    generated_at: datetime
    generated_by: Optional[str]
    comparison: ComparisonReport
    recommendations: rec_mod.RecommendationSet
    performance: object = None            # VendorPerformance | None
    risks: list = field(default_factory=list)
    fields: list = field(default_factory=list)

    @property
    def headline_counts(self) -> dict:
        return self.recommendations.counts


class ReportService:
    def __init__(self, engine, user: UserContext, storage_root: Path | None = None):
        self.engine = engine
        self.user = user
        self.root = storage_root

    # ------------------------------------------------------------ build ---------------------
    def build(self, proposal_id: str) -> DealReport:
        ev = EvaluationService(self.engine, self.user, self.root)
        comparison = ev.evaluate(proposal_id)      # also enforces "must be a proposal"

        with Session(self.engine) as session:
            c = session.exec(
                select(Contract).where(Contract.id == proposal_id, visible_clause(self.user))
            ).first()
            if c is None:
                raise ValidationError("Proposal not found.")
            vendor_id = c.vendor_id

        ext = ExtractionService(self.engine, self.user, self.root)
        fields = [f for f in ext.list_fields(proposal_id) if f.is_fact]
        risks = ext.list_risks(proposal_id)

        performance = None
        vendor_name = None
        if vendor_id:
            outcomes = OutcomeService(self.engine, self.user)
            performance = outcomes.vendor_performance(vendor_id)
            vendor_name = performance.vendor_name

        recs = rec_mod.build(comparison, risks=risks, performance=performance)

        with Session(self.engine) as session:
            audit(session, self.user, "contract.report", "contract", proposal_id,
                  {"recommendations": len(recs.recommendations), "gaps": len(recs.gaps)})
            session.commit()

        return DealReport(
            proposal_id=proposal_id, proposal_title=comparison.proposal_title,
            vendor_name=vendor_name, generated_at=datetime.now(timezone.utc),
            generated_by=self.user.username or self.user.user_id, comparison=comparison,
            recommendations=recs, performance=performance, risks=risks, fields=fields)

    # ------------------------------------------------------------ markdown ------------------
    def to_markdown(self, r: DealReport) -> str:
        L: list[str] = []
        a = L.append
        a(f"# Deal evaluation: {r.proposal_title}")
        a("")
        a(f"*Generated {r.generated_at:%Y-%m-%d %H:%M} UTC by {r.generated_by}.*")
        a("")
        a(f"> {DISCLAIMER}")
        a("")

        # ---- what to do about it -------------------------------------------------------
        a("## Recommendations")
        a("")
        if not r.recommendations.recommendations:
            a("No recommendation is supported by the available evidence. That is not the same "
              "as 'no concerns': see **What could not be assessed** below.")
        else:
            counts = r.headline_counts
            a("Each recommendation below is produced only because specific evidence supports "
              "it, and names that evidence. "
              + ", ".join(f"{counts[p]} {p}" for p in ("high", "medium", "low") if counts.get(p))
              + ".")
            a("")
            for i, rec in enumerate(r.recommendations.by_priority(), start=1):
                a(f"### {i}. {rec.headline}  ({rec.priority} priority, {rec.kind})")
                a("")
                a(rec.detail)
                a("")
                for e in rec.evidence:
                    a(f"- Evidence: {e.description} — from {e.cite()}")
                    if e.excerpt:
                        a(f"  > {e.excerpt.strip()[:400]}")
                a("")

        # ---- what we could not judge ---------------------------------------------------
        a("## What could not be assessed")
        a("")
        if not r.recommendations.gaps:
            a("Nothing material was left unassessed.")
        else:
            for g in r.recommendations.gaps:
                a(f"- **{g.topic}.** {g.reason}")
        a("")

        # ---- vendor track record -------------------------------------------------------
        a("## Vendor track record")
        a("")
        p = r.performance
        if p is None:
            a("This proposal has no vendor on record, so no past outcomes could be looked up.")
        else:
            a(p.coverage_note)
            a("")
            if p.outcomes_recorded:
                a("| Measure | Result |")
                a("|---|---|")
                for label, rate in (("Delivered on time", p.on_time),
                                    ("Delivered in budget", p.in_budget),
                                    ("Would use again", p.would_use_again)):
                    val = (f"{rate.pct:.0f}% of {rate.n}" if rate.known and rate.pct is not None
                           else (f"{INSUFFICIENT} (n={rate.n})" if rate.n else "not recorded"))
                    a(f"| {label} | {val} |")
                q = (f"{p.average_quality} of 5" if p.average_quality is not None
                     else (INSUFFICIENT if p.quality_ratings else "not recorded"))
                a(f"| Average quality | {q} |")
                a(f"| Ended early | {p.terminated_early} of {p.outcomes_recorded} |")
                if p.spend_by_currency:
                    a("| Actual spend | " + "; ".join(
                        f"{cur} {val:,.2f}" for cur, val in sorted(p.spend_by_currency.items()))
                      + " |")
                a("")
                if p.issues_by_category:
                    a("Recorded issues: " + ", ".join(
                        f"{k} ({v})" for k, v in
                        sorted(p.issues_by_category.items(), key=lambda kv: -kv[1])) + ".")
                    a("")
                a("These are records of what happened before. They are correlated with how a "
                  "future engagement may go; they do not cause it.")
            a("")

        # ---- the comparison ------------------------------------------------------------
        a("## Comparison with past agreements")
        a("")
        if not r.comparison.references:
            a("No comparable historical contract was available to you.")
        else:
            a("Reference contracts used:")
            a("")
            for ref in r.comparison.references:
                a(f"- **{ref.title}** ({ref.vendor_name or 'no vendor'}) — "
                  f"{'; '.join(ref.reasons) or 'no stated reason'}")
            a("")
            a("Terms are compared per category and are never reduced to a single score.")
            a("")
            for cat in r.comparison.categories:
                shown = [t for t in cat.terms if t.comparability != "none"]
                if not shown:
                    continue
                a(f"### {cat.label}")
                a("")
                a("| Term | Proposal | Reference | Comparable? | Verdict | Basis |")
                a("|---|---|---|---|---|---|")
                for t in shown:
                    basis = " ".join(x for x in (t.reason, t.caveat) if x).replace("|", "/")
                    a(f"| {t.label} | {t.proposal.display or 'not stated'} | "
                      f"{t.reference.display or 'not stated'} | "
                      f"{COMPARABILITY_LABEL[t.comparability]} | "
                      f"{VERDICT_LABEL[t.verdict]} | {basis[:400]} |")
                a("")
        for n in r.comparison.notes:
            a(f"> {n}")
            a("")

        # ---- risks ---------------------------------------------------------------------
        a("## Risks found in the proposal's own text")
        a("")
        if not r.risks:
            a("The proposal has not been analysed, or no risk rule matched it.")
        else:
            a("| Severity | Finding | Where | Why it matters |")
            a("|---|---|---|---|")
            for k in r.risks:
                a(f"| {k.severity.upper()} | {k.title} | {k.locator or '-'} | "
                  f"{k.explanation.replace('|', '/')[:300]} |")
        a("")

        # ---- extracted terms -----------------------------------------------------------
        a("## Terms extracted from the proposal")
        a("")
        if not r.fields:
            a("No terms were extracted with evidence.")
        else:
            a("Every value below was found in the document; the page it came from is shown.")
            a("")
            a("| Term | Value | Page / section |")
            a("|---|---|---|")
            for f in r.fields:
                a(f"| {f.label} | {(f.display_value or '-').replace('|', '/')} | {f.locator or '-'} |")
        a("")
        a("---")
        a("")
        a(f"Sample-size rule: a rate derived from recorded outcomes is only stated at or above "
          f"{MIN_OUTCOME_SAMPLE} outcomes; below that it is reported as *{INSUFFICIENT}*.")
        return "\n".join(L)

    # ------------------------------------------------------------ html ----------------------
    def to_html(self, r: DealReport) -> str:
        """A self-contained page: no scripts, no external requests, prints cleanly."""
        e = html.escape
        md_rows = []
        for i, rec in enumerate(r.recommendations.by_priority(), start=1):
            ev = "".join(
                f"<li>{e(x.description)} — <span class='src'>{e(x.cite())}</span>"
                + (f"<blockquote>{e(x.excerpt.strip()[:400])}</blockquote>" if x.excerpt else "")
                + "</li>"
                for x in rec.evidence)
            md_rows.append(
                f"<article class='rec {e(rec.priority)}'><h3>{i}. {e(rec.headline)}"
                f"<span class='pill'>{e(rec.priority)}</span>"
                f"<span class='pill kind'>{e(rec.kind)}</span></h3>"
                f"<p>{e(rec.detail)}</p><ul class='ev'>{ev}</ul></article>")
        recs_html = "".join(md_rows) or (
            "<p class='muted'>No recommendation is supported by the available evidence. "
            "That is not the same as &lsquo;no concerns&rsquo; — see what could not be "
            "assessed, below.</p>")
        gaps_html = "".join(f"<li><b>{e(g.topic)}.</b> {e(g.reason)}</li>"
                            for g in r.recommendations.gaps) or \
            "<li class='muted'>Nothing material was left unassessed.</li>"

        cat_html = []
        for cat in r.comparison.categories:
            shown = [t for t in cat.terms if t.comparability != "none"]
            if not shown:
                continue
            rows = "".join(
                f"<tr><td>{e(t.label)}</td><td>{e(t.proposal.display or 'not stated')}</td>"
                f"<td>{e(t.reference.display or 'not stated')}</td>"
                f"<td>{e(COMPARABILITY_LABEL[t.comparability])}</td>"
                f"<td class='v {e(t.verdict or 'none')}'>{e(VERDICT_LABEL[t.verdict])}</td>"
                f"<td class='basis'>{e(' '.join(x for x in (t.reason, t.caveat) if x))}</td></tr>"
                for t in shown)
            cat_html.append(
                f"<h3>{e(cat.label)}</h3><table><thead><tr><th>Term</th><th>Proposal</th>"
                f"<th>Reference</th><th>Comparable?</th><th>Verdict</th><th>Basis</th></tr>"
                f"</thead><tbody>{rows}</tbody></table>")
        refs = "".join(
            f"<li><b>{e(ref.title)}</b> ({e(ref.vendor_name or 'no vendor')}) — "
            f"{e('; '.join(ref.reasons) or 'no stated reason')}</li>"
            for ref in r.comparison.references) or \
            "<li class='muted'>No comparable historical contract was available to you.</li>"

        p = r.performance
        if p is None:
            perf_html = "<p class='muted'>This proposal has no vendor on record.</p>"
        else:
            rows = ""
            if p.outcomes_recorded:
                for label, rate in (("Delivered on time", p.on_time),
                                    ("Delivered in budget", p.in_budget),
                                    ("Would use again", p.would_use_again)):
                    val = (f"{rate.pct:.0f}% of {rate.n}" if rate.known and rate.pct is not None
                           else (f"{INSUFFICIENT} (n={rate.n})" if rate.n else "not recorded"))
                    rows += f"<tr><td>{e(label)}</td><td>{e(val)}</td></tr>"
                q = (f"{p.average_quality} of 5" if p.average_quality is not None
                     else (INSUFFICIENT if p.quality_ratings else "not recorded"))
                rows += f"<tr><td>Average quality</td><td>{e(q)}</td></tr>"
                rows += (f"<tr><td>Ended early</td><td>{p.terminated_early} of "
                         f"{p.outcomes_recorded}</td></tr>")
            perf_html = (f"<p>{e(p.coverage_note)}</p>"
                         + (f"<table><tbody>{rows}</tbody></table>" if rows else "")
                         + ("<p class='muted'>These are records of what happened before. They are "
                            "correlated with how a future engagement may go; they do not cause it.</p>"
                            if p.outcomes_recorded else ""))

        risks_html = "".join(
            f"<tr><td class='sev {e(k.severity)}'>{e(k.severity.upper())}</td>"
            f"<td>{e(k.title)}</td><td>{e(k.locator or '-')}</td>"
            f"<td>{e(k.explanation)}</td></tr>" for k in r.risks)
        risks_block = (f"<table><thead><tr><th>Severity</th><th>Finding</th><th>Where</th>"
                       f"<th>Why it matters</th></tr></thead><tbody>{risks_html}</tbody></table>"
                       if risks_html else
                       "<p class='muted'>The proposal has not been analysed, or no risk rule "
                       "matched it.</p>")
        terms_html = "".join(
            f"<tr><td>{e(f.label)}</td><td>{e(f.display_value or '-')}</td>"
            f"<td>{e(f.locator or '-')}</td></tr>" for f in r.fields)

        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Deal evaluation — {e(r.proposal_title)}</title>
<style>
 :root {{ --ink:#1f2a44; --muted:#5b6478; --line:#dde3f0; --bg:#fff;
          --high:#991b1b; --med:#854d0e; --low:#1e3a5f; }}
 * {{ box-sizing:border-box; }}
 body {{ font:15px/1.6 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
         color:var(--ink); background:var(--bg); margin:0; padding:32px; max-width:980px; }}
 h1 {{ font-size:22px; margin:0 0 4px; }}
 h2 {{ font-size:16px; margin:30px 0 10px; padding-bottom:5px; border-bottom:2px solid var(--line); }}
 h3 {{ font-size:14px; margin:16px 0 6px; }}
 .meta,.muted {{ color:var(--muted); font-size:13px; }}
 .note {{ background:#f8f9fc; border:1px solid var(--line); border-left:3px solid var(--ink);
          padding:10px 14px; border-radius:4px; font-size:13px; margin:12px 0; }}
 table {{ border-collapse:collapse; width:100%; font-size:13px; margin:8px 0 14px; }}
 th {{ text-align:left; background:#f3f4f6; padding:7px 9px; border-bottom:2px solid var(--line);
       font-size:11px; text-transform:uppercase; letter-spacing:.4px; }}
 td {{ padding:7px 9px; border-bottom:1px solid var(--line); vertical-align:top; }}
 .basis {{ color:var(--muted); font-size:12px; }}
 .rec {{ border:1px solid var(--line); border-radius:6px; padding:12px 16px; margin:10px 0;
         border-left:4px solid var(--low); }}
 .rec.high {{ border-left-color:var(--high); }} .rec.medium {{ border-left-color:var(--med); }}
 .pill {{ font-size:10px; text-transform:uppercase; letter-spacing:.5px; border:1px solid var(--line);
          border-radius:20px; padding:2px 8px; margin-left:8px; color:var(--muted); font-weight:600; }}
 .ev {{ font-size:12.5px; color:var(--muted); margin:6px 0 0; padding-left:18px; }}
 .src {{ font-style:italic; }}
 blockquote {{ margin:4px 0 4px 0; padding:4px 10px; border-left:2px solid var(--line);
               color:var(--ink); font-size:12px; }}
 .v.unfavourable {{ color:var(--high); font-weight:600; }}
 .v.favourable {{ color:#166534; font-weight:600; }}
 .sev.high {{ color:var(--high); font-weight:700; }} .sev.medium {{ color:var(--med); font-weight:700; }}
 @media print {{ body {{ padding:0; }} .rec {{ break-inside:avoid; }} }}
</style></head><body>
<h1>Deal evaluation: {e(r.proposal_title)}</h1>
<p class="meta">{e(r.vendor_name or 'No vendor on record')} &middot;
 generated {r.generated_at:%Y-%m-%d %H:%M} UTC by {e(r.generated_by or '')}</p>
<div class="note">{e(DISCLAIMER)}</div>

<h2>Recommendations</h2>
<p class="muted">Each recommendation is produced only because specific evidence supports it,
 and names that evidence.</p>
{recs_html}

<h2>What could not be assessed</h2>
<ul>{gaps_html}</ul>

<h2>Vendor track record</h2>
{perf_html}

<h2>Comparison with past agreements</h2>
<ul>{refs}</ul>
<p class="muted">Terms are compared per category and are never reduced to a single score.</p>
{''.join(cat_html)}

<h2>Risks found in the proposal's own text</h2>
{risks_block}

<h2>Terms extracted from the proposal</h2>
{f'<table><thead><tr><th>Term</th><th>Value</th><th>Page / section</th></tr></thead><tbody>{terms_html}</tbody></table>' if terms_html else "<p class='muted'>No terms were extracted with evidence.</p>"}

<p class="muted">Sample-size rule: a rate derived from recorded outcomes is only stated at or
 above {MIN_OUTCOME_SAMPLE} outcomes; below that it is reported as &ldquo;{e(INSUFFICIENT)}&rdquo;.</p>
</body></html>"""

    # ------------------------------------------------------------ export --------------------
    def export(self, proposal_id: str, fmt: str, out_dir: Path) -> Path:
        """Write the report to ``out_dir`` and return the path. fmt: 'md' | 'html'."""
        if fmt not in ("md", "html"):
            raise ValidationError("Export format must be 'md' or 'html'.")
        r = self.build(proposal_id)
        text = self.to_markdown(r) if fmt == "md" else self.to_html(r)
        safe = "".join(ch if (ch.isalnum() or ch in " _-") else "_"
                       for ch in r.proposal_title).strip()[:60] or "deal-evaluation"
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{safe} - evaluation {r.generated_at:%Y-%m-%d}.{fmt}"
        path.write_text(text, encoding="utf-8")
        return path
