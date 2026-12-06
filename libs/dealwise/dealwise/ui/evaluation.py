"""Deal Evaluation tab [Phase 3]: compare a proposal with the historical contracts the
signed-in user may see, per category, with the evidence behind every verdict."""

from __future__ import annotations

import gradio as gr
from dealwise import config
from dealwise.constants import ROLE_PROPOSAL
from dealwise.db import get_engine
from dealwise.intelligence import DISCLAIMER
from dealwise.security.context import Unauthenticated
from dealwise.services import ContractService
from dealwise.services.evaluation import EvaluationService
from ktem.app import BasePage

from .common import SIGN_IN_MSG, get_ctx, table_rows, warn

REF_HEADERS = ["Reference contract", "Vendor", "Why it was chosen"]
TERM_HEADERS = ["Category", "Term", "Proposal", "Reference", "Comparable?", "Verdict",
                "Reason / caveat", "Evidence"]

COMPARABILITY_LABEL = {
    "direct": "Directly comparable",
    "caveat": "With caveats",
    "none": "Not comparable",
}
VERDICT_LABEL = {"favourable": "Favourable", "unfavourable": "Unfavourable", "neutral": "Similar"}
PICK_MSG = "Choose a proposal to evaluate."


class EvaluationPage(BasePage):
    def __init__(self, app, tab):
        self._app = app
        self.tab = tab
        self.on_building_ui()

    def on_building_ui(self):
        gr.Markdown(
            "Compare a **proposal** with the historical contracts you can access. "
            "Terms are compared per category and never reduced to a single score; "
            f"every verdict names the pages it came from. _{DISCLAIMER}_"
        )
        with gr.Row():
            self.proposal = gr.Dropdown(label="Proposal", choices=[], scale=4,
                                        info="Upload a document with role 'Proposal' in Contracts > Add contract")
            self.btn_refresh = gr.Button("Refresh list", scale=0)
        self.btn_evaluate = gr.Button("Evaluate against historical contracts", variant="primary")
        self.status = gr.Markdown("")
        gr.Markdown("### Reference contracts used")
        self.refs = gr.Dataframe(headers=REF_HEADERS, interactive=False, wrap=True,
                                 elem_classes="dw-table")
        gr.Markdown("### Term-by-term comparison")
        self.terms = gr.Dataframe(headers=TERM_HEADERS, interactive=False, wrap=True,
                                  elem_classes="dw-table")

    def _outs(self):
        return [self.status, self.refs, self.terms]

    def _empty(self, status=""):
        return [status, table_rows([], len(REF_HEADERS)), table_rows([], len(TERM_HEADERS))]

    # ---------------------------------------------------------------- handlers ---------------
    def refresh(self, user_id, selected):
        """List the proposals the caller may see (never historical contracts)."""
        try:
            ctx = get_ctx(self._app, user_id)
            views = ContractService(get_engine(), ctx).list(role=ROLE_PROPOSAL, view="all",
                                                            sort="title")
        except Unauthenticated:
            return (gr.update(choices=[], value=None), *self._empty(SIGN_IN_MSG))
        except Exception as exc:
            warn(exc)
            return (gr.update(choices=[], value=None), *self._empty())
        choices = [(f"{v.c.title} ({v.vendor_name or 'no vendor'})", v.id) for v in views]
        if not choices:
            return (gr.update(choices=[], value=None),
                    *self._empty("No proposals yet. In **Contracts > Add contract**, upload a "
                                 "document and set its role to *Proposal*."))
        if selected and selected in {v.id for v in views}:
            return (gr.update(choices=choices), *self._empty(PICK_MSG))
        return (gr.update(choices=choices, value=None), *self._empty(PICK_MSG))

    def evaluate(self, user_id, proposal_id):
        if not proposal_id:
            gr.Warning("Choose a proposal first.")
            return self._empty(PICK_MSG)
        try:
            ctx = get_ctx(self._app, user_id)
            report = EvaluationService(get_engine(), ctx, config.storage_root()).evaluate(proposal_id)
        except Exception as exc:
            warn(exc)
            return self._empty()

        counts = report.verdict_counts
        summary = [f"**{report.proposal_title}** compared against "
                   f"{len(report.references)} historical contract(s); "
                   f"{report.terms_compared} term(s) could be compared."]
        if counts:
            summary.append("Verdicts by term: " + ", ".join(
                f"{VERDICT_LABEL.get(k, k)} {v}" for k, v in sorted(counts.items())) +
                ". These are counted per term on purpose: DealWise does not reduce a deal to one score.")
        summary += report.notes

        ref_rows = [[r.title, r.vendor_name or "-", "; ".join(r.reasons) or "-"]
                    for r in report.references]
        term_rows = []
        for cat in report.categories:
            for t in cat.terms:
                evidence = " | ".join(
                    x for x in (f"proposal {t.proposal.locator}" if t.proposal.present and t.proposal.locator else "",
                                f"{t.reference.title} {t.reference.locator}" if t.reference.present and t.reference.locator else "")
                    if x) or "-"
                term_rows.append([
                    cat.label, t.label,
                    t.proposal.display or "Not stated",
                    t.reference.display or "Not stated",
                    COMPARABILITY_LABEL[t.comparability],
                    VERDICT_LABEL.get(t.verdict, "-"),
                    " ".join(x for x in (t.reason, t.caveat) if x) or "-",
                    evidence,
                ])
        return ["\n\n".join(summary), table_rows(ref_rows, len(REF_HEADERS)),
                table_rows(term_rows, len(TERM_HEADERS))]

    # ---------------------------------------------------------------- wiring -----------------
    def on_subscribe_public_events(self):
        d = {"fn": self.refresh, "inputs": [self._app.user_id, self.proposal],
             "outputs": [self.proposal, *self._outs()], "show_progress": "hidden"}
        self._app.subscribe_event("onSignIn", d)
        self._app.subscribe_event("onSignOut", d)

    def on_register_events(self):
        args = dict(fn=self.refresh, inputs=[self._app.user_id, self.proposal],
                    outputs=[self.proposal, *self._outs()], show_progress="hidden")
        self.btn_refresh.click(**args)
        self.tab.select(**args)
        self.btn_evaluate.click(self.evaluate, inputs=[self._app.user_id, self.proposal],
                                outputs=self._outs())
