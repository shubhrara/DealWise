"""UI callback regression tests: Gradio SelectData handling and stale-detail reconciliation.

These use the REAL ``gradio.SelectData`` class (Gradio 4.39), not a look-alike, so an
API change in Gradio fails here instead of in the browser.
"""

import ast
import types
from pathlib import Path

import gradio as gr
import pandas as pd
import pytest
from dealwise.services import ContractFilters, VendorService
from dealwise.ui import common
from dealwise.ui import contracts as contracts_ui
from dealwise.ui import vendors as vendors_ui

UI_DIR = Path(contracts_ui.__file__).parent


def select(row, col=0, value="x"):
    """A real Gradio SelectData as the Dataframe component produces it."""
    return gr.SelectData(None, {"index": [row, col], "value": value, "selected": True})


@pytest.fixture()
def ui(monkeypatch, engine, root):
    for mod in (common, contracts_ui, vendors_ui):
        monkeypatch.setattr(mod, "get_engine", lambda: engine)
    monkeypatch.setattr("dealwise.config.storage_root", lambda base=None: root)
    app = types.SimpleNamespace(f_user_management=True)
    cp = contracts_ui.ContractsPage.__new__(contracts_ui.ContractsPage)
    vp = vendors_ui.VendorsPage.__new__(vendors_ui.VendorsPage)
    cp._app = vp._app = app
    return types.SimpleNamespace(contracts=cp, vendors=vp)


# ======================= A. Gradio SelectData API =============================
def test_gradio_selectdata_contract_has_no_row_value():
    """Pins the facts the callbacks rely on. If Gradio changes, this fails first."""
    e = select(2, 1, "cell")
    assert hasattr(e, "index") and hasattr(e, "value") and hasattr(e, "selected")
    assert e.index == [2, 1] and e.value == "cell" and e.selected is True
    assert not hasattr(e, "row_value"), "row_value is not part of Gradio 4.39's SelectData"


def test_no_dealwise_code_reads_row_value():
    hits = [str(p) for p in UI_DIR.rglob("*.py") if "row_value" in p.read_text().replace("``row_value``", "")
            .replace("no ``row_value``", "").split('"""')[0] + "".join(p.read_text().split('"""')[2::2])]
    assert hits == [], f"row_value used in: {hits}"


def test_every_selectdata_callback_is_covered_by_these_tests():
    """Adding a new SelectData callback must be a conscious decision with a test."""
    found = set()
    for path in UI_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.FunctionDef):
                for a in node.args.args:
                    if a.annotation is not None and "SelectData" in ast.unparse(a.annotation):
                        found.add(f"{path.stem}.{node.name}")
    assert found == {"contracts.open_detail", "vendors.open_detail", "intelligence.on_field_click"}


def _vendor_table(vs_list):
    return pd.DataFrame([[s.id[:8], s.name, "", "", ""] for s in vs_list],
                        columns=vendors_ui.HEADERS)


def test_vendor_click_opens_the_clicked_vendor_even_when_table_is_sorted(ui, svc_for, admin, engine, add):
    s = svc_for(admin)
    add(s, "c1", "Alpha Industries")
    add(s, "c2", "Zulu Industries")
    items = VendorService(engine, admin).list()  # alphabetical: Alpha, Zulu
    mapping = {i.id[:8]: i.id for i in items}
    shown_sorted_desc = _vendor_table(list(reversed(items)))  # user sorted the column: Zulu is row 0
    out = ui.vendors.open_detail(select(0), shown_sorted_desc, mapping, admin.user_id)
    assert out[0]["visible"] is True and out[3] == "Zulu Industries"
    out = ui.vendors.open_detail(select(1, 3), shown_sorted_desc, mapping, admin.user_id)
    assert out[3] == "Alpha Industries"


