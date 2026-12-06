"""Intelligence tab handlers, the model adapter, DB upgrade, and the isolation inventory."""

import inspect
import types

import pytest
from dealwise.intelligence.extract_llm import KotaemonLLM
from dealwise.intelligence.extraction import ExtractionService
from dealwise.intelligence.ingest import IngestionService
from dealwise.intelligence.qa import QAService
from dealwise.services import NotFound
from dealwise.ui import common
from dealwise.ui import intelligence as ui_mod
from sqlalchemy import inspect as sa_inspect, text

from ._samples import CANARY, SAMPLE_PAGES, FakeLLM


@pytest.fixture()
def page(monkeypatch, engine, root):
    for mod in (common, ui_mod):
        monkeypatch.setattr(mod, "get_engine", lambda: engine)
    monkeypatch.setattr("dealwise.config.storage_root", lambda base=None: root)
    monkeypatch.setattr(ui_mod, "describe_model", lambda: ("No language model is configured.", None))
    p = ui_mod.IntelligencePage.__new__(ui_mod.IntelligencePage)
    p._app = types.SimpleNamespace(f_user_management=True)
    return p


def test_refresh_lists_only_contracts_the_user_may_see(page, svc_for, bob, carol, add_doc):
    add_doc(svc_for(bob), SAMPLE_PAGES, title="Shared")
    add_doc(svc_for(bob), SAMPLE_PAGES, title="Private", visibility="private", vendor="Hidden Co")
    mine = page.refresh(carol.user_id, None)[0]["choices"]
    assert [label.split(" (")[0] for label, _ in mine] == ["Shared"]


def test_full_flow_extract_analyse_ask_through_the_handlers(page, svc_for, admin, add_doc):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    out = page.extract_text(admin.user_id, c.id)
    assert "ready" in out[0] and "3 page(s)" in out[0]
    out = page.analyse(admin.user_id, c.id, ui_mod.MODE_RULES, False)
    rows = {r[0]: r for r in out[1]}
    assert rows["Governing law"][1] == "State of New York" and rows["Governing law"][2] == "Found in text"
    assert rows["Governing law"][3] == "p. 2" and rows["Governing law"][5] == "Rule"
    assert any(r[0] == "AUTO" or r[1] == "Automatic renewal" for r in out[2])
    out = page.ask(admin.user_id, c.id, "What is the termination notice period?", ui_mod.MODE_RULES, False)
    assert "60 days" in out[3] and "not legal advice" in out[3] and out[4][0][0] == "p. 2"


def test_not_found_fields_are_shown_as_not_found_not_blank_success(page, svc_for, admin, add_doc):
    c = add_doc(svc_for(admin), ["SERVICES AGREEMENT\n\nThe supplier shall provide consulting services."])
    page.extract_text(admin.user_id, c.id)
    rows = {r[0]: r for r in page.analyse(admin.user_id, c.id, ui_mod.MODE_RULES, False)[1]}
    assert rows["Governing law"][1:3] == ["-", "Not found"]


def test_ai_mode_without_a_model_does_not_run(page, svc_for, admin, add_doc, engine):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    page.extract_text(admin.user_id, c.id)
    page.analyse(admin.user_id, c.id, ui_mod.MODE_AI, True)
    assert ExtractionService(engine, admin).latest_run(c.id) is None


def test_external_ai_needs_the_confirmation_tick_in_the_ui(page, monkeypatch, svc_for, admin, add_doc, engine):
    llm = FakeLLM(["{}"], location="external")
    monkeypatch.setattr(ui_mod, "describe_model", lambda: ("model", llm))
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    page.extract_text(admin.user_id, c.id)
    page.analyse(admin.user_id, c.id, ui_mod.MODE_AI, False)
    assert llm.calls == [] and ExtractionService(engine, admin).latest_run(c.id) is None
    page.analyse(admin.user_id, c.id, ui_mod.MODE_AI, True)
    assert len(llm.calls) == 1 and ExtractionService(engine, admin).latest_run(c.id).model == "fake-model"


