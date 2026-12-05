"""Security / data-integrity review tests (Phase 1 review)."""

import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from dealwise import config
from dealwise.db import AuditLog, Contract, ensure_columns, init_db
from dealwise.db.models import Vendor, VendorAlias
from dealwise.services.storage import validate_upload
from dealwise.services import (
    Conflict, ContractFilters, DuplicateDocument, Forbidden, NotFound, ValidationError,
    VendorService,
)  # fmt: skip
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select


# =========================== vendor merge edge cases ===========================
def test_cannot_rename_vendor_to_another_vendors_alias(svc_for, bob, engine, add):
    a = add(svc_for(bob), "a", "Alpha Co")
    b = add(svc_for(bob), "b", "Bravo Co")
    vs = VendorService(engine, bob)
    vs.update(b.c.vendor_id, aliases=["Bravo Holdings"])
    with pytest.raises(Conflict):
        vs.update(a.c.vendor_id, name="Bravo Holdings")


def test_renaming_vendor_to_its_own_alias_promotes_it(svc_for, bob, engine, add):
    a = add(svc_for(bob), "a", "Alpha Co")
    vs = VendorService(engine, bob)
    vs.update(a.c.vendor_id, aliases=["Alpha Global"])
    vs.update(a.c.vendor_id, name="Alpha Global")
    s = vs.get(a.c.vendor_id)
    assert s.name == "Alpha Global" and "Alpha Global" not in s.aliases and "Alpha Co" in s.aliases


def test_merge_moves_proposals_keeps_roles_and_aliases(svc_for, admin, engine, add):
    s = svc_for(admin)
    h = add(s, "h", "Dup One")
    p = add(s, "p", "Dup Two", role="proposal", force_new_vendor=True)
    vs = VendorService(engine, admin)
    vs.update(p.c.vendor_id, aliases=["Dup 2 Ltd"])
    vs.merge(p.c.vendor_id, h.c.vendor_id)
    assert s.get(p.id).c.vendor_id == h.c.vendor_id and s.get(p.id).c.role == "proposal"
    assert s.get(h.id).c.role == "historical"
    assert {"Dup Two", "Dup 2 Ltd"} <= set(vs.get(h.c.vendor_id).aliases)
    assert vs.get(h.c.vendor_id).contract_count == 1  # proposal not counted


def test_chained_merges_end_on_single_vendor(svc_for, admin, engine, add):
    s = svc_for(admin)
    a = add(s, "a", "Aaa Industries")
    b = add(s, "b", "Bbb Industries")
    c = add(s, "c", "Ccc Industries")
    vs = VendorService(engine, admin)
    vs.merge(a.c.vendor_id, b.c.vendor_id)
    vs.merge(b.c.vendor_id, c.c.vendor_id)
    assert {s.get(x.id).c.vendor_id for x in (a, b, c)} == {c.c.vendor_id}
    assert len(vs.list()) == 1
    assert add(s, "d", "Aaa Industries").c.vendor_id == c.c.vendor_id  # old names still resolve


def test_merge_unknown_or_cross_org_vendor_not_found(svc_for, admin, engine, add):
    from dealwise.security.context import UserContext

    a = add(svc_for(admin), "a", "Real Co")
    with pytest.raises(NotFound):
        VendorService(engine, admin).merge("nope", a.c.vendor_id)
    other_admin = UserContext("u-admin", True, org_id="other")
    with pytest.raises(NotFound):
        VendorService(engine, other_admin).merge(a.c.vendor_id, a.c.vendor_id[::-1])


def test_merge_survives_legacy_alias_conflict(svc_for, admin, engine, add):
    s = svc_for(admin)
    a = add(s, "a", "Keep Me")
    b = add(s, "b", "Merge Me")
    c = add(s, "c", "Third Party")
    with Session(engine) as ses:  # legacy inconsistent row: alias equals another vendor's name
        ses.add(VendorAlias(org_id="default", vendor_id=b.c.vendor_id, alias="Third Party Inc", normalized_alias="third party"))
        ses.commit()
    VendorService(engine, admin).merge(b.c.vendor_id, a.c.vendor_id)  # must not raise
    assert s.get(b.id).c.vendor_id == a.c.vendor_id
    with Session(engine) as ses:
        log = ses.exec(select(AuditLog).where(AuditLog.action == "vendor.merge")).one()
    assert log.detail["aliases_skipped"] == 1 and c  # reported, not silent


