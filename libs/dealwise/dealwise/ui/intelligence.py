"""Contract Intelligence tab: read a contract's text, extract fields with evidence, screen risks,
and ask questions. Every action is scoped to ONE contract the signed-in user may access."""

from __future__ import annotations

import gradio as gr
from dealwise import config
from dealwise.db import get_engine
from dealwise.intelligence import DISCLAIMER
from dealwise.intelligence.extract_llm import KotaemonLLM
from dealwise.intelligence.extraction import ExtractionService
from dealwise.intelligence.ingest import IngestionService
from dealwise.intelligence.qa import QAService
from dealwise.security.context import Unauthenticated
from dealwise.services import ContractService
from ktem.app import BasePage

from .common import SIGN_IN_MSG, get_ctx, table_rows, warn

FIELD_HEADERS = ["Field", "Value", "Evidence", "Page / section", "Source text", "How found"]
RISK_HEADERS = ["Severity", "Finding", "Type", "Page / section", "Why it matters", "Source text"]
CITE_HEADERS = ["Page / section", "Quoted from the contract"]
MODE_RULES = "Rules only (nothing leaves this server)"
MODE_AI = "AI-assisted (sends the text to the configured model)"
EVIDENCE_LABEL = {"evidence_found": "Found in text", "no_evidence": "NOT verified", "not_found": "Not found"}
KIND_LABEL = {"present": "Clause found", "missing": "Not found"}


def describe_model() -> tuple[str, object | None]:
    """(markdown description, llm client or None). Never raises: no model is a normal state."""
    try:
        llm = KotaemonLLM()
    except Exception:
        return "No language model is configured, so only rules-based analysis is available.", None
    where = {"local": "runs on this machine", "external": "is an EXTERNAL service: text leaves this server",
             "unknown": "has an unknown location: treat it as external"}[llm.location]
    return f"Configured model: **{llm.name}** ({llm.location}); it {where}.", llm


