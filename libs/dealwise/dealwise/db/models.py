"""DealWise tables. All use the ``dw_`` prefix; no upstream table is touched.

Layers kept separate (see DEALWISE_AUDIT.md section 4):
  documents (file on disk + hash) -> contract info (this module) ->
  outcomes (Phase 4) -> AI analysis (Phases 3-5).
"""

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from dealwise.constants import DEFAULT_ORG_ID, ROLE_HISTORICAL
from sqlalchemy import JSON, CheckConstraint, Column, Index, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Vendor(SQLModel, table=True):
    __tablename__ = "dw_vendor"
    __table_args__ = (
        UniqueConstraint("org_id", "normalized_name", name="uq_dw_vendor_org_norm"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    name: str
    normalized_name: str = Field(index=True)
    website: Optional[str] = None
    notes: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class VendorAlias(SQLModel, table=True):
    __tablename__ = "dw_vendor_alias"
    __table_args__ = (
        UniqueConstraint("org_id", "normalized_alias", name="uq_dw_alias_org_norm"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    vendor_id: str = Field(foreign_key="dw_vendor.id", index=True)
    alias: str
    normalized_alias: str


class Contract(SQLModel, table=True):
    """One stored document. Amendments/renewals/revisions are separate rows
    that share a ``lineage_id`` with the original agreement."""

    __tablename__ = "dw_contract"
    __table_args__ = (
        CheckConstraint("role IN ('historical','proposal')", name="ck_dw_role"),
        CheckConstraint(
            "status IN ('draft','active','expired','terminated')", name="ck_dw_status"
        ),
        CheckConstraint(
            "relation_type IN ('original','amendment','renewal','revision')",
            name="ck_dw_relation",
        ),
        CheckConstraint(
            "visibility IN ('organization','private')", name="ck_dw_visibility"
        ),
        UniqueConstraint("org_id", "file_sha256", name="uq_dw_contract_org_sha"),
        Index("ix_dw_contract_org_role", "org_id", "role"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    role: str = Field(default=ROLE_HISTORICAL)

    title: str
    vendor_id: Optional[str] = Field(default=None, foreign_key="dw_vendor.id", index=True)
    client_name: Optional[str] = None
    category: Optional[str] = Field(default=None, index=True)
    department: Optional[str] = Field(default=None, index=True)
    status: str = Field(default="active")

    contract_value: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(18, 2), nullable=True)
    )
    currency: Optional[str] = None
    signed_date: Optional[date] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    auto_renews: bool = False
    renewal_notice_days: Optional[int] = None
    payment_terms: Optional[str] = None
    notes: Optional[str] = None

    # lifecycle / versioning
    lineage_id: str = Field(index=True)
    parent_contract_id: Optional[str] = Field(default=None, index=True)
    relation_type: str = Field(default="original")
    version_number: int = 1
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None

    # access control
    owner_id: str = Field(index=True)
    visibility: str = Field(default="organization")

    # original document
    file_name: Optional[str] = None
    stored_path: Optional[str] = None  # relative to the DealWise storage root
    file_size: Optional[int] = None
    file_sha256: Optional[str] = None
    # link to the upstream Kotaemon index entry (set in Phase 2)
    index_file_id: Optional[str] = None

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AuditLog(SQLModel, table=True):
    """Who did what. ``detail`` holds ids and field *names* only, never contract
    text or values."""

    __tablename__ = "dw_audit_log"

    id: Optional[int] = Field(default=None, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    user_id: Optional[str] = None
    action: str
    entity_type: str
    entity_id: Optional[str] = None
    detail: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)


# ---------------------------------------------------------------------------------------------
# Phase 2: contract intelligence. These tables hold DERIVED data (text, extracted fields, risk
# flags). They never alter the contract record itself (Phase 1 tables), so AI output stays
# distinguishable from user-entered facts. Every row carries contract_id + org_id so access is
# always decided by the owning contract's visibility.
# ---------------------------------------------------------------------------------------------
class ContractDocument(SQLModel, table=True):
    """Text-extraction result for a contract's stored file (one row per contract)."""

    __tablename__ = "dw_document"
    __table_args__ = (
        UniqueConstraint("contract_id", name="uq_dw_document_contract"),
        CheckConstraint("status IN ('ready','needs_ocr','failed')", name="ck_dw_document_status"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    status: str = Field(default="ready")
    method: Optional[str] = None  # e.g. "pymupdf", "python-docx", "text"
    page_count: int = 0
    char_count: int = 0
    pages_without_text: int = 0
    error: Optional[str] = None  # user-safe message, never document content
    source_sha256: Optional[str] = None  # hash of the file that was read
    created_by: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class DocumentPage(SQLModel, table=True):
    """One page (PDF) or section (DOCX/text) of extracted text, with its citation locator."""

    __tablename__ = "dw_document_page"
    __table_args__ = (UniqueConstraint("document_id", "seq", name="uq_dw_page_seq"),)

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    document_id: str = Field(foreign_key="dw_document.id", index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    seq: int  # 1-based order within the document
    page_number: Optional[int] = None  # real page number (PDF); None where the format has none
    locator: str  # what to cite: "p. 3" or "section 2"
    text: str = ""


class ExtractionRun(SQLModel, table=True):
    """One execution of structured extraction + risk screening (kept for provenance/audit)."""

    __tablename__ = "dw_extraction_run"
    __table_args__ = (CheckConstraint("mode IN ('rules','ai')", name="ck_dw_run_mode"),)

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    mode: str = Field(default="rules")
    model: Optional[str] = None  # model name when mode == 'ai'
    model_location: Optional[str] = None  # 'local' | 'external' | 'unknown'
    started_by: Optional[str] = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None
    status: str = Field(default="running")  # running | done | failed
    fields_found: int = 0
    notes: Optional[str] = None  # user-safe notes, e.g. rejected AI values


class ExtractedField(SQLModel, table=True):
    """One extracted value WITH its evidence. A value without evidence is never 'evidence_found'."""

    __tablename__ = "dw_extracted_field"
    __table_args__ = (
        CheckConstraint("status IN ('evidence_found','no_evidence','not_found')", name="ck_dw_field_status"),
        CheckConstraint("method IN ('rule','llm')", name="ck_dw_field_method"),
        CheckConstraint(
            "review_status IN ('unreviewed','accepted','rejected','corrected')", name="ck_dw_field_review"
        ),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    run_id: str = Field(foreign_key="dw_extraction_run.id", index=True)
    field_key: str = Field(index=True)
    item_index: int = 0  # >0 for repeated fields such as obligations
    status: str = Field(default="not_found")
    value: Optional[dict] = Field(default=None, sa_column=Column(JSON))  # validated, canonical
    display_value: Optional[str] = None
    method: str = Field(default="rule")
    model: Optional[str] = None
    confidence: Optional[float] = None  # 0..1, a heuristic ranking, NOT a probability of being right
    page_number: Optional[int] = None
    locator: Optional[str] = None
    excerpt: Optional[str] = None  # verbatim text from the document supporting the value
    review_status: str = Field(default="unreviewed")
    corrected_value: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class RiskFlag(SQLModel, table=True):
    """An evidence-backed risk observation. Decision support, not legal advice."""

    __tablename__ = "dw_risk_flag"
    __table_args__ = (
        CheckConstraint("severity IN ('high','medium','low','info')", name="ck_dw_risk_severity"),
        CheckConstraint("kind IN ('present','missing')", name="ck_dw_risk_kind"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    run_id: str = Field(foreign_key="dw_extraction_run.id", index=True)
    rule_id: str = Field(index=True)
    title: str
    severity: str
    kind: str = Field(default="present")  # 'present' = clause found; 'missing' = clause not found
    explanation: str
    page_number: Optional[int] = None
    locator: Optional[str] = None
    excerpt: Optional[str] = None  # required for kind == 'present'
    created_at: datetime = Field(default_factory=utcnow)


# ---------------------------------------------------------------------------------------------
# Phase 4: recorded outcomes. These are USER-ENTERED facts about how an engagement actually
# went. They are kept strictly apart from extracted terms (what the contract says) and from AI
# analysis (what a model inferred), because vendor performance may only ever be derived from
# outcomes somebody recorded — never guessed from contract text [R4].
# ---------------------------------------------------------------------------------------------
class Outcome(SQLModel, table=True):
    """How one contract actually turned out. At most one row per contract."""

    __tablename__ = "dw_outcome"
    __table_args__ = (
        UniqueConstraint("contract_id", name="uq_dw_outcome_contract"),
        # [R4] an outcome may only ever describe a historical agreement, never a proposal.
        # The service layer enforces this too; the constraint is the backstop.
        CheckConstraint("contract_role = 'historical'", name="ck_dw_outcome_historical"),
        CheckConstraint("quality_rating IS NULL OR (quality_rating BETWEEN 1 AND 5)",
                        name="ck_dw_outcome_quality"),
        CheckConstraint("status IN ('completed','terminated_early','ongoing')",
                        name="ck_dw_outcome_status"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    # Copied at write time so the CHECK constraint can see it; the service re-reads the
    # contract on every write, so it cannot drift into describing a proposal.
    contract_role: str = Field(default=ROLE_HISTORICAL)

    status: str = Field(default="completed")
    delivered_on_time: Optional[bool] = None
    delivered_in_budget: Optional[bool] = None
    quality_rating: Optional[int] = None          # 1 (poor) to 5 (excellent)
    would_use_again: Optional[bool] = None
    actual_spend: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(18, 2)))
    currency: Optional[str] = None                # never summed across currencies
    ended_on: Optional[date] = None
    notes: Optional[str] = None

    recorded_by: Optional[str] = None
    recorded_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class OutcomeIssue(SQLModel, table=True):
    """A specific problem encountered during an engagement."""

    __tablename__ = "dw_outcome_issue"
    __table_args__ = (
        CheckConstraint("severity IN ('low','medium','high')", name="ck_dw_issue_severity"),
        Index("ix_dw_issue_outcome", "outcome_id"),
    )

    id: str = Field(default_factory=new_id, primary_key=True)
    org_id: str = Field(default=DEFAULT_ORG_ID, index=True)
    outcome_id: str = Field(foreign_key="dw_outcome.id", index=True)
    contract_id: str = Field(foreign_key="dw_contract.id", index=True)
    category: str                                  # delivery | quality | support | ...
    severity: str = Field(default="medium")
    description: str
    occurred_on: Optional[date] = None
    created_at: datetime = Field(default_factory=utcnow)


DW_MODELS = (
    Vendor, VendorAlias, Contract, AuditLog,
    ContractDocument, DocumentPage, ExtractionRun, ExtractedField, RiskFlag,
    Outcome, OutcomeIssue,
)  # fmt: skip