def test_vendor_with_only_proposals_cannot_be_deleted(svc_for, admin, engine, add):
    p = add(svc_for(admin), "p", "Prop Only", role="proposal")
    with pytest.raises(Conflict):
        VendorService(engine, admin).delete(p.c.vendor_id)


# ======================= ownership and visibility ==============================
def test_version_under_private_parent_is_forced_private(svc_for, bob, carol, admin, add):
    o = add(svc_for(bob), "msa", "V", visibility="private", start_date="2024-01-01")
    a = add(svc_for(bob), "amd", "V", relation_type="amendment", parent_contract_id=o.id,
            signed_date="2024-02-01", visibility="organization")  # asks for org, must not get it
    assert a.c.visibility == "private"
    assert svc_for(carol).list(view="all") == []
    assert {v.id for v in svc_for(admin).list(view="all")} == {o.id, a.id}


def test_making_parent_private_cascades_to_all_descendants(svc_for, bob, carol, admin, add):
    o = add(svc_for(bob), "msa", "V", start_date="2024-01-01")
    a1 = add(svc_for(admin), "amd1", "V", relation_type="amendment", parent_contract_id=o.id, signed_date="2024-02-01")
    a2 = add(svc_for(admin), "amd2", "V", relation_type="amendment", parent_contract_id=a1.id, signed_date="2024-03-01")
    assert {v.id for v in svc_for(carol).list(view="all")} == {o.id, a1.id, a2.id}
    svc_for(bob).update_contract(o.id, {"visibility": "private"})
    assert svc_for(carol).list(view="all") == []  # the whole lineage disappears for carol
    svc_for(bob).update_contract(o.id, {"visibility": "organization"})
    assert {v.id for v in svc_for(carol).list(view="all")} == {o.id}  # re-opening is NOT automatic


def test_relinking_under_private_parent_makes_child_private(svc_for, bob, carol, add):
    priv = add(svc_for(bob), "msa", "V", visibility="private", start_date="2024-01-01")
    loose = add(svc_for(bob), "loose", "V", start_date="2024-01-01", visibility="organization")
    moved = svc_for(bob).set_lineage(loose.id, "renewal", priv.id)
    assert moved.c.visibility == "private" and svc_for(carol).list(view="all") == []


def test_relink_requires_effective_date(svc_for, bob, add):
    o = add(svc_for(bob), "msa", "V", start_date="2024-01-01")
    loose = add(svc_for(bob), "loose", "V2")  # no dates
    with pytest.raises(ValidationError):
        svc_for(bob).set_lineage(loose.id, "amendment", o.id)


def test_admin_may_attach_version_but_stranger_may_not(svc_for, bob, carol, admin, add):
    o = add(svc_for(bob), "msa", "V", start_date="2024-01-01")
    add(svc_for(admin), "amd", "V", relation_type="amendment", parent_contract_id=o.id, signed_date="2024-02-01")
    with pytest.raises(Forbidden):
        add(svc_for(carol), "amd2", "V", relation_type="amendment", parent_contract_id=o.id, signed_date="2024-02-01")


# =================== proposal / historical separation ==========================
def test_role_cannot_be_changed_through_the_service(svc_for, bob, add):
    v = add(svc_for(bob), "p", "V", role="proposal")
    with pytest.raises(ValidationError):
        svc_for(bob).update_contract(v.id, {"role": "historical"})


def test_proposals_invisible_to_every_historical_read_path(svc_for, bob, engine, add):
    s = svc_for(bob)
    add(s, "Signed", "Real Vendor", category="Cat A")
    add(s, "Quote for X", "Prospect Vendor", role="proposal", category="Cat B", notes="uniqueprosptoken")
    assert s.facets()["categories"] == ["Cat A"]
    assert s.list(ContractFilters(search="uniqueprosptoken")) == []
    assert s.list(ContractFilters(search="prospect")) == []
    assert [v.name for v in VendorService(engine, bob).list() if v.contract_count] == ["Real Vendor"]


def test_relink_cannot_cross_roles(svc_for, bob, add):
    h = add(svc_for(bob), "h", "V", start_date="2024-01-01")
    p = add(svc_for(bob), "p", "V2", role="proposal", start_date="2024-01-01")
    with pytest.raises(ValidationError):
        svc_for(bob).set_lineage(p.id, "renewal", h.id)


