"""Outcomes tab [Phase 4]: record how an agreement actually went, and read the vendor
performance derived from those records.

Nothing on this page is inferred. Every figure comes from an outcome somebody entered, and a
vendor with too few recorded outcomes is reported as insufficient data rather than scored.
"""

from __future__ import annotations

import gradio as gr
from dealwise.constants import (
    ISSUE_CATEGORIES, ISSUE_SEVERITIES, MIN_OUTCOME_SAMPLE, OUTCOME_STATUSES,
)  # fmt: skip
from dealwise.db import get_engine
from dealwise.security.context import Unauthenticated
from dealwise.services.errors import DealWiseError
from dealwise.services.outcomes import INSUFFICIENT, OutcomeService
from ktem.app import BasePage

from .common import SIGN_IN_MSG, fmt_date, get_ctx, table_rows, warn

RECORDED_HEADERS = ["Contract", "Vendor", "Status", "On time", "In budget", "Quality",
                    "Use again", "Actual spend", "Issues", "Recorded"]
PERF_HEADERS = ["Vendor", "Outcomes recorded", "On time", "In budget", "Would use again",
                "Avg quality (1-5)", "Ended early", "Top issues", "Based on"]
ISSUE_HEADERS = ["Severity", "Category", "Description"]

STATUS_LABELS = [("Completed", "completed"), ("Terminated early", "terminated_early"),
                 ("Still running", "ongoing")]
YES_NO = [("Yes", "yes"), ("No", "no"), ("Not known", "")]
QUALITY = [("5 - excellent", 5), ("4 - good", 4), ("3 - acceptable", 3),
           ("2 - poor", 2), ("1 - very poor", 1), ("Not rated", None)]
PICK_MSG = "Choose a contract to record an outcome for."

_TRI = {"yes": True, "no": False, "": None}


def _tri(v) -> str:
    return {True: "Yes", False: "No", None: "-"}[v]


def _rate(r) -> str:
    """A percentage, or an honest statement that there is not enough to go on."""
    if not r.n:
        return "not recorded"
    if not r.known:
        return f"{INSUFFICIENT} (n={r.n})"
    return f"{r.pct:.0f}% (n={r.n})"