def test_contract_click_opens_the_clicked_contract_even_when_table_is_sorted(ui, svc_for, admin, add):
    s = svc_for(admin)
    a = add(s, "Alpha Agreement", "V1")
    z = add(s, "Zulu Agreement", "V2")
    table = pd.DataFrame([[z.id[:8], "Zulu Agreement"], [a.id[:8], "Alpha Agreement"]], columns=["Ref", "Title"])
    mapping = {a.id[:8]: a.id, z.id[:8]: z.id}
    out = ui.contracts.open_detail(select(0), table, mapping, admin.user_id)
    assert out[1] == z.id and out[3] == "Zulu Agreement"
    out = ui.contracts.open_detail(select(1), table, mapping, admin.user_id)
    assert out[1] == a.id


@pytest.mark.parametrize("table", [[["", ""]], [], None])
def test_clicking_the_blank_placeholder_row_clears_the_panel(ui, admin, table):
    assert ui.vendors.open_detail(select(0), table, {}, admin.user_id)[0]["visible"] is False
    out = ui.contracts.open_detail(select(0), table, {}, admin.user_id)
    assert out[0]["visible"] is False and out[1] is None and len(out) == contracts_ui.N_DETAIL_OUTPUTS


def test_click_on_a_record_the_user_cannot_see_opens_nothing(ui, svc_for, bob, carol, add, engine):
    c = add(svc_for(bob), "Secret", "Hidden Vendor", visibility="private")
    table = pd.DataFrame([[c.id[:8], "Secret"]], columns=["Ref", "Title"])
    out = ui.contracts.open_detail(select(0), table, {c.id[:8]: c.id}, carol.user_id)  # forged mapping
    assert out[0]["visible"] is False and out[1] is None
    vid = c.c.vendor_id
    vt = pd.DataFrame([[vid[:8], "Hidden Vendor"]], columns=["Ref", "Vendor"])
    assert ui.vendors.open_detail(select(0), vt, {vid[:8]: vid}, carol.user_id)[0]["visible"] is False


# ================= B. stale details after the result set changes ===============
def _opened_vendor(ui, svc_for, admin, engine, add):
    s = svc_for(admin)
    a = add(s, "c1", "Alpha Industries")
    add(s, "c2", "Beta Industries")
    return a.c.vendor_id


def test_vendor_details_cleared_when_search_filters_the_selected_vendor_out(ui, svc_for, admin, engine, add):
    vid = _opened_vendor(ui, svc_for, admin, engine, add)
    out = ui.vendors.refresh(admin.user_id, "beta", vid)
    table, mapping, info = out[0], out[1], out[2]
    detail = out[5:]
    assert detail[0]["visible"] is False and detail[1] is None and list(detail[2:6]) == ["", "", "", ""]
    assert [r[1] for r in table] == ["Beta Industries"] and vid[:8] not in mapping


def test_vendor_details_kept_and_reloaded_when_still_in_results(ui, svc_for, admin, engine, add):
    vid = _opened_vendor(ui, svc_for, admin, engine, add)
    VendorService(engine, admin).update(vid, name="Alpha Global Industries")  # renamed elsewhere
    detail = ui.vendors.refresh(admin.user_id, "alpha", vid)[5:]
    assert detail[0]["visible"] is True and detail[1] == vid and detail[3] == "Alpha Global Industries"


def test_zero_result_search_clears_details_and_says_so(ui, svc_for, admin, engine, add):
    vid = _opened_vendor(ui, svc_for, admin, engine, add)
    out = ui.vendors.refresh(admin.user_id, "no-such-vendor", vid)
    assert out[2] == "No vendors match." and out[5:][0]["visible"] is False and out[6] is None
    assert out[0] == [[""] * len(vendors_ui.HEADERS)]  # one blank row (Gradio 4 cannot render zero rows)


def test_clearing_the_search_does_not_resurrect_a_cleared_selection(ui, svc_for, admin, engine, add):
    vid = _opened_vendor(ui, svc_for, admin, engine, add)
    cleared = ui.vendors.refresh(admin.user_id, "beta", vid)
    assert cleared[6] is None
    again = ui.vendors.refresh(admin.user_id, "", cleared[6])  # state is now None
    assert again[5:][0]["visible"] is False


