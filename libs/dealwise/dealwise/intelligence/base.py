"""Shared plumbing for the intelligence services: authorisation and persistence helpers."""

from __future__ import annotations

from pathlib import Path

from dealwise import config
from dealwise.db.models import Contract, DocumentPage
from dealwise.intelligence.evidence import Page
from dealwise.security.context import UserContext
from dealwise.services.access import can_edit, visible_clause
from dealwise.services.errors import Forbidden, NotFound
from sqlmodel import Session, select


class IntelligenceBase:
    def __init__(self, engine, user: UserContext, storage_root: Path | None = None):
        self.engine = engine
        self.user = user
        self.root = storage_root or config.storage_root()

    def _session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    def _contract(self, session: Session, contract_id: str, *, edit: bool = False) -> Contract:
        """The contract if the caller may see it (or edit it). Hidden and missing contracts are
        indistinguishable, exactly as in ContractService."""
        c = session.exec(
            select(Contract).where(Contract.id == contract_id, visible_clause(self.user))
        ).first()
        if c is None:
            raise NotFound("Contract not found.")
        if edit and not can_edit(self.user, c):
            raise Forbidden("Only the owner of a contract (or an administrator) can run this.")
        return c

    def _pages(self, session: Session, contract_id: str) -> list[Page]:
        rows = session.exec(
            select(DocumentPage).where(DocumentPage.contract_id == contract_id).order_by(DocumentPage.seq)
        ).all()
        return [Page(r.seq, r.page_number, r.locator, r.text) for r in rows]