def test_selection_does_not_leak_across_users_or_sign_out(page, svc_for, bob, carol, add_doc):
    c = add_doc(svc_for(bob), [SAMPLE_PAGES[0] + f"\n{CANARY}"], title="Secret", visibility="private")
    page.extract_text(bob.user_id, c.id)
    page.analyse(bob.user_id, c.id, ui_mod.MODE_RULES, False)
    ok = page.refresh(bob.user_id, c.id)
    assert "Document:" in ok[2]
    for who in (carol.user_id, None):  # another user, and signed out
        out = page.refresh(who, c.id)
        assert out[0]["value"] is None and CANARY not in str(out) and out[3][0][0] == ""  # no fields shown
    # direct handler calls with a forged contract id show nothing either
    for call in (lambda: page.on_select(carol.user_id, c.id), lambda: page.analyse(carol.user_id, c.id, ui_mod.MODE_RULES, False),
                 lambda: page.ask(carol.user_id, c.id, "termination", ui_mod.MODE_RULES, False)):
        assert CANARY not in str(call())


# ------------------------------------------------------------------ field review ----------------
def test_review_field_through_ui_handler(page, svc_for, admin, add_doc, engine):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    page.extract_text(admin.user_id, c.id)
    page.analyse(admin.user_id, c.id, ui_mod.MODE_RULES, False)
    # Find the governing law field ID from the table
    ext = ExtractionService(engine, admin)
    fields = ext.list_fields(c.id)
    gl = next(f for f in fields if f.key == "governing_law")
    assert gl.review_status == "unreviewed"
    # Accept it through the UI handler
    out = page.submit_review(admin.user_id, c.id, gl.id, "accepted", "")
    assert "accepted" in str(out[1])  # the fields table now shows "(accepted)"
    # Verify via the service layer
    reviewed = next(f for f in ext.list_fields(c.id) if f.key == "governing_law")
    assert reviewed.review_status == "accepted"


def test_review_reject_then_qa_uses_extractive_instead(page, svc_for, admin, add_doc, engine):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    page.extract_text(admin.user_id, c.id)
    page.analyse(admin.user_id, c.id, ui_mod.MODE_RULES, False)
    ext = ExtractionService(engine, admin)
    np_ = next(f for f in ext.list_fields(c.id) if f.key == "notice_period_days")
    page.submit_review(admin.user_id, c.id, np_.id, "rejected", "")
    qa = QAService(engine, admin)
    a = qa.ask(c.id, "What is the termination notice period?")
    assert a.mode == "extractive"  # rejected field is not used


def test_review_correct_stores_new_value(page, svc_for, admin, add_doc, engine):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    page.extract_text(admin.user_id, c.id)
    page.analyse(admin.user_id, c.id, ui_mod.MODE_RULES, False)
    ext = ExtractionService(engine, admin)
    cv = next(f for f in ext.list_fields(c.id) if f.key == "contract_value")
    page.submit_review(admin.user_id, c.id, cv.id, "corrected", "250000")
    corrected = next(f for f in ext.list_fields(c.id) if f.key == "contract_value")
    assert corrected.review_status == "corrected"
    assert "250" in corrected.display_value  # the corrected value is shown


# ------------------------------------------------------------------ model adapter --------------
class FakeManager:
    def __init__(self, spec, reply='{"x": 1}'):
        self._spec, self._reply, self.seen = spec, reply, []

    def get_default_name(self):
        return "m1"

    def info(self):
        return {"m1": {"spec": self._spec, "default": True}}

    def get(self, name):
        def model(messages):
            self.seen.append(messages)
            return types.SimpleNamespace(text=self._reply)
        return model


@pytest.mark.parametrize("spec,where", [
    ({"__type__": "kotaemon.llms.ChatOpenAI", "base_url": "http://localhost:11434/v1", "model": "llama"}, "local"),
    ({"__type__": "kotaemon.llms.ChatOpenAI", "model": "gpt-4o-mini"}, "external"),
    ({"__type__": "kotaemon.llms.LCAnthropicChat", "model": "claude"}, "external"),
    ({"__type__": "something.Unknown"}, "unknown"),
])
def test_model_adapter_classifies_location_without_exposing_keys(spec, where):
    spec = {**spec, "api_key": "sk-SHOULD-NEVER-APPEAR-1234567890"}
    llm = KotaemonLLM(manager=FakeManager(spec))
    assert llm.location == where and "sk-SHOULD" not in repr(vars(llm))


def test_model_adapter_calls_the_configured_model_with_system_and_user_messages():
    mgr = FakeManager({"__type__": "kotaemon.llms.ChatOpenAI", "base_url": "http://127.0.0.1:8000"})
    out = KotaemonLLM(manager=mgr).complete("SYS", "USER")
    assert out == '{"x": 1}' and [m.content for m in mgr.seen[0]] == ["SYS", "USER"]