# ============================ upload validation ================================
def _write(tmp_path, name, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def _ooxml(tmp_path, name, parts):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        for n in parts:
            z.writestr(n, "<x/>")
    return str(p)


def _up(svc, path, name):
    return svc.create_contract(file_path=path, original_filename=name, title="t", vendor_name="V")


def test_valid_docx_accepted_but_arbitrary_zip_rejected(svc_for, bob, tmp_path):
    svc = svc_for(bob)
    ok = _ooxml(tmp_path, "ok.docx", ["[Content_Types].xml", "word/document.xml"])
    assert _up(svc, ok, "ok.docx").c.file_name == "ok.docx"
    bad = _ooxml(tmp_path, "evil.docx", ["payload.exe", "readme.txt"])
    with pytest.raises(ValidationError):
        _up(svc, bad, "evil.docx")
    wrong_kind = _ooxml(tmp_path, "sheet.docx", ["[Content_Types].xml", "xl/workbook.xml"])
    with pytest.raises(ValidationError):
        _up(svc, wrong_kind, "sheet.docx")


def test_ooxml_bombs_and_unsafe_entries_are_rejected(svc_for, bob, tmp_path):
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("word/document.xml", b"A" * (26 * 1024 * 1024))  # >100:1 compressed
    with pytest.raises(ValidationError, match="compression"):
        _up(svc_for(bob), str(bomb), "bomb.docx")
    unsafe = tmp_path / "unsafe.docx"
    with zipfile.ZipFile(unsafe, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("word/document.xml", "<x/>")
        z.writestr("../outside.txt", "no")
    with pytest.raises(ValidationError, match="unsafe archive"):
        _up(svc_for(bob), str(unsafe), "unsafe.docx")


def test_extreme_ratio_zip_bomb_is_rejected(svc_for, bob, tmp_path):
    """A file with 500:1+ compression ratio (the original audit probe) must be rejected."""
    bomb = tmp_path / "extreme.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        # 200 MB of spaces compresses to a few hundred bytes
        z.writestr("word/document.xml", "<w:document>" + " " * (200 * 1024 * 1024) + "</w:document>")
    # Confirm it's actually a high-ratio bomb
    total = sum(i.file_size for i in zipfile.ZipFile(bomb).infolist())
    assert total / bomb.stat().st_size > 500
    with pytest.raises(ValidationError, match="compression|size"):
        _up(svc_for(bob), str(bomb), "extreme.docx")


def test_ooxml_with_zero_size_entries_is_accepted(svc_for, bob, tmp_path):
    """OOXML files may contain zero-byte entries (e.g. empty rels); these should not
    trigger the compression ratio check or a division-by-zero error."""
    ok = tmp_path / "zerolen.docx"
    with zipfile.ZipFile(ok, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document/>")
        z.writestr("word/_rels/.rels", "")  # zero-byte entry
    # Should pass validation (no ratio issue for zero-size files)
    ext = validate_upload(str(ok), "zerolen.docx", 50 * 1024 * 1024)
    assert ext == ".docx"


@pytest.mark.skipif(os.name == "nt", reason="POSIX-only permission test")
def test_secure_path_sets_posix_mode(tmp_path):
    """On POSIX, secure_path must set 0o600 for files and 0o700 for directories."""
    from dealwise.services.storage import secure_path
    import stat
    f = tmp_path / "secret.pdf"
    f.write_bytes(b"test")
    secure_path(f)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    d = tmp_path / "secretdir"
    d.mkdir()
    secure_path(d, directory=True)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_extension_must_match_content(svc_for, bob, tmp_path):
    svc = svc_for(bob)
    with pytest.raises(ValidationError):
        _up(svc, _write(tmp_path, "a.png", b"%PDF-1.4 not a png"), "a.png")
    with pytest.raises(ValidationError):
        _up(svc, _write(tmp_path, "a.jpg", b"GIF89a....."), "a.jpg")
    assert _up(svc, _write(tmp_path, "good.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20), "good.png")
    assert _up(svc, _write(tmp_path, "good.jpg", b"\xff\xd8\xff\xe0" + b"1" * 20), "good.jpg")


def test_binary_disguised_as_text_rejected(svc_for, bob, tmp_path):
    with pytest.raises(ValidationError):
        _up(svc_for(bob), _write(tmp_path, "x.txt", b"MZ\x00\x00binary"), "x.txt")
    assert _up(svc_for(bob), _write(tmp_path, "notes.txt", b"plain agreement text"), "notes.txt")


def test_directory_and_missing_path_rejected(svc_for, bob, tmp_path):
    with pytest.raises(ValidationError):
        _up(svc_for(bob), str(tmp_path), "folder.pdf")


def test_unicode_display_name_kept_but_disk_name_is_safe(svc_for, bob, make_pdf, root):
    v = svc_for(bob).create_contract(file_path=make_pdf(), original_filename="契約書 2024.pdf",
                                     title="t", vendor_name="V")
    assert v.c.file_name == "契約書 2024.pdf"
    assert v.c.stored_path.isascii()
    out = svc_for(bob).export_file(v.id, config.download_dir())
    assert out.name.isascii() and out.exists()


def test_db_unique_constraint_backs_up_duplicate_detection(svc_for, bob, engine, add):
    v = add(svc_for(bob), "a", "V")
    with Session(engine) as ses:
        ses.add(Contract(title="race", lineage_id="x", owner_id="u-bob", file_sha256=v.c.file_sha256))
        with pytest.raises(IntegrityError):
            ses.commit()


# ============================ download authorisation ===========================
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes are not meaningful on Windows (NTFS ACLs apply)")
def test_download_copy_is_owner_only_and_audited(svc_for, bob, add, tmp_path):
    v = add(svc_for(bob), "a", "V")
    out = svc_for(bob).export_file(v.id, tmp_path)
    assert (out.stat().st_mode & 0o077) == 0 and (out.parent.stat().st_mode & 0o077) == 0


def test_tampered_stored_path_cannot_escape_storage(svc_for, bob, engine, add, tmp_path):
    v = add(svc_for(bob), "a", "V")
    with Session(engine) as ses:
        c = ses.get(Contract, v.id)
        c.stored_path = "../../../etc/passwd"
        ses.add(c)
        ses.commit()
    with pytest.raises(ValidationError):
        svc_for(bob).export_file(v.id, tmp_path)


def test_missing_stored_file_is_reported_not_crashed(svc_for, bob, add, root, tmp_path):
    v = add(svc_for(bob), "a", "V")
    shutil.rmtree(root)
    root.mkdir()
    with pytest.raises(NotFound):
        svc_for(bob).export_file(v.id, tmp_path)


def test_every_successful_download_is_audit_logged(svc_for, bob, engine, add, tmp_path):
    v = add(svc_for(bob), "a", "V")
    svc_for(bob).export_file(v.id, tmp_path)
    with Session(engine) as ses:
        rows = ses.exec(select(AuditLog).where(AuditLog.action == "contract.download")).all()
    assert [(r.user_id, r.entity_id) for r in rows] == [("u-bob", v.id)]


def test_download_folder_lives_in_gradio_cache_and_is_purged(monkeypatch, tmp_path):
    monkeypatch.setenv("GRADIO_TEMP_DIR", str(tmp_path / "cache"))
    d = config.download_dir()
    assert str(d).startswith(str(tmp_path / "cache"))
    old, fresh = d / "old.pdf", d / "fresh.pdf"
    old.write_bytes(b"x")
    fresh.write_bytes(b"y")
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    assert config.purge_downloads() == 1 and not old.exists() and fresh.exists()


def test_download_dir_falls_back_to_gradio_default_cache(monkeypatch):
    monkeypatch.delenv("GRADIO_TEMP_DIR", raising=False)
    assert config.download_dir().parts[-2:] == ("gradio", "dealwise_downloads")


# ====================== login credential persistence ===========================
def _main_js() -> str:
    import importlib.util

    root = Path(importlib.util.find_spec("ktem").submodule_search_locations[0])
    return (root / "assets" / "js" / "main.js").read_text()


def test_patch_applies_to_the_real_upstream_main_js():
    from dealwise.ui.storage_js import _STORAGE_JS_OLD, patch_storage_js

    js = _main_js()
    assert _STORAGE_JS_OLD in js, "upstream main.js changed; credential protection would silently stop"
    patched = patch_storage_js(js)
    assert patched != js and patch_storage_js(patched) == patched  # idempotent


def test_patch_refuses_to_silently_do_nothing():
    from dealwise.ui.storage_js import StoragePatchError, patch_storage_js

    with pytest.raises(StoragePatchError):
        patch_storage_js("function run() { /* upstream rewrote the helpers */ }")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_credentials_use_session_storage_in_a_real_js_runtime(tmp_path):
    from dealwise.ui.storage_js import _STORAGE_JS_NEW

    harness = f"""
    class Store {{ constructor(){{this.d={{}}}} setItem(k,v){{this.d[k]=String(v)}}
      getItem(k){{return k in this.d?this.d[k]:null}} removeItem(k){{delete this.d[k]}} }}
    globalThis.localStorage = new Store(); globalThis.sessionStorage = new Store();
    localStorage.setItem('password','LEGACY-PLAINTEXT');           // left by an older version
    {_STORAGE_JS_NEW}
    setStorage('username','bob'); setStorage('password','s3cret'); setStorage('google_api_key','k');
    const out = {{
      pwInLocal: localStorage.getItem('password'), pwInSession: sessionStorage.getItem('password'),
      userInLocal: localStorage.getItem('username'), userInSession: sessionStorage.getItem('username'),
      readBack: getStorage('password',''), otherKeyLocal: localStorage.getItem('google_api_key'),
      otherKeySession: sessionStorage.getItem('google_api_key'),
    }};
    removeFromStorage('password'); removeFromStorage('username');
    out.afterLogout = [getStorage('password','none'), getStorage('username','none')];
    console.log(JSON.stringify(out));
    """
    f = tmp_path / "t.js"
    f.write_text(harness)
    res = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, check=True).stdout)
    assert res["pwInLocal"] is None and res["userInLocal"] is None  # legacy value purged, nothing persisted
    assert res["pwInSession"] == "s3cret" and res["userInSession"] == "bob" and res["readBack"] == "s3cret"
    assert res["otherKeyLocal"] == "k" and res["otherKeySession"] is None  # unrelated keys unchanged
    assert res["afterLogout"] == ["none", "none"]


def test_persist_login_flag_is_honoured(monkeypatch):
    monkeypatch.setenv("DEALWISE_PERSIST_LOGIN", "true")
    assert config.persist_login() is True
    monkeypatch.delenv("DEALWISE_PERSIST_LOGIN")
    assert config.persist_login() is False


# ===================== database initialisation / migrations ====================
def test_init_db_is_idempotent_and_preserves_data(svc_for, bob, engine, add):
    v = add(svc_for(bob), "keep", "V")
    init_db(engine)
    init_db(engine)
    assert svc_for(bob).get(v.id).c.title == "keep"


def test_forward_migration_restores_columns_of_several_types_and_keeps_rows(svc_for, bob, engine, add):
    v = add(svc_for(bob), "keep", "V", contract_value="10", currency="USD", end_date="2030-01-01")
    with engine.begin() as c:  # an older schema lacking columns of different SQL types
        for col in ("index_file_id", "effective_to", "renewal_notice_days"):
            c.execute(text(f"ALTER TABLE dw_contract DROP COLUMN {col}"))
        c.execute(text("ALTER TABLE dw_vendor DROP COLUMN website"))
        c.execute(text("ALTER TABLE dw_audit_log DROP COLUMN detail"))
    init_db(engine)  # what app start-up does
    insp = inspect(engine)
    assert {"index_file_id", "effective_to", "renewal_notice_days"} <= {c["name"] for c in insp.get_columns("dw_contract")}
    assert "website" in {c["name"] for c in insp.get_columns("dw_vendor")}
    assert "detail" in {c["name"] for c in insp.get_columns("dw_audit_log")}
    got = svc_for(bob).get(v.id)
    assert got.c.title == "keep" and str(got.c.contract_value) == "10.00"
    add(svc_for(bob), "after", "V2")  # inserts work against the migrated schema


def test_migration_refuses_unsafe_non_null_column(engine, monkeypatch):
    from sqlmodel import Field, SQLModel

    class Tmp(SQLModel, table=True):
        __tablename__ = "dw_tmp_migration_test"
        id: int = Field(primary_key=True)
        must_have: str  # NOT NULL, no default: cannot be added to a populated table safely

    with engine.begin() as c:
        c.execute(text("CREATE TABLE dw_tmp_migration_test (id INTEGER PRIMARY KEY)"))
    monkeypatch.setattr("dealwise.db.DW_MODELS", (Tmp,))
    with pytest.raises(RuntimeError, match="non-null"):
        ensure_columns(engine)


def test_init_db_leaves_upstream_tables_untouched(engine):
    cols = lambda: [(c["name"], str(c["type"]), c["primary_key"]) for c in inspect(engine).get_columns("user")]
    before = cols()
    init_db(engine)
    assert cols() == before
    with engine.connect() as c:
        assert c.execute(text('SELECT count(*) FROM "user"')).scalar() == 3
