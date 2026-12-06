"""Structured extraction + risk screening for ONE contract, with evidence for every value."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from dealwise.db.models import ContractDocument, ExtractedField, ExtractionRun, RiskFlag, Vendor, utcnow
from dealwise.intelligence import extract_llm, risks
from dealwise.intelligence.base import IntelligenceBase
from dealwise.intelligence.evidence import Page, locate, strip_running_headers
from dealwise.intelligence.extract_rules import Candidate, run_rules
from dealwise.intelligence.schema import (
    FIELD_SPECS, SPEC_BY_KEY, STATUS_EVIDENCE, STATUS_NO_EVIDENCE, STATUS_NOT_FOUND, display, validate_value,
)  # fmt: skip
from dealwise.security.logging import get_logger
from dealwise.services.access import audit
from dealwise.services.errors import ValidationError
from sqlalchemy import delete
from sqlmodel import select

log = get_logger("dealwise.extraction")
REVIEW_ACTIONS = ("accepted", "rejected", "corrected")


@dataclass
class FieldView:
    id: str | None
    key: str
    label: str
    item_index: int
    status: str  # evidence_found | no_evidence | not_found
    value: object
    display_value: str
    method: str | None
    model: str | None
    confidence: float | None
    page_number: int | None
    locator: str | None
    excerpt: str | None
    review_status: str
    corrected_value: object = None

    @property
    def is_fact(self) -> bool:
        """Only values with source evidence (and not rejected) may be presented as contract facts."""
        return self.status == STATUS_EVIDENCE and self.review_status != "rejected"


class ExtractionService(IntelligenceBase):
    # ------------------------------------------------------------------ run -------------------
    def run(self, contract_id: str, *, mode: str = "rules", llm=None, confirmed_external: bool = False) -> ExtractionRun:
        if mode not in ("rules", "ai"):
            raise ValidationError("Unknown analysis mode.")
        if mode == "ai":
            if llm is None:
                raise ValidationError("No language model is configured for AI-assisted analysis.")
            extract_llm.check_policy(llm, confirmed_external)  # BEFORE any text is read for sending

        with self._session() as session:
            c = self._contract(session, contract_id, edit=True)
            doc = session.exec(select(ContractDocument).where(ContractDocument.contract_id == contract_id)).first()
            if doc is None or doc.status != "ready":
                raise ValidationError(
                    (doc.error if doc and doc.error else "Read the document first (Extract text) before analysing it."))
            pages = self._pages(session, contract_id)
            vendor_name = None
            if c.vendor_id:
                v = session.get(Vendor, c.vendor_id)
                vendor_name = v.name if v else None

            run = ExtractionRun(
                org_id=c.org_id, contract_id=contract_id, mode=mode, started_by=self.user.user_id,
                model=llm.name if mode == "ai" else None, model_location=llm.location if mode == "ai" else None)
            session.add(run)
            session.flush()
            notes: list[str] = []

            # Running headers and footers repeat on every page and otherwise land in the
            # middle of extracted clause text, polluting the evidence shown to the user.
            pages = strip_running_headers(pages)
            candidates = run_rules(pages, vendor_name)
            if mode == "ai":
                have = {x.field_key for x in candidates}
                wanted = [k for k in extract_llm.LLM_KEYS if k not in have]
                try:
                    extra, n2 = extract_llm.llm_candidates(llm, pages, wanted)
                except Exception as exc:  # provider/network failure: keep the rule-based results
                    log.error("llm call failed type=%s", type(exc).__name__)
                    extra, n2 = [], ["The AI model could not be reached; only rule-based results are shown."]
                candidates += extra
                notes += n2

            old = {(f.field_key, f.item_index): f for f in session.exec(
                select(ExtractedField).where(ExtractedField.contract_id == contract_id)).all()}
            session.exec(delete(ExtractedField).where(ExtractedField.contract_id == contract_id))
            session.exec(delete(RiskFlag).where(RiskFlag.contract_id == contract_id))

            rejected = found = 0
            by_key: dict[str, list[Candidate]] = {}
            for cand in candidates:
                by_key.setdefault(cand.field_key, []).append(cand)
            for spec in FIELD_SPECS:
                rows = by_key.get(spec.key, [])
                made = 0
                for cand in sorted(rows, key=lambda x: (x.item_index, -x.confidence)):
                    if not spec.repeated and made:
                        break
                    row = self._row(c, run, spec, cand, pages)
                    if row is None:
                        rejected += 1
                        continue
                    prev = old.get((row.field_key, row.item_index))
                    if prev and prev.value == row.value and prev.review_status != "unreviewed":
                        row.review_status, row.corrected_value = prev.review_status, prev.corrected_value
                        row.reviewed_by, row.reviewed_at = prev.reviewed_by, prev.reviewed_at
                    session.add(row)
                    made += 1
                    found += row.status == STATUS_EVIDENCE
                if not made:
                    session.add(ExtractedField(org_id=c.org_id, contract_id=contract_id, run_id=run.id,
                                               field_key=spec.key, status=STATUS_NOT_FOUND, method="rule"))
            for h in risks.screen(pages, vendor_name):
                session.add(RiskFlag(org_id=c.org_id, contract_id=contract_id, run_id=run.id, rule_id=h.rule_id,
                                     title=h.title, severity=h.severity, kind=h.kind, explanation=h.explanation,
                                     page_number=h.page_number, locator=h.locator, excerpt=h.excerpt))
            if rejected:
                notes.append(f"{rejected} extracted value(s) failed validation and were discarded.")
            run.fields_found, run.status, run.finished_at = found, "done", utcnow()
            run.notes = " ".join(notes) or None
            audit(session, self.user, "contract.analyse", "contract", contract_id,
                  {"mode": mode, "model": run.model, "location": run.model_location, "fields_found": found})
            session.commit()
            return run

    def _row(self, c, run, spec, cand: Candidate, pages: list[Page]) -> ExtractedField | None:
        """Validate a candidate and decide whether it has evidence. None = discard (invalid value)."""
        try:
            value = validate_value(spec.kind, cand.value)
        except ValueError:
            return None
        loc = locate(pages, cand.excerpt) if cand.excerpt else None
        status = STATUS_EVIDENCE if loc else STATUS_NO_EVIDENCE
        # LLM values are only ever trusted through the quote check; rule values are slices of the text.
        return ExtractedField(
            org_id=c.org_id, contract_id=c.id, run_id=run.id, field_key=spec.key, item_index=cand.item_index,
            status=status, value={"v": value}, display_value=display(spec.kind, value), method=cand.method,
            model=cand.model, confidence=cand.confidence,
            page_number=loc.page_number if loc else None, locator=loc.locator if loc else None,
            excerpt=loc.excerpt if loc else None)

    # ------------------------------------------------------------------ read ------------------
    def list_fields(self, contract_id: str) -> list[FieldView]:
        with self._session() as session:
            self._contract(session, contract_id)
            rows = session.exec(select(ExtractedField).where(ExtractedField.contract_id == contract_id)).all()
        order = {s.key: i for i, s in enumerate(FIELD_SPECS)}
        out = []
        for r in sorted(rows, key=lambda r: (order.get(r.field_key, 99), r.item_index)):
            spec = SPEC_BY_KEY[r.field_key]
            val = (r.value or {}).get("v")
            corr = (r.corrected_value or {}).get("v")
            out.append(FieldView(r.id, r.field_key, spec.label, r.item_index, r.status, val,
                                 display(spec.kind, corr if r.review_status == "corrected" else val),
                                 r.method, r.model, r.confidence, r.page_number, r.locator, r.excerpt,
                                 r.review_status, corr))
        return out

    def list_risks(self, contract_id: str) -> list[RiskFlag]:
        sev = {"high": 0, "medium": 1, "low": 2, "info": 3}
        with self._session() as session:
            self._contract(session, contract_id)
            rows = session.exec(select(RiskFlag).where(RiskFlag.contract_id == contract_id)).all()
        return sorted(rows, key=lambda r: (sev.get(r.severity, 9), r.kind != "present", r.rule_id))

    def latest_run(self, contract_id: str) -> ExtractionRun | None:
        with self._session() as session:
            self._contract(session, contract_id)
            return session.exec(select(ExtractionRun).where(ExtractionRun.contract_id == contract_id)
                                .order_by(ExtractionRun.started_at.desc())).first()

    # ------------------------------------------------------------------ review ----------------
    def review_field(self, contract_id: str, field_id: str, action: str, corrected_value=None) -> FieldView:
        """Accept, reject or correct one extracted value. Corrections are kept next to the original."""
        if action not in REVIEW_ACTIONS:
            raise ValidationError("Unknown review action.")
        with self._session() as session:
            self._contract(session, contract_id, edit=True)
            f = session.get(ExtractedField, field_id)
            if f is None or f.contract_id != contract_id:
                raise ValidationError("Field not found.")
            if action == "corrected":
                try:
                    f.corrected_value = {"v": validate_value(SPEC_BY_KEY[f.field_key].kind, corrected_value)}
                except ValueError as exc:
                    raise ValidationError(f"The corrected value is not valid: {exc}")
            f.review_status, f.reviewed_by, f.reviewed_at = action, self.user.user_id, utcnow()
            session.add(f)
            audit(session, self.user, "field.review", "contract", contract_id, {"field": f.field_key, "action": action})
            session.commit()
        return next(v for v in self.list_fields(contract_id) if v.id == field_id)