# ------------------------------------------------------------------ database upgrade -----------
def test_existing_phase1_database_gains_phase2_tables_without_touching_data(engine, svc_for, bob, add):
    from dealwise.db import MIGRATION_TABLE, init_db
    from dealwise.db.models import ContractDocument

    v = add(svc_for(bob), "Keep", "V")
    for t in ("dw_risk_flag", "dw_extracted_field", "dw_extraction_run", "dw_document_page", "dw_document"):
        with engine.begin() as c:
            c.execute(text(f"DROP TABLE {t}"))
    assert "dw_document" not in sa_inspect(engine).get_table_names()  # a pure Phase 1 database
    init_db(engine)  # what start-up does
    names = set(sa_inspect(engine).get_table_names())
    assert {"dw_document", "dw_document_page", "dw_extraction_run", "dw_extracted_field", "dw_risk_flag"} <= names
    assert svc_for(bob).get(v.id).c.title == "Keep"
    assert ContractDocument.__tablename__ == "dw_document"
    with engine.connect() as conn:
        versions = [r[0] for r in conn.execute(text(f"SELECT version FROM {MIGRATION_TABLE} ORDER BY version"))]
    assert versions == [1, 2]


def test_database_rejects_invalid_evidence_status_and_review_values(engine, svc_for, bob, add):
    from dealwise.db.models import ExtractedField, ExtractionRun
    from sqlalchemy.exc import IntegrityError
    from sqlmodel import Session

    v = add(svc_for(bob), "A", "V")
    with Session(engine) as s:
        run = ExtractionRun(contract_id=v.id)
        s.add(run)
        s.commit()
        s.add(ExtractedField(contract_id=v.id, run_id=run.id, field_key="x", status="verified-by-magic"))
        with pytest.raises(IntegrityError):
            s.commit()


# ------------------------------------------------------------------ isolation inventory ---------
def test_every_phase2_service_method_refuses_strangers_identically(svc_for, intel, engine, root, bob, carol, add_doc):
    c = add_doc(svc_for(bob), SAMPLE_PAGES, title="Secret", visibility="private")
    intel(bob)[0].ingest(c.id)
    intel(bob)[1].run(c.id)
    fid = intel(bob)[1].list_fields(c.id)[0].id
    ing, ext, qa = intel(carol)
    calls = {
        (IngestionService, "ingest"): lambda: ing.ingest(c.id),
        (IngestionService, "get_document"): lambda: ing.get_document(c.id),
        (IngestionService, "get_pages"): lambda: ing.get_pages(c.id),
        (ExtractionService, "run"): lambda: ext.run(c.id),
        (ExtractionService, "list_fields"): lambda: ext.list_fields(c.id),
        (ExtractionService, "list_risks"): lambda: ext.list_risks(c.id),
        (ExtractionService, "latest_run"): lambda: ext.latest_run(c.id),
        (ExtractionService, "review_field"): lambda: ext.review_field(c.id, fid, "accepted"),
        (QAService, "ask"): lambda: qa.ask(c.id, "What is the governing law?"),
    }
    public = {(cls, n) for cls in (IngestionService, ExtractionService, QAService)
              for n, f in inspect.getmembers(cls, inspect.isfunction)
              if not n.startswith("_") and "contract_id" in inspect.signature(f).parameters}
    assert public == set(calls), f"Phase 2 method without an isolation test: {public ^ set(calls)}"
    for key, call in calls.items():
        with pytest.raises(NotFound) as e:
            call()
        assert str(e.value) == "Contract not found.", key


def test_intelligence_code_never_logs_or_audits_document_text():
    """Static guard: no f-string/%-format log call in the intelligence package interpolates text."""
    import ast
    from pathlib import Path

    import dealwise.intelligence as pkg

    bad = []
    for path in Path(pkg.__file__).parent.glob("*.py"):
        for n in ast.walk(ast.parse(path.read_text())):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("info", "warning", "error", "debug", "exception"):
                src = ast.unparse(n)
                if any(w in src for w in ("text", "excerpt", "page.", "pg.", "question", "quote")):
                    bad.append(f"{path.name}: {src[:80]}")
    assert bad == []
