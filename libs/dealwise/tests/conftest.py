import itertools
import sys
from pathlib import Path

# UI tests import ktem, which reads the repository's flowsettings.py. theflow finds it via the
# working directory or sys.path, so make the tests independent of where pytest is started from.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if (_REPO_ROOT / "flowsettings.py").exists() and str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import pytest
from dealwise.db import init_db
from dealwise.security.context import UserContext
from dealwise.services import ContractService
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

_counter = itertools.count(1)


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with eng.begin() as conn:  # minimal stand-in for ktem's user table
        conn.execute(
            text('CREATE TABLE "user" (id TEXT PRIMARY KEY, username TEXT, admin BOOLEAN)')
        )
        for uid, name, admin in [("u-admin", "admin", 1), ("u-bob", "bob", 0), ("u-carol", "carol", 0)]:
            conn.execute(
                text('INSERT INTO "user" VALUES (:i, :n, :a)'), {"i": uid, "n": name, "a": admin}
            )
    init_db(eng)
    return eng


@pytest.fixture()
def admin():
    return UserContext("u-admin", True, username="admin")


@pytest.fixture()
def bob():
    return UserContext("u-bob", False, username="bob")


@pytest.fixture()
def carol():
    return UserContext("u-carol", False, username="carol")


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "store"
    r.mkdir()
    return r


@pytest.fixture()
def svc_for(engine, root):
    def make(user):
        return ContractService(engine, user, root)

    return make


@pytest.fixture()
def make_pdf(tmp_path):
    def make(label=None):
        n = next(_counter)
        p = tmp_path / f"doc{n}.pdf"
        p.write_bytes(b"%PDF-1.4\n% test document " + (label or f"n{n}").encode() + b"\n%%EOF\n")
        return str(p)

    return make


@pytest.fixture()
def add(make_pdf):
    """add(svc, title, vendor, **fields) -> ContractView"""

    def _add(svc, title="Master Services Agreement", vendor="Acme Corp", **kw):
        return svc.create_contract(
            file_path=make_pdf(), original_filename=f"{title}.pdf", title=title, vendor_name=vendor, **kw
        )

    return _add


# ------------------------------- Phase 2 helpers: REAL documents ---------------------------------
@pytest.fixture()
def real_pdf(tmp_path):
    """real_pdf(["page 1 text", ...]) -> path of a genuine multi-page PDF with a text layer."""
    import fitz

    def make(pages, name="contract.pdf", image_pages=()):
        doc = fitz.open()
        for i, text in enumerate(pages):
            page = doc.new_page()
            if i in image_pages:  # an image-only (scanned-looking) page: no text layer at all
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 80, 80), False)
                pix.set_rect(pix.irect, (200, 200, 200))
                page.insert_image(fitz.Rect(50, 50, 300, 300), pixmap=pix)
            else:
                page.insert_textbox(fitz.Rect(50, 50, 545, 790), text, fontsize=10)
        path = tmp_path / name
        doc.save(path)
        doc.close()
        return str(path)

    return make


@pytest.fixture()
def add_doc(real_pdf):
    """add_doc(svc, pages, title=..., vendor=...) -> ContractView backed by a real PDF."""

    def _add(svc, pages, title="Master Services Agreement", vendor="Northwind Cloud Ltd", image_pages=(), **kw):
        return svc.create_contract(file_path=real_pdf(pages, name=f"{title}.pdf", image_pages=image_pages),
                                   original_filename=f"{title}.pdf",
                                   title=title, vendor_name=vendor, **kw)

    return _add


@pytest.fixture()
def intel(engine, root):
    """intel(user) -> (IngestionService, ExtractionService, QAService)"""
    from dealwise.intelligence.extraction import ExtractionService
    from dealwise.intelligence.ingest import IngestionService
    from dealwise.intelligence.qa import QAService

    def make(user):
        return IngestionService(engine, user, root), ExtractionService(engine, user, root), QAService(engine, user, root)

    return make