class IntelligencePage(BasePage):
    def __init__(self, app, tab):
        self._app = app
        self.tab = tab
        self.on_building_ui()

    def on_building_ui(self):
        gr.Markdown(f"_{DISCLAIMER}_")
        with gr.Row():
            self.contract = gr.Dropdown(label="Contract", choices=[], scale=4,
                                        info="Only contracts you can access are listed")
            self.btn_refresh = gr.Button("Refresh list", scale=0)
        self.status = gr.Markdown("")
        with gr.Row():
            self.btn_extract = gr.Button("1. Extract text")
            self.btn_analyse = gr.Button("2. Analyse (fields + risks)", variant="primary")
        with gr.Row():
            self.mode = gr.Radio(label="Analysis mode", choices=[MODE_RULES, MODE_AI], value=MODE_RULES, scale=3)
            self.model_info = gr.Markdown("", visible=True)
        self.confirm = gr.Checkbox(label="I confirm this contract's text may be sent to the model shown above "
                                         "(required for models that are not local)")
        with gr.Tabs():
            with gr.Tab("Extracted fields"):
                self.fields = gr.Dataframe(headers=FIELD_HEADERS, interactive=False, wrap=True, elem_classes="dw-table")
            with gr.Tab("Risks"):
                self.risks = gr.Dataframe(headers=RISK_HEADERS, interactive=False, wrap=True, elem_classes="dw-table")
            with gr.Tab("Ask a question"):
                self.question = gr.Textbox(label="Question about this contract", lines=1,
                                           placeholder="e.g. What is the termination notice period?")
                self.btn_ask = gr.Button("Ask")
                self.answer = gr.Markdown("")
                self.cites = gr.Dataframe(headers=CITE_HEADERS, interactive=False, wrap=True, elem_classes="dw-table")

    # outputs, in this order
    def _outs(self):
        return [self.status, self.fields, self.risks, self.answer, self.cites]

    def _empty(self, status=""):
        return [status, table_rows([], len(FIELD_HEADERS)), table_rows([], len(RISK_HEADERS)), "",
                table_rows([], len(CITE_HEADERS))]

    # -------------------------------------------------------------- views --------------------
    def _load(self, ctx, cid) -> list:
        ing, ext = IngestionService(get_engine(), ctx), ExtractionService(get_engine(), ctx)
        doc = ing.get_document(cid)
        if doc is None:
            return self._empty("Text has not been extracted yet. Click **1. Extract text**.")
        lines = [f"**Document:** {doc.status.replace('_', ' ')}"
                 f"{f' ({doc.page_count} page(s)/section(s), {doc.method})' if doc.status != 'failed' else ''}."]
        if doc.error:
            lines.append(doc.error)
        run = ext.latest_run(cid) if doc.status == "ready" else None
        if run:
            how = "rules" if run.mode == "rules" else f"AI-assisted with {run.model} ({run.model_location})"
            lines.append(f"**Last analysis:** {run.finished_at:%Y-%m-%d %H:%M} UTC, {how}, "
                         f"{run.fields_found} field(s) with evidence." + (f" {run.notes}" if run.notes else ""))
        f_rows = [[f.label + (f" #{f.item_index}" if f.item_index else ""), f.display_value or "-",
                   EVIDENCE_LABEL[f.status] + ("" if f.review_status == "unreviewed" else f" ({f.review_status})"),
                   f.locator or "-", f.excerpt or "", "AI" if f.method == "llm" else "Rule"]
                  for f in ext.list_fields(cid)]
        r_rows = [[r.severity.upper(), r.title, KIND_LABEL[r.kind], r.locator or "-", r.explanation, r.excerpt or ""]
                  for r in ext.list_risks(cid)]
        return ["\n\n".join(lines), table_rows(f_rows, len(FIELD_HEADERS)), table_rows(r_rows, len(RISK_HEADERS)),
                "", table_rows([], len(CITE_HEADERS))]

    # -------------------------------------------------------------- handlers -----------------
    def refresh(self, user_id, selected):
        """Reload the contract list and reconcile the selection (no stale data after a user change)."""
        info = describe_model()[0]
        try:
            ctx = get_ctx(self._app, user_id)
            views = ContractService(get_engine(), ctx).list(view="all", sort="title")
        except Unauthenticated:
            return (gr.update(choices=[], value=None), info, *self._empty(SIGN_IN_MSG))
        except Exception as exc:
            warn(exc)
            return (gr.update(choices=[], value=None), info, *self._empty())
        choices = [(f"{v.c.title} ({v.vendor_name or 'no vendor'}) [{v.lifecycle}]", v.id) for v in views]
        if selected and selected in {v.id for v in views}:
            return (gr.update(choices=choices), info, *self._load(ctx, selected))
        return (gr.update(choices=choices, value=None), info, *self._empty("Choose a contract."))

    def on_select(self, user_id, cid):
        if not cid:
            return self._empty("Choose a contract.")
        try:
            return self._load(get_ctx(self._app, user_id), cid)
        except Exception as exc:
            warn(exc)
            return self._empty()

    def extract_text(self, user_id, cid):
        if not cid:
            gr.Warning("Choose a contract first.")
            return self._empty("Choose a contract.")
        try:
            ctx = get_ctx(self._app, user_id)
            IngestionService(get_engine(), ctx, config.storage_root()).ingest(cid)
            return self._load(ctx, cid)
        except Exception as exc:
            warn(exc)
            return self.on_select(user_id, cid)

    def analyse(self, user_id, cid, mode, confirm):
        if not cid:
            gr.Warning("Choose a contract first.")
            return self._empty("Choose a contract.")
        try:
            ctx = get_ctx(self._app, user_id)
            llm = describe_model()[1] if mode == MODE_AI else None
            if mode == MODE_AI and llm is None:
                gr.Warning("No language model is configured. Use rules-only mode.")
                return self._load(ctx, cid)
            ExtractionService(get_engine(), ctx, config.storage_root()).run(
                cid, mode="ai" if llm else "rules", llm=llm, confirmed_external=bool(confirm))
            return self._load(ctx, cid)
        except Exception as exc:
            warn(exc)
            try:
                return self._load(get_ctx(self._app, user_id), cid)
            except Exception:
                return self._empty()

    def ask(self, user_id, cid, question, mode, confirm):
        base = self.on_select(user_id, cid) if cid else self._empty("Choose a contract.")
        if not cid:
            gr.Warning("Choose a contract first.")
            return base
        try:
            ctx = get_ctx(self._app, user_id)
            llm = describe_model()[1] if mode == MODE_AI else None
            ans = QAService(get_engine(), ctx, config.storage_root()).ask(
                cid, question, llm=llm, confirmed_external=bool(confirm))
        except Exception as exc:
            warn(exc)
            return base
        head = {"field": "Answer (from a verified field)", "extractive": "Answer (quoted passages)",
                "ai": "Answer (verbatim text selected from the cited passages)", "none": "No answer found"}[ans.mode]
        body = f"**{head}**\n\n{ans.text}\n\n" if ans.text else "**No answer found**\n\n"
        text = body + f"_{ans.notice}_"
        rows = [[c.locator or "-", c.excerpt] for c in ans.citations]
        base[3], base[4] = text, table_rows(rows, len(CITE_HEADERS))
        return base

    # -------------------------------------------------------------- wiring ------------------
    def _refresh_outputs(self):
        return [self.contract, self.model_info, *self._outs()]

    def on_subscribe_public_events(self):
        d = {"fn": self.refresh, "inputs": [self._app.user_id, self.contract],
             "outputs": self._refresh_outputs(), "show_progress": "hidden"}
        self._app.subscribe_event("onSignIn", d)
        self._app.subscribe_event("onSignOut", d)

    def on_register_events(self):
        args = dict(fn=self.refresh, inputs=[self._app.user_id, self.contract],
                    outputs=self._refresh_outputs(), show_progress="hidden")
        self.btn_refresh.click(**args)
        self.tab.select(**args)
        u = self._app.user_id
        self.contract.input(self.on_select, inputs=[u, self.contract], outputs=self._outs(), show_progress="hidden")
        self.btn_extract.click(self.extract_text, inputs=[u, self.contract], outputs=self._outs())
        self.btn_analyse.click(self.analyse, inputs=[u, self.contract, self.mode, self.confirm], outputs=self._outs())
        ask_in = [u, self.contract, self.question, self.mode, self.confirm]
        self.btn_ask.click(self.ask, inputs=ask_in, outputs=self._outs())
        self.question.submit(self.ask, inputs=ask_in, outputs=self._outs())
