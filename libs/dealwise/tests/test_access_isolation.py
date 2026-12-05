"""Isolation of DealWise contracts from the inherited Kotaemon workspace.

Hiding a tab is not access control, so these tests check the properties that actually matter:
DealWise code never touches the shared upstream index, and the tab policy is the documented one.
"""

import ast
from pathlib import Path

import dealwise
from dealwise.ui.tabs import initial_visibility, tab_visible

PKG = Path(dealwise.__file__).parent
LEGACY = {"chat-tab", "indices-tab", "index-1-tab"}


# ---- the inherited index must stay a separate silo ----------------------------------------
def test_dealwise_never_imports_the_upstream_file_index():
    """Contract content must never be written to (or read through) the shared Kotaemon index."""
    forbidden_prefixes = ("ktem.index", "kotaemon.indices", "ktem.reasoning", "ktem.pages.chat")
    offenders = []
    for path in PKG.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            offenders += [f"{path.relative_to(PKG)}: {n}" for n in names if n.startswith(forbidden_prefixes)]
    assert offenders == [], f"DealWise must not use the shared upstream index: {offenders}"


def test_dealwise_tables_are_separate_from_upstream_index_tables(engine):
    from sqlalchemy import inspect

    tables = set(inspect(engine).get_table_names())
    assert {t for t in tables if t.startswith("dw_")} >= {"dw_contract", "dw_vendor", "dw_audit_log"}
    assert not any(t.startswith("index__") for t in tables)  # upstream index tables are not created or used


# ---- tab policy ---------------------------------------------------------------------------
def test_legacy_tabs_hidden_by_default_for_every_signed_in_user():
    for admin in (True, False):
        for key in LEGACY:
            assert tab_visible(key, is_admin=admin, legacy_keys=LEGACY, legacy_enabled=False) is False


def test_legacy_tabs_shown_only_when_explicitly_enabled():
    assert tab_visible("chat-tab", is_admin=False, legacy_keys=LEGACY, legacy_enabled=True) is True


def test_disabled_legacy_workspace_is_not_just_hidden_in_ktem_main():
    """The DealWise flag must gate component construction, so no hidden Gradio
    chat/file endpoint exists to invoke directly."""
    main = PKG.parents[1] / "ktem" / "ktem" / "main.py"
    source = main.read_text(encoding="utf-8")
    assert "build_legacy_workspace = not DEALWISE_ENABLED or LEGACY_WORKSPACE" in source
    assert "if build_legacy_workspace:" in source


def test_dealwise_tabs_and_resources_policy():
    for key in ("dw-overview-tab", "dw-contracts-tab", "dw-vendors-tab", "dw-security-tab", "settings-tab", "help-tab"):
        assert tab_visible(key, is_admin=False, legacy_keys=LEGACY, legacy_enabled=False) is True
    assert tab_visible("resources-tab", is_admin=False, legacy_keys=LEGACY, legacy_enabled=False) is False
    assert tab_visible("resources-tab", is_admin=True, legacy_keys=LEGACY, legacy_enabled=False) is True
    assert tab_visible("login-tab", is_admin=True, legacy_keys=LEGACY, legacy_enabled=True) is False


def test_initial_visibility_before_sign_in():
    assert initial_visibility(user_management=True, legacy=False, legacy_enabled=False) is False
    assert initial_visibility(user_management=False, legacy=True, legacy_enabled=False) is False  # single-user mode too
    assert initial_visibility(user_management=False, legacy=True, legacy_enabled=True) is True
    assert initial_visibility(user_management=False, legacy=False, legacy_enabled=False) is True


def test_legacy_flag_defaults_to_off_and_reads_env(monkeypatch):
    from dealwise import config

    monkeypatch.delenv("DEALWISE_LEGACY_WORKSPACE", raising=False)
    assert config.legacy_workspace_enabled() is False
    monkeypatch.setenv("DEALWISE_LEGACY_WORKSPACE", "true")
    assert config.legacy_workspace_enabled() is True


# ---- every service entry point that takes a contract id refuses strangers -----------------
def test_every_contract_scoped_service_method_hides_private_contracts(svc_for, bob, carol, add, tmp_path):
    """A private contract must look exactly like a missing one through every public method."""
    from dealwise.services import NotFound

    c = add(svc_for(bob), "Secret", "Hidden", visibility="private", start_date="2024-01-01")
    other = svc_for(carol)
    calls = {
        "get": lambda: other.get(c.id),
        "lineage": lambda: other.lineage(c.id),
        "active_version_on": lambda: other.active_version_on(c.id, __import__("datetime").date(2024, 6, 1)),
        "update_contract": lambda: other.update_contract(c.id, {"title": "x"}),
        "set_lineage": lambda: other.set_lineage(c.id, "original", None),
        "delete_contract": lambda: other.delete_contract(c.id),
        "export_file": lambda: other.export_file(c.id, tmp_path),
    }
    import inspect

    public = {n for n, f in inspect.getmembers(type(other), inspect.isfunction)
              if not n.startswith("_") and "contract_id" in inspect.signature(f).parameters}
    assert public == set(calls), f"new contract-scoped method without an isolation test: {public ^ set(calls)}"
    for name, call in calls.items():
        try:
            call()
        except NotFound as e:
            assert str(e) == "Contract not found."
        else:
            raise AssertionError(f"{name} did not refuse a stranger")
