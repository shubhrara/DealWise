"""Load (or remove) clearly-labelled DEMO contracts for manual review.

    python -m dealwise.devtools.seed_demo            # add demo data
    python -m dealwise.devtools.seed_demo --remove   # delete exactly what it added

Run from the repository root (so flowsettings.py is found) after the app has been
started once. Nothing runs automatically; real data is never touched: demo rows carry
the marker below and ``--remove`` only deletes rows that carry it. Dates are relative to
today so deadlines and expiries show up on the dashboard.
"""

import argparse
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

MARKER = "[DealWise demo data]"


def _pdf(path: Path, lines: list[str]) -> str:
    body = "\n".join(lines)
    path.write_bytes(
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n% " + body.encode() + b"\n%%EOF\n"
    )
    return str(path)


def _admin_context(engine):
    from dealwise.security.context import UserContext
    from sqlalchemy import text

    with engine.connect() as c:
        row = c.execute(text('SELECT id, username FROM "user" WHERE admin = 1 ORDER BY username LIMIT 1')).first()
    if row is None:
        return UserContext("default", True, username="local")
    return UserContext(row[0], True, username=row[1])


def seed(engine, root=None) -> int:
    from dealwise.db import init_db
    from dealwise.services import ContractService

    init_db(engine)
    svc = ContractService(engine, _admin_context(engine), root)
    d = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    tmp = Path(tempfile.mkdtemp())
    made = {}

    def add(key, title, vendor, lines, **kw):
        kw.setdefault("notes", MARKER)
        made[key] = svc.create_contract(
            file_path=_pdf(tmp / f"{key}.pdf", [MARKER, title, *lines]),
            original_filename=f"{title}.pdf", title=title, vendor_name=vendor, **kw,
        )
        return made[key]

    cloud = add("cloud", "Cloud Hosting MSA", "Northwind Cloud Ltd", ["Hosting services"], category="IT",
                department="Engineering", client_name="Acme Holdings", contract_value="240000", currency="USD",
                signed_date=d(-310), start_date=d(-300), end_date=d(25), auto_renews=True, renewal_notice_days=30,
                payment_terms="Net 30, quarterly in advance")
    add("cloud_a1", "Cloud Hosting MSA - Temporary uplift", "Northwind Cloud Ltd", ["Temporary capacity uplift"],
        relation_type="amendment", parent_contract_id=cloud.id, effective_from=d(-120), effective_to=d(-30),
        contract_value="270000", currency="USD", category="IT")
    add("cloud_rev", "Cloud Hosting MSA - Revised terms", "Northwind Cloud", ["Revised commercial terms"],
        relation_type="revision", parent_contract_id=cloud.id, start_date=d(30), end_date=d(760), category="IT",
        department="Engineering", contract_value="300000", currency="USD")
    clean = add("clean", "Office Cleaning Services", "CleanCo GmbH", ["Weekly cleaning"], category="Facilities",
                department="Operations", contract_value="36000", currency="EUR", signed_date=d(-510),
                start_date=d(-500), end_date=d(80), auto_renews=True, renewal_notice_days=45)
    add("clean_a1", "Office Cleaning - Term extension", "CleanCo GmbH", ["Extends the term by 12 months"],
        relation_type="amendment", parent_contract_id=clean.id, effective_from=d(-20), end_date=d(445), category="Facilities")
    add("licence", "Analytics Software Licence", "Datum Systems Inc.", ["Annual licence"], category="IT",
        department="Finance", contract_value="85000", currency="USD", start_date=d(-165), end_date=d(200))
    add("freight", "Logistics Framework Agreement", "Harbor Freight Partners", ["Freight forwarding"],
        category="Operations", department="Operations", contract_value="4500000", currency="INR",
        start_date=d(-700), end_date=d(-40))
    add("legal", "Legal Retainer (restricted)", "Brightline Law LLP", ["Privileged"], category="Legal",
        department="Legal", contract_value="60000", currency="GBP", start_date=d(-90), end_date=d(275),
        visibility="private")
    add("agency", "Marketing Agency Agreement", "Kite & Co", ["Terminated early"], category="Marketing",
        department="Marketing", status="terminated", start_date=d(-400), end_date=d(-20))
    return len(made)


def remove(engine, root=None) -> int:
    from dealwise.db.models import Contract, Vendor, VendorAlias
    from dealwise.services import ContractService
    from sqlmodel import Session, select

    svc = ContractService(engine, _admin_context(engine), root)
    with Session(engine) as s:
        ids = [c.id for c in s.exec(select(Contract).where(Contract.notes == MARKER)).all()]
    removed = 0
    while ids:  # delete leaf versions first
        progressed = False
        for cid in list(ids):
            try:
                svc.delete_contract(cid)
                ids.remove(cid)
                removed += 1
                progressed = True
            except Exception:
                continue
        if not progressed:
            break
    with Session(engine) as s:  # vendors left without any contract
        used = {c.vendor_id for c in s.exec(select(Contract)).all()}
        for v in s.exec(select(Vendor)).all():
            if v.id not in used:
                for a in s.exec(select(VendorAlias).where(VendorAlias.vendor_id == v.id)).all():
                    s.delete(a)
                s.delete(v)
        s.commit()
    return removed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--remove", action="store_true", help="delete the demo data")
    args = ap.parse_args(argv)
    from dealwise.db import get_engine

    engine = get_engine()
    if args.remove:
        print(f"Removed {remove(engine)} demo contract(s).")
    else:
        print(f"Added {seed(engine)} demo contract(s). Remove them with --remove.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