class OutcomesPage(BasePage):
    def __init__(self, app, tab):
        self._app = app
        self.tab = tab
        self.on_building_ui()

    def on_building_ui(self):
        gr.Markdown(
            "Record how an agreement actually went. Vendor performance is derived from these "
            "records only — DealWise never infers how a vendor performed from contract text. "
            f"Below {MIN_OUTCOME_SAMPLE} recorded outcomes a rate is reported as "
            f"*{INSUFFICIENT}* rather than as a percentage."
        )
        with gr.Tabs():
            with gr.Tab("Record an outcome"):
                with gr.Row():
                    self.contract = gr.Dropdown(label="Contract", choices=[], scale=4,
                                                info="Signed agreements you can edit. Proposals cannot have outcomes.")
                    self.btn_refresh = gr.Button("Refresh", scale=0)
                self.status_md = gr.Markdown("")
                with gr.Row():
                    self.status = gr.Radio(label="How did it end", choices=STATUS_LABELS,
                                           value="completed")
                    self.quality = gr.Dropdown(label="Overall quality", choices=QUALITY, value=None)
                with gr.Row():
                    self.on_time = gr.Radio(label="Delivered on time", choices=YES_NO, value="")
                    self.in_budget = gr.Radio(label="Delivered in budget", choices=YES_NO, value="")
                    self.again = gr.Radio(label="Would use this vendor again", choices=YES_NO, value="")
                with gr.Row():
                    self.spend = gr.Textbox(label="Actual spend", placeholder="e.g. 125000.00")
                    self.currency = gr.Textbox(label="Currency", placeholder="USD, EUR, INR ...")
                    self.ended_on = gr.Textbox(label="Ended on", placeholder="YYYY-MM-DD")
                self.notes = gr.Textbox(label="Notes", lines=2,
                                        placeholder="What happened, in your own words")
                gr.Markdown("**Issues** (optional) — one per line as `category | severity | description`, "
                            f"where category is one of: {', '.join(ISSUE_CATEGORIES)} "
                            f"and severity is one of: {', '.join(ISSUE_SEVERITIES)}")
                self.issues = gr.Textbox(label="Issues", lines=3,
                                         placeholder="delivery | high | Missed go-live by six weeks")
                with gr.Row():
                    self.btn_save = gr.Button("Save outcome", variant="primary")
                    self.btn_delete = gr.Button("Delete recorded outcome")
                self.save_msg = gr.Markdown("")

            with gr.Tab("Recorded outcomes"):
                self.recorded = gr.Dataframe(headers=RECORDED_HEADERS, interactive=False,
                                             wrap=True, elem_classes="dw-table")

            with gr.Tab("Vendor performance"):
                gr.Markdown("Derived from recorded outcomes only, over the agreements you can see.")
                self.performance = gr.Dataframe(headers=PERF_HEADERS, interactive=False,
                                                wrap=True, elem_classes="dw-table")
                self.perf_note = gr.Markdown("")

    # ---------------------------------------------------------------- helpers ----------------
    def _svc(self, user_id) -> OutcomeService:
        return OutcomeService(get_engine(), get_ctx(self._app, user_id))

    @staticmethod
    def _parse_issues(raw: str) -> list[dict]:
        out = []
        for line in (raw or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 3:
                raise DealWiseError(
                    f"Could not read the issue line {line!r}. Use: category | severity | description")
            out.append({"category": parts[0].lower(), "severity": parts[1].lower(),
                        "description": " | ".join(parts[2:])})
        return out

    def _tables(self, svc) -> tuple[list, list, str]:
        rows = [[o.contract_title, o.vendor_name or "-", o.status.replace("_", " "),
                 _tri(o.delivered_on_time), _tri(o.delivered_in_budget),
                 str(o.quality_rating or "-"), _tri(o.would_use_again),
                 f"{o.currency} {o.actual_spend:,.2f}" if o.actual_spend is not None and o.currency else "-",
                 str(len(o.issues)), fmt_date(o.recorded_at)]
                for o in svc.list()]
        perf_rows, notes = [], []
        for p in svc.all_vendor_performance():
            top = ", ".join(f"{k} ({v})" for k, v in
                            sorted(p.issues_by_category.items(), key=lambda kv: -kv[1])[:3]) or "-"
            perf_rows.append([
                p.vendor_name, f"{p.outcomes_recorded} of {p.contracts_visible}",
                _rate(p.on_time), _rate(p.in_budget), _rate(p.would_use_again),
                f"{p.average_quality}" if p.average_quality is not None else
                (INSUFFICIENT if p.quality_ratings else "not recorded"),
                str(p.terminated_early), top, p.coverage_note,
            ])
            if p.outcomes_recorded and not p.has_enough_data:
                notes.append(f"**{p.vendor_name}**: {p.outcomes_recorded} outcome(s) recorded — "
                             f"{MIN_OUTCOME_SAMPLE} are needed before rates are shown.")
        note = ("\n\n".join(notes) if notes else
                "Every vendor shown has enough recorded outcomes for its rates to be meaningful."
                if perf_rows else "No vendors with visible agreements yet.")
        return rows, perf_rows, note

    def _outs(self):
        return [self.status_md, self.recorded, self.performance, self.perf_note]

    def _empty(self, msg=""):
        return [msg, table_rows([], len(RECORDED_HEADERS)),
                table_rows([], len(PERF_HEADERS)), ""]

    # ---------------------------------------------------------------- handlers ---------------
    def refresh(self, user_id, selected):
        try:
            svc = self._svc(user_id)
            awaiting = svc.contracts_awaiting_outcome()
            recorded = svc.list()
        except Unauthenticated:
            return (gr.update(choices=[], value=None), *self._empty(SIGN_IN_MSG))
        except Exception as exc:
            warn(exc)
            return (gr.update(choices=[], value=None), *self._empty())
        # both contracts still awaiting an outcome and ones already recorded (so they can be edited)
        choices = [(f"{c.title} — not yet recorded", c.id) for c in awaiting]
        choices += [(f"{o.contract_title} — recorded", o.contract_id) for o in recorded]
        rows, perf_rows, note = self._tables(svc)
        keep = selected if selected and selected in {cid for _, cid in choices} else None
        return (gr.update(choices=choices, value=keep),
                PICK_MSG if not keep else "", table_rows(rows, len(RECORDED_HEADERS)),
                table_rows(perf_rows, len(PERF_HEADERS)), note)

    def on_select(self, user_id, cid):
        """Load an existing outcome into the form, or clear it for a new one."""
        blank = ["completed", None, "", "", "", "", "", "", "", ""]
        if not cid:
            return blank
        try:
            o = self._svc(user_id).get(cid)
        except Exception as exc:
            warn(exc)
            return blank
        if o is None:
            return blank
        issues = "\n".join(f"{i.category} | {i.severity} | {i.description}" for i in o.issues)
        inv = {True: "yes", False: "no", None: ""}
        return [o.status, o.quality_rating, inv[o.delivered_on_time], inv[o.delivered_in_budget],
                inv[o.would_use_again],
                "" if o.actual_spend is None else f"{o.actual_spend:.2f}",
                o.currency or "", fmt_date(o.ended_on), o.notes or "", issues]

    def save(self, user_id, cid, status, quality, on_time, in_budget, again, spend, currency,
             ended_on, notes, issues):
        if not cid:
            gr.Warning("Choose a contract first.")
            return ["**Choose a contract first.**", *self._empty()[1:]]
        try:
            from dealwise.services.contracts import parse_date
            svc = self._svc(user_id)
            svc.record(
                cid, status=status, delivered_on_time=_TRI[on_time],
                delivered_in_budget=_TRI[in_budget], would_use_again=_TRI[again],
                quality_rating=quality, actual_spend=(spend or "").strip() or None,
                currency=(currency or "").strip() or None,
                ended_on=parse_date(ended_on, "Ended on"), notes=notes,
                issues=self._parse_issues(issues))
        except DealWiseError as exc:
            return [f"**Not saved:** {exc}", *self._empty()[1:]]
        except Exception as exc:
            warn(exc)
            return ["**Not saved.** See the notification for details.", *self._empty()[1:]]
        rows, perf_rows, note = self._tables(svc)
        return ["Outcome saved.", table_rows(rows, len(RECORDED_HEADERS)),
                table_rows(perf_rows, len(PERF_HEADERS)), note]

    def remove(self, user_id, cid):
        if not cid:
            gr.Warning("Choose a contract first.")
            return ["**Choose a contract first.**", *self._empty()[1:]]
        try:
            svc = self._svc(user_id)
            svc.delete(cid)
        except DealWiseError as exc:
            return [f"**Not deleted:** {exc}", *self._empty()[1:]]
        except Exception as exc:
            warn(exc)
            return ["**Not deleted.**", *self._empty()[1:]]
        rows, perf_rows, note = self._tables(svc)
        return ["Outcome deleted.", table_rows(rows, len(RECORDED_HEADERS)),
                table_rows(perf_rows, len(PERF_HEADERS)), note]

    # ---------------------------------------------------------------- wiring -----------------
    def _form(self):
        return [self.status, self.quality, self.on_time, self.in_budget, self.again,
                self.spend, self.currency, self.ended_on, self.notes, self.issues]

    def _save_outs(self):
        return [self.save_msg, self.recorded, self.performance, self.perf_note]

    def on_subscribe_public_events(self):
        d = {"fn": self.refresh, "inputs": [self._app.user_id, self.contract],
             "outputs": [self.contract, *self._outs()], "show_progress": "hidden"}
        self._app.subscribe_event("onSignIn", d)
        self._app.subscribe_event("onSignOut", d)

    def on_register_events(self):
        args = dict(fn=self.refresh, inputs=[self._app.user_id, self.contract],
                    outputs=[self.contract, *self._outs()], show_progress="hidden")
        self.btn_refresh.click(**args)
        self.tab.select(**args)
        u = self._app.user_id
        self.contract.input(self.on_select, inputs=[u, self.contract], outputs=self._form(),
                            show_progress="hidden")
        self.btn_save.click(self.save, inputs=[u, self.contract, *self._form()],
                            outputs=self._save_outs())
        self.btn_delete.click(self.remove, inputs=[u, self.contract], outputs=self._save_outs())