def test_vendor_details_cleared_after_the_vendor_is_merged_away(ui, svc_for, admin, engine, add):
    s = svc_for(admin)
    a = add(s, "c1", "Dup One")
    b = add(s, "c2", "Dup Two", force_new_vendor=True)
    VendorService(engine, admin).merge(b.c.vendor_id, a.c.vendor_id)
    out = ui.vendors.refresh(admin.user_id, "", b.c.vendor_id)
    assert out[5:][0]["visible"] is False and out[6] is None


def test_details_do_not_survive_sign_out_or_a_different_user(ui, svc_for, bob, carol, engine, add):
    c = add(svc_for(bob), "Secret", "Hidden Vendor", visibility="private")
    vid = c.c.vendor_id
    assert ui.vendors.refresh(bob.user_id, "", vid)[5:][0]["visible"] is True
    signed_out = ui.vendors.refresh(None, "", vid)
    assert signed_out[5:][0]["visible"] is False and signed_out[6] is None
    other_user = ui.vendors.refresh(carol.user_id, "", vid)  # carol cannot see this vendor
    assert other_user[5:][0]["visible"] is False and other_user[6] is None


def _contract_filters(**kw):
    base = dict(search="", vendor="", category="All", department="All", status="All",
                expiring="Any time", view="Current agreements", sort="Recently updated")
    base.update(kw)
    return base


def _list(ui, user, selected, **kw):
    f = _contract_filters(**kw)
    return ui.contracts.list_contracts(user.user_id, f["search"], f["vendor"], f["category"],
                                       f["department"], f["status"], f["expiring"], f["view"], f["sort"], selected)


def test_contract_details_cleared_when_filtered_out(ui, svc_for, admin, add):
    s = svc_for(admin)
    a = add(s, "Cloud Hosting", "V1")
    add(s, "Office Cleaning", "V2")
    out = _list(ui, admin, a.id, search="cleaning")
    detail = out[10:]
    assert len(detail) == contracts_ui.N_DETAIL_OUTPUTS
    assert detail[0]["visible"] is False and detail[1] is None and detail[2] == ""
    assert detail[3:3 + len(contracts_ui.FORM_FIELDS)][0] == ""  # title field blanked
    assert detail[-2]["visible"] is False  # download link removed too


def test_contract_details_left_alone_while_still_in_results(ui, svc_for, admin, add):
    a = add(svc_for(admin), "Cloud Hosting", "V1")
    detail = _list(ui, admin, a.id, search="cloud")[10:]
    assert all(d == {"__type__": "update"} for d in detail)  # untouched: unsaved edits survive


def test_contract_details_cleared_after_delete_and_on_user_change(ui, svc_for, bob, carol, add):
    c = add(svc_for(bob), "Secret", "V", visibility="private")
    assert _list(ui, bob, c.id)[10:][0] == {"__type__": "update"}
    assert _list(ui, carol, c.id)[10:][1] is None  # a different user: panel reset
    assert _list(ui, type("U", (), {"user_id": None}), c.id)[10:][1] is None  # signed out
    svc_for(bob).delete_contract(c.id)
    assert _list(ui, bob, c.id)[10:][1] is None


def test_switching_to_all_documents_view_keeps_amendment_selection_only_if_listed(ui, svc_for, admin, add):
    s = svc_for(admin)
    o = add(s, "MSA", "V", start_date="2024-01-01")
    a = add(s, "Amd", "V", relation_type="amendment", parent_contract_id=o.id, signed_date="2024-02-01")
    assert _list(ui, admin, a.id, view="All documents (incl. amendments, superseded)")[10:][1] != None  # noqa: E711
    assert _list(ui, admin, a.id, view="Current agreements")[10:][1] is None  # amendment not in this view


def test_selection_rule_helper():
    assert common.selection_is_current("a", ["a", "b"]) is True
    assert common.selection_is_current("c", ["a", "b"]) is False
    assert common.selection_is_current(None, ["a"]) is False and common.selection_is_current("", ["a"]) is False
    assert ContractFilters().search == ""  # import sanity
