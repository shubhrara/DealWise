"""Document ingestion: real PDFs, DOCX, scans, corrupt/encrypted files, and who may ingest."""

import fitz
import pytest
from dealwise.db.models import AuditLog
from dealwise.services import Forbidden, NotFound
from sqlmodel import Session, select

from ._samples import CANARY, SAMPLE_PAGES


def test_pdf_pages_keep_real_page_numbers_and_text(svc_for, intel, admin, add_doc):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    ing, _, _ = intel(admin)
    doc = ing.ingest(c.id)
    assert (doc.status, doc.method, doc.page_count, doc.error) == ("ready", "pymupdf", 3, None)
    pages = ing.get_pages(c.id)
    assert [(p.page_number, p.locator) for p in pages] == [(1, "p. 1"), (2, "p. 2"), (3, "p. 3")]
    assert "March 1, 2024" in pages[0].text and "State of New York" in pages[1].text


def test_docx_is_cited_by_section_never_by_a_fake_page(svc_for, intel, admin, tmp_path):
    import docx

    d = docx.Document()
    d.add_paragraph("SERVICES AGREEMENT")
    d.add_paragraph("The total fees shall not exceed USD 5,000.00.")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Payment", "Net 30"
    path = tmp_path / "a.docx"
    d.save(path)
    c = svc_for(admin).create_contract(file_path=str(path), original_filename="a.docx", title="A", vendor_name="V")
    ing, _, _ = intel(admin)
    doc = ing.ingest(c.id)
    pages = ing.get_pages(c.id)
    assert doc.status == "ready" and doc.method == "python-docx"
    assert pages[0].page_number is None and pages[0].locator == "section 1"
    assert "USD 5,000.00" in pages[0].text and "Payment | Net 30" in pages[0].text  # table text included


def test_text_and_html_files(svc_for, intel, admin, tmp_path):
    t = tmp_path / "t.txt"
    t.write_text("Agreement.\n\nGoverned by the laws of Ontario.", encoding="utf-8")
    h = tmp_path / "h.html"
    h.write_text("<html><script>alert(1)</script><p>Payable within 30 days.</p></html>", encoding="utf-8")
    ing, _, _ = intel(admin)
    for path, name, needle in ((t, "t.txt", "Ontario"), (h, "h.html", "Payable within 30 days")):
        c = svc_for(admin).create_contract(file_path=str(path), original_filename=name, title=name, vendor_name="V")
        assert ing.ingest(c.id).status == "ready"
        text = " ".join(p.text for p in ing.get_pages(c.id))
        assert needle in text and "alert(1)" not in text  # scripts are never treated as contract text


def test_scanned_pdf_is_reported_as_needing_ocr_not_as_empty_success(svc_for, intel, admin, add_doc):
    c = add_doc(svc_for(admin), ["", ""], image_pages=(0, 1))
    doc = intel(admin)[0].ingest(c.id)
    assert doc.status == "needs_ocr" and "OCR" in doc.error
    assert intel(admin)[0].get_pages(c.id) == []


def test_partly_scanned_pdf_is_ready_but_flags_unread_pages(svc_for, intel, admin, add_doc):
    c = add_doc(svc_for(admin), [SAMPLE_PAGES[0], ""], image_pages=(1,))
    doc = intel(admin)[0].ingest(c.id)
    assert doc.status == "ready" and doc.pages_without_text == 1 and "no text layer" in doc.error


def test_corrupt_pdf_fails_gracefully_with_a_safe_message(svc_for, intel, admin, tmp_path):
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"%PDF-1.4\nthis is not really a pdf at all " + b"x" * 200)
    c = svc_for(admin).create_contract(file_path=str(p), original_filename="bad.pdf", title="Bad", vendor_name="V")
    doc = intel(admin)[0].ingest(c.id)
    assert doc.status == "failed" and doc.error and "Traceback" not in doc.error and "fitz" not in doc.error.lower()
    assert intel(admin)[0].get_pages(c.id) == []


def test_password_protected_pdf_is_reported(svc_for, intel, admin, tmp_path):
    src = fitz.open()
    src.new_page().insert_text((72, 72), "secret contract text here for testing purposes")
    path = tmp_path / "enc.pdf"
    src.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    c = svc_for(admin).create_contract(file_path=str(path), original_filename="enc.pdf", title="E", vendor_name="V")
    doc = intel(admin)[0].ingest(c.id)
    assert doc.status == "failed" and "password" in doc.error.lower()


def test_unsupported_format_and_missing_file_fail_cleanly(svc_for, intel, admin, root, add_doc, tmp_path):
    import shutil

    x = tmp_path / "x.xlsx"
    import zipfile

    with zipfile.ZipFile(x, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/workbook.xml", "<x/>")
    c = svc_for(admin).create_contract(file_path=str(x), original_filename="x.xlsx", title="X", vendor_name="V")
    assert "not supported" in intel(admin)[0].ingest(c.id).error
    c2 = add_doc(svc_for(admin), SAMPLE_PAGES, title="Gone")
    shutil.rmtree(root)
    root.mkdir()
    assert "missing" in intel(admin)[0].ingest(c2.id).error


def test_reingest_replaces_text_and_failure_clears_it(svc_for, intel, admin, root, add_doc):
    c = add_doc(svc_for(admin), SAMPLE_PAGES)
    ing = intel(admin)[0]
    ing.ingest(c.id)
    ing.ingest(c.id)  # idempotent: no duplicate pages
    assert len(ing.get_pages(c.id)) == 3
    for f in root.rglob("*.pdf"):
        f.unlink()
    assert ing.ingest(c.id).status == "failed"
    assert ing.get_pages(c.id) == []  # 'failed' always means 'no text available'


def test_only_owner_or_admin_can_ingest_and_strangers_cannot_even_see(svc_for, intel, admin, bob, carol, add_doc):
    pub = add_doc(svc_for(bob), SAMPLE_PAGES, title="Public")
    priv = add_doc(svc_for(bob), SAMPLE_PAGES, title="Private", visibility="private")
    with pytest.raises(Forbidden):
        intel(carol)[0].ingest(pub.id)  # visible but not hers
    with pytest.raises(NotFound):
        intel(carol)[0].ingest(priv.id)
    with pytest.raises(NotFound):
        intel(carol)[0].get_pages(priv.id)
    assert intel(admin)[0].ingest(priv.id).status == "ready"


def test_audit_log_records_ingestion_without_any_contract_text(svc_for, intel, engine, admin, add_doc):
    c = add_doc(svc_for(admin), [SAMPLE_PAGES[0] + f"\n{CANARY}"])
    intel(admin)[0].ingest(c.id)
    with Session(engine) as s:
        dump = " ".join(str(r.detail) for r in s.exec(select(AuditLog)).all())
    assert CANARY not in dump and "Acme" not in dump
