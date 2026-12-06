# DealWise — Repository Audit, Architecture & Implementation Plan

> DealWise is a derivative of the open-source [Kotaemon](https://github.com/Cinnamon/kotaemon)
> project (Apache License 2.0, © Cinnamon). The upstream `LICENSE.txt`, copyright
> notices and contributor credits are preserved. This document describes what was
> found in the upstream code, what DealWise reuses, and what DealWise adds.

Status of this document: audit **approved** by the project owner. Requirements added
after approval (lifecycle/versioning, vendor management, deal comparison, data
integrity, security) are integrated below and marked **[R1]–[R5]**.

---

## 1. Current architecture (upstream Kotaemon)

Monorepo with two Python packages and a thin root.

| Path | Role |
|---|---|
| `libs/kotaemon` | Framework: loaders, splitters, embeddings, vector/doc stores, rerankers, LLM wrappers, QA + citation pipelines |
| `libs/ktem` | Gradio application built on the framework (`ktem.main.App` assembles the tabs) |
| `app.py` | Launches the Gradio app |
| `flowsettings.py` | Central configuration, driven by `.env` via `python-decouple` |

**Persistence**

- SQLite (SQLModel): `conversation`, `user`, `settings`, `issuereport`.
- Per file-index dynamic SQLAlchemy tables: `Source` (with a JSON `note`), `Index` (file→chunk links), `FileGroup`.
- Vector store: Chroma. Doc store: LanceDB. Original files: a filestorage folder.
- Alembic is disabled (`KH_ENABLE_ALEMBIC=False`); schemas are created with `create_all`.

**Extension points**: `KH_INDEX_TYPES`, `KH_REASONINGS`, `FILE_INDEX_*` overrides
(pipeline, retrievers, extractors, selector UI), pluggy-based extensions.

## 2. Existing capabilities that DealWise reuses

| Need | Existing component |
|---|---|
| Ingestion/parsing | `IndexDocumentPipeline`; readers for PDF, DOCX, XLSX, HTML, TXT, images; optional Docling / Azure DI / Adobe / Paddle OCR |
| Chunking / embeddings | `TokenSplitter`; OpenAI, Azure, Cohere, Voyage, Google, Mistral, Ollama, FastEmbed |
| Retrieval | `DocumentRetrievalPipeline`: hybrid / vector / text, MMR, table prioritisation, **scoping by `doc_ids`** |
| Reranking | Cohere, Voyage, TEI, LLM rerankers, LLM relevance scoring |
| LLMs | Manager with DB-backed configs (OpenAI, Azure, Anthropic, Gemini, Groq, Cohere, Mistral, Ollama) |
| Citations | `CitationPipeline` (function calling) / inline citation, `page_label` metadata, PDF.js viewer with highlights |
| Multi-doc QA | `FullQAPipeline`, decomposed QA, ReAct/ReWOO agents, GraphRAG indices |
| Users | `User` table, login page, admin gating of the Resources tab |

## 3. What did not exist and must be built

Structured contract extraction; contract/vendor/lifecycle data model; human review of
extracted fields with provenance; outcomes model and entry UI; deal evaluation and
historical comparison; pattern/insight computation with evidence checks; dashboard,
deadline tracking, reports; a product shell and branding; row-level authorisation.

## 4. Database design

All new tables live in a `dw_` namespace; **no upstream table is modified**. Every table
carries `org_id` (default `"default"`) so multi-organisation support does not need a
schema rewrite.

Four layers are kept strictly separate:

1. **Original documents** — upstream `Source` rows + files on disk. `dw_contract` links to the stored file; DealWise additionally records a SHA-256.
2. **Extracted / entered contract information** — `dw_vendor`, `dw_vendor_alias`, `dw_contract`, `dw_contract_term`, `dw_field_provenance` (origin: `extracted | user_entered | user_corrected`, source page, verbatim quote, confidence, revision history).
3. **User-entered outcomes** — `dw_outcome`, `dw_outcome_issue`.
4. **AI-generated analysis** — `dw_deal_evaluation`, `dw_evaluation_item` (each tagged `extracted_fact` vs `ai_interpretation`, with evidence references), `dw_insight`.

Plus `dw_audit_log`.

### [R1] Contract lifecycle & versioning

Every stored document is one row in `dw_contract` and belongs to a **lineage**
(`lineage_id` = the id of the original agreement; all amendments, renewals and
revisions share it).

| Column | Meaning |
|---|---|
| `relation_type` | `original`, `amendment`, `renewal`, `revision` |
| `parent_contract_id` | The document this one modifies / renews / replaces |
| `version_number` | Position within the lineage |
| `effective_from` / `effective_to` | Period during which *this document* governs (default to start/end date) |

Semantics (corrected after the Phase 1 review; implemented in `services/lifecycle.py` and
covered by `tests/test_lifecycle_regression.py`). Two concepts are kept strictly apart:

1. **Validity window**: `effective_from` .. `effective_to`: when a document's changes are in force.
   * Base documents (`original`, `renewal`, `revision`): defaults to their own term, `start_date` .. `end_date`.
   * Amendments: defaults to `signed_date` .. open-ended. **An amendment's `end_date` is never its validity end.**
2. **Revised agreement terms** an amendment states: `contract_value` (the *full revised value*, not a delta) and `end_date` (the *revised contract end*). Blank means "unchanged". They apply only while the amendment is in force; when its window closes, terms fall back to the next applicable layer.

Rules:

* **Layering.** All amendments in force on date D are applied field by field, ordered by (`effective_from`, `version_number`); the latest one stating a field wins. Overlapping windows therefore behave predictably: when the later amendment ends, terms revert to the earlier amendment, not straight to the original.
* **Amendment of an amendment** applies to the base document at the end of the parent chain.
* **Supersession is date-aware.** A revision replaces its parent from the revision's own effective date. Before then the parent is current and the revision is *scheduled* (shown, but not counted in agreements, values or deadlines). Any non-original document dated in the future is *scheduled*.
* **Undated documents are never guessed.** Amendments, revisions and renewals now require an effective date (effective-from, or signed date for amendments / start date otherwise); the service rejects them without one. Legacy undated amendments are not applied, undated revisions do not supersede, and the dashboard and version table report them.
* **Active version on date D**: the base with the latest effective start on or before D; its governing end is its explicit `effective_to` if set, otherwise the *amended* contract end on D (so an amendment that extends the term keeps the contract active). Amendments in force on D are listed together with the resolved terms on D. If nothing qualifies the answer is "no active version", never a guess.
* **Portfolio figures** use *current agreements*: base documents not replaced by an effective revision and not scheduled. Amendments are not counted as separate agreements. Renewals are separate agreements (each is its own spending period). Amendments to a superseded document do not carry over to the revision (a revision is a full replacement). The expiring-contracts filter only considers agreements, never amendment rows.
* **Visibility follows the lineage.** A version attached under a private parent is created private; making a contract private also makes every version linked beneath it private. Re-opening a parent does not automatically re-open its versions.

### [R2] Centralised vendor management

- One `dw_vendor` per organisation, keyed on a **normalised name** (lower-cased, punctuation stripped, legal suffixes such as Inc/Ltd/LLC/GmbH/Pvt removed) with a unique constraint per organisation.
- Alternate names live in `dw_vendor_alias`.
- Creating a contract with a vendor name first resolves it: exact normalised match or alias → reuse; near match (similarity ≥ 0.88) → the UI asks the user to confirm "use existing" or "create new"; otherwise create.
- Admins can **merge** duplicate vendors: contracts are re-pointed, the merged name becomes an alias, and the action is audit-logged.
- Phase 4 outcomes attach to contracts, so vendor-level history is derived by joining through `vendor_id` — never stored as a free-standing vendor "score".

### [R3] Deal comparison (design; implemented in Phase 3 — see section 15)

- Terms are compared **per category** (financial, payment, delivery, penalties, termination, renewal, SLA, obligations) and never collapsed into a single score.
- Each compared term is classified: **directly comparable** (same unit/type, normalised values side by side), **comparable with caveats** (e.g. different currencies, stated assumptions), or **not meaningfully comparable** (different structure; both texts shown, no verdict).
- Every comparison lists the exact historical contracts (and versions) used as references, with links back to source pages.
- Verdicts (favourable/unfavourable) must carry a reason and an evidence reference.

### [R4] Historical data integrity

- `dw_contract.role ∈ {historical, proposal}` with a database `CHECK` constraint.
- All analytics and retrieval go through functions that hard-filter `role = 'historical'`; there is no code path that aggregates over both. Tests insert proposals and assert they never appear in counts, values or statistics.
- Outcomes can only be attached to historical contracts (enforced in the service layer and, in Phase 4, by a database constraint).
- Insights always display sample size (`n`), the data they were computed from and stated limitations; below a minimum sample size (default 3) the system reports "insufficient data".
- Vendor performance is only ever derived from recorded outcomes. With no outcome rows, the UI says so rather than inferring anything from contract text.

### [R5] Security

See §8 for the review and the fixes.

## 5. Application workflow

1. **Upload** → file stored, hashed, metadata recorded. *(Phase 1)*
2. **Index** with the existing pipeline. *(Phase 2)*
3. **Extract** terms with an LLM over the full text; every value needs a page + verbatim quote which is string-verified against the source; unverifiable values are flagged, not stored as facts. *(Phase 2)*
4. **Review/correct** extracted fields; corrections are kept with history. *(Phase 2)*
5. **Record outcomes** manually. *(Phase 4)*
6. **Evaluate a proposal**: extract, retrieve similar historical contracts (scoped by `doc_ids`, historical only), pull linked outcomes, compare per category, generate an evidence-referenced report. *(Phases 3 and 5)*

Insights are computed with deterministic queries; the LLM only phrases results. Observed
patterns are labelled as correlations, not causes.

## 6. Phased implementation plan

| Phase | Scope |
|---|---|
| 1 | Branding, navigation shell, real-data dashboard, contract repository (upload, metadata, search/filter), lifecycle/versioning foundations, vendor foundations, security hardening (auth, authorisation, redacted logging, LLM transparency page) |
| 2 | Indexing, structured extraction with provenance and review UI, document-grounded QA with page citations |
| 3 | Proposal upload/extraction, historical retrieval, per-category comparison [R3] |
| 4 | Outcome entry and linkage, pattern queries, vendor performance from outcomes, dashboard widgets |
| 5 | Evidence-gated recommendations, reports/export |

Each phase ends with: files changed, features, reused functionality, tests run, what is
incomplete, and run instructions.

## 7. Technical risks and limitations

- Gradio limits how "SaaS-like" the UI can look; DealWise styles it with CSS rather than replacing the framework.
- `ktem/pages/chat/__init__.py` is a ~1,450-line monolith; DealWise does not modify it.
- Alembic is off; later schema changes to `dw_` tables need a small migration approach.
- Extraction accuracy depends on parse quality (scans need OCR); DOCX has no reliable page numbers, so page references are PDF-only.
- Clauses can span chunk boundaries, so extraction reads full text, not top-k chunks; long contracts cost more LLM calls.
- Values in different currencies are **never summed**; no exchange rates are invented.
- Real-LLM extraction quality cannot be verified without a provider key; LLM-dependent code is tested with deterministic fakes.

## 8. Security review [R5]

### Findings in the upstream code

| # | Finding | Severity | Phase 1 action |
|---|---|---|---|
| 1 | Passwords stored as **unsalted SHA-256** (`login.py`, `resources/user.py`, `settings.py`) | High | **Fixed**: salted PBKDF2-HMAC-SHA256; legacy hashes still verify and are upgraded on next successful login |
| 2 | Login page persists the **plaintext password** in browser `localStorage` | High | **Mitigated**: credentials are held in `sessionStorage` by default (cleared when the browser closes); `DEALWISE_PERSIST_LOGIN=true` restores the old behaviour. Recommended long-term: SSO (`KH_SSO_ENABLED`) |
| 3 | Default admin `admin`/`admin` when user management is on | High | **Detected**: a warning is logged at startup and shown to admins in Security & Privacy; `DEALWISE_REQUIRE_STRONG_ADMIN=true` refuses to start with the default password |
| 4 | Upstream *Files* index is shared by all logged-in users | Medium | DealWise contracts are **not** stored in it in Phase 1. Phase 2 will use a DealWise-managed index whose retrieval is always filtered by the caller's authorised contract ids |
| 5 | Upstream `print()` calls log retrieval scopes and citation function output (which can contain contract text) | Medium | Not reached in Phase 1 (no contract text is processed). **Must be resolved before Phase 2** routes contract text through those paths |
| 6 | Browser loads third-party scripts/fonts (Google Fonts, skypack, jsDelivr, cdnjs) | Low–Medium | DealWise theme uses system fonts (no font request). The scripts used by the PDF viewer / mind-map remain and are disclosed in Security & Privacy |
| 7 | `KH_GRADIO_SHARE=true` would expose the app on a public tunnel | Medium | Surfaced in Security & Privacy if enabled |
| 11 | Download copies persisted in Gradio's cache and were only purged lazily; fallback path was POSIX-only | Medium | **Fixed**: copies live inside Gradio's cache (Gradio does not re-copy files already there, verified in its source), are owner-only (0600/0700), purged at start-up and before each download after 1 hour |
| 12 | Upload validation checked only PDF/zip signatures | Medium | **Fixed**: content must match the extension (PDF, PNG, JPEG, TIFF, legacy Office); `.docx`/`.xlsx` must be real OOXML packages; binary content disguised as text is rejected; non-regular files rejected; duplicate-upload race mapped to a clean error |
| 9 | No login throttling (unlimited password guesses) | Medium | **Fixed**: in-memory lockout after 5 failures per username (per-process; use SSO or a shared store for multi-replica deployments) |
| 10 | Start-up makes outbound requests unrelated to contracts (tiktoken vocabulary from `openaipublic.blob.core.windows.net`, a Mistral tokenizer from `huggingface.co`) | Low | Not changed. No contract data is involved. Note for air-gapped installs: pre-seed these caches / set `HF_HUB_OFFLINE=1` |
| 8 | User identity for authorisation | — | `user_id` is Gradio server-side `State`, set only by the login function; DealWise re-reads the `User` row (admin flag) on **every** request rather than trusting cached flags |

### DealWise authorisation model (Phase 1)

- Single organisation (`org_id="default"`), designed for more.
- Each contract has an **owner** and a **visibility**: `organization` (all signed-in users) or `private` (owner and admins).
- Reads, list queries, dashboard aggregates, search, vendor contract counts and file downloads are all computed from the set of contracts the caller may view. A user can never obtain a count or value that includes contracts they cannot see.
- Edit/delete: owner or admin. Vendor merge/delete: admin only.
- When user management is disabled (single-user mode), the implicit `default` user is treated as admin.
- Admins can see all contracts in the organisation (documented decision; configurable later).
- Uploaded files are saved under a DealWise-controlled directory with a generated name. The directory is passed to Gradio as a `blocked_path` (defence in depth). In testing with the locked Gradio version, files in the working directory were **not** served by default (HTTP 403) while an allow-listed file was (HTTP 200), and the stored contract file was refused; the block protects against configurations or versions that do serve the working directory. Downloads re-check authorisation, are audit-logged, and are copied to a temporary folder that is purged after one hour.

### LLM transparency & logging

- A *Security & Privacy* page lists every configured LLM / embedding provider, whether it is local or external (by endpoint host), and states precisely which DealWise actions send contract content to a model. **Phase 1 sends no contract content to any model.**
- A logging filter redacts API keys, bearer tokens and common secret patterns; DealWise code never logs contract text, extracted values or file contents — only ids and field names.

## 9. Licensing & attribution

- `LICENSE.txt` (Apache-2.0) unchanged; all upstream file headers untouched.
- `NOTICE` added to credit upstream and describe modifications (Apache-2.0 §4).
- Upstream README preserved below the DealWise section.
- Internal Python package names (`kotaemon`, `ktem`) are intentionally **not** renamed.

## 10. Phase 1 status (implemented and verified)

Implemented: branding/theme (system fonts, no external font requests), Overview, Contracts
(upload, metadata, search, filters, download, delete, visibility), lifecycle linking and
active-version lookup, Vendors (central records, aliases, near-duplicate confirmation, admin merge),
Security & Privacy page, PBKDF2 hashing with transparent upgrade, login throttling, session-only
browser credentials, startup default-admin check, redacting log filter, audit log, `dw_` tables with
a forward-column migration helper.

Verification performed:

* (Superseded by section 11 for the current counts.) 49 DealWise unit tests (authorisation, lifecycle, vendors, metrics, historical/proposal
  separation, redaction, migrations) and 6 password tests; 27 other upstream ktem tests still pass.
  (`ktem_tests/test_qa.py` was already broken upstream: it imports a module that does not exist.)
* The real app was launched and driven over HTTP with separate admin, standard-user and signed-out
  sessions (29 checks): uploads, duplicate rejection, validation, amendments, filters, dashboard
  figures, vendor de-duplication, per-user visibility of lists/totals/vendors, legacy-hash upgrade,
  lockout, file-serving block.
* UI handlers called directly for detail/edit/save/download/active-version/permissions.
* `DEALWISE_ENABLED=false` launched: title, tabs and theme match stock Kotaemon.

Not verified: appearance in a real browser (no browser was available in the test environment), the
Docker and `scripts/` install paths, and anything requiring a live LLM provider (nothing in Phase 1
calls one).

Known limitations carried into later phases: contract fields are manual until Phase 2; vendor
near-match detection is conservative (e.g. a typo inside a legal suffix such as "Corpp" is treated as
a different vendor; use admin merge); the throttle and Gradio session state are per-process; filtering
and metrics are computed in application code, which is fine for thousands of contracts, not millions;
admins can read private contracts (by design, documented above); the upstream Chat/Files index is not
subject to DealWise visibility rules.

## 11. Phase 1 independent review: findings and corrections

Findings, each reproduced with a failing test or a real browser before being fixed.

**Lifecycle (13 of 24 new regression tests failed on the original code):**

| # | Bug | Fix |
|---|---|---|
| L1 | Expired amendments kept overriding value and end date forever | Amendments apply only while in force; terms revert to the next layer |
| L2 | An amendment's `end_date` (revised contract end) was used as its validity end (`eff_to` fell back to `end_date`) | Validity and revised terms separated (section 4, [R1]) |
| L3 | A contract extended by an amendment was reported "ended" in the active-version lookup | Governing end uses the amended end date as of the lookup date |
| L4 | A revision superseded its parent immediately, even when dated in the future, double-counting or hiding agreements | Date-aware supersession; future documents are "scheduled" and not counted |
| L5 | Undated amendments were applied by one function and ignored by another | Required at creation; legacy ones reported and never applied |
| L6 | Amendment rows could appear as "expiring" and showed the revised contract end as their own expiry | Expiring filter restricted to agreements; amendment rows show their in-force end |
| L7 | Dashboard/list "status" of an amendment came from the revised contract end date | Status uses the amendment's own window |

**Security and integrity:** visibility could leak through versions (L-V1); vendor rename could shadow another vendor's alias (V1); merge aborted on a legacy alias conflict and did not scope by organisation (V2); weaker upload validation (U1); download copies were not owner-only and purged lazily (D1); the credential-storage patch did not purge a persisted password on *write* (C1) and could silently stop applying if upstream changed `main.js` (C2: now raises instead).

**Found only by running a real browser (none were visible to API or handler tests):**

| # | Bug | Fix |
|---|---|---|
| B1 | **The whole UI failed to render** ("Loading..." forever): Gradio 4's Dataframe frontend crashes on zero-row tables / fixed column counts | Tables follow upstream's conventions; an empty result is one blank row |
| B2 | **Every row click in Contracts and Vendors failed**: `SelectData.row_value` does not exist in Gradio 4.39 (upstream's locked version). The Phase 1 handler tests used a fake event with that attribute, which hid it | The clicked row is read from the table data (also correct after sorting); unit-tested |
| B3 | Phone layout: the contracts table collapsed into unreadable slivers and rendered no rows | Table scrolls inside its own box (min width); deadline rows stack |
| B4 | Theme still showed upstream green/blue (labels, primary buttons); table text was monospace and wrapped mid-word ("terminate d") | DealWise primary hue, button colours, proportional table font, column widths |

**Verification performed** (see the report for numbers): unit/regression tests; the running app driven over HTTP with three sessions; the same app driven in a real headless Chromium 131 (login, every DealWise tab, add/duplicate/edit/invalid/delete, vendors, security page, tablet and phone widths, dark mode) with screenshots inspected by eye.

**Still not verified:** other browsers (Firefox, Safari), real touch devices, screen readers / accessibility audit, Docker and `scripts/` install paths, anything requiring a live LLM. In the test sandbox the upstream page's third-party scripts (CDN) could not load, so the upstream PDF viewer and mention autocomplete were not exercised.

**Remaining limitations:** see README ("Not implemented yet") and section 10; additionally: contracts owned by a deleted user stay visible only to admins if private (no ownership transfer yet); amendments to renewal terms such as auto-renew notice days are not modelled (only value and end date are layered); SQLite `ALTER TABLE` migrations cannot add CHECK constraints or indexes to existing columns; the redaction filter covers DealWise and root log handlers only, not upstream `print()` calls (to be resolved before Phase 2 routes contract text through them).

## 12. Stabilisation round (this branch): resolved issues

Verified against the real Gradio 4.39.0 and Python 3.11, with a live server and a real browser.

| # | Issue | Resolution |
|---|---|---|
| A | Row clicks in Contracts/Vendors failed: `SelectData` has no `row_value` | Introspected the installed class: it exposes `index` (`[row, col]`), `value`, `selected`, `target`. The clicked row is now read from the table's own data (correct after sorting). Regression tests use the **real** `gr.SelectData`, pin its API, forbid `row_value`, and fail if a new `SelectData` callback is added without a test |
| B | Stale vendor details after filtering | After every list refresh the selection survives only if the record is still in the visible results; otherwise the whole panel is reset. Same rule applied to contracts, and it also clears form values and the download link on delete, merge, filter, sign-out and user change (previously a signed-in user's details stayed on screen for the next user of the same browser session) |
| C | Amendment lifecycle | Validity window kept separate from the revised terms; expired amendments no longer apply; overlapping amendments layer deterministically; revisions supersede only from their effective date; undated documents are never guessed (24 regression tests incl. boundary dates) |
| D | Inherited Chat/Files vs DealWise visibility | See 12.1 |
| E | Undeclared / over-broad dependencies | See 12.2 |
| F | Tests assumed POSIX file modes | Skipped on Windows |
| G | `evt.row_value`-style assumptions elsewhere | Audited: only two callbacks use `SelectData` |

### 12.1 Data-access path audit (bug D)

| Path | Finding | Control |
|---|---|---|
| Upload / storage | Files in a DealWise-controlled folder, blocked from Gradio file serving | Download only through an authorised service call; owner-only copy, purged hourly |
| Ingestion / indexing | DealWise writes text only to its own `dw_*` tables. It does **not** write to the shared upstream index | Test fails if any DealWise module imports `ktem.index`, `kotaemon.indices`, `ktem.reasoning` or `ktem.pages.chat` |
| Retrieval / Q&A | Per-contract BM25 over that contract's pages, after the visibility check | Hidden and missing contracts return the identical error; canary-string tests show nothing from a private contract reaches another user's answers |
| Inherited Chat/Files | Shared index (its "private" option is off by default); would not enforce DealWise visibility | Tabs **hidden by default** (`DEALWISE_LEGACY_WORKSPACE`), policy unit-tested, verified in a real browser. Hiding is not the control; isolation by construction is |
| Search / dashboard / vendors | All built from the caller's visible set | Existing tests + live checks with three sessions |
| Alternate endpoints | Gradio exposes every handler | Handlers re-resolve the user from server-side state on every call; live checks as bob, carol and a signed-out session against the real extract/analyse/ask endpoints returned nothing |
| Roles | Admins see all contracts; owners edit; viewers read results but cannot run or review | Tests |

**Residual risk:** with `DEALWISE_LEGACY_WORKSPACE=true`, anyone can upload a restricted contract into the shared index by hand. The Security & Privacy page warns about this.

### 12.2 Dependency audit

* `uv.lock` is a universal lock with explicit Python 3.11 and Windows forks. For Windows/3.11 it resolves to 257 packages, all with Windows wheels except three pure-Python sdists (`html2text`, `pypika`, `umap-learn`; no compiler needed).
* A fresh unpinned resolve moves **167 of those 257 packages** (e.g. langchain 0.2 to 1.x, protobuf 4 to 7, pyarrow 16 to 26, anthropic 0.x to 2.x); this is why errors appeared one at a time.
* Verified: with the lock closure (261 packages, core only, no torch) every one of the 266 modules in `kotaemon`, `ktem` and `dealwise` imports (re-checked on the final code), and `uv pip check` is clean. With a fresh resolve, 43 modules fail. LangChain 1.x fails on `langchain.schema`; the 0.3.x set also fails (a metaclass conflict at import) and is **not** a workable downgrade. Two modules also failed on undeclared imports (`httplib2`, `cachetools`).
* Changes made: LangChain family bounds tightened to the locked 0.2 line; `httplib2`/`cachetools` declared; `dealwise` added as a workspace member; `uv.lock` regenerated with **zero version changes** (only the lock-format revision differs, because a newer `uv` wrote it).
* `kotaemon[all]` (the root project's dependency) pulls `torch`, `sentence-transformers` and `llama-cpp-python`: do not install it.
* Not tested here: an actual Windows install. All verification ran on Linux with Python 3.11.
* Gradio 5+ validates dropdown values against construction-time choices; DealWise relies on dynamic choices, so do not upgrade Gradio without revisiting that.

## 13. Phase 2 architecture: contract intelligence

```
stored file -> ingest -> dw_document / dw_document_page   (text + citation locator per page)
                              |
        rules (default)  +  optional AI  ->  candidates
                              |  validate type, then verify the excerpt exists in the page text
                              v
        dw_extracted_field (status: evidence_found | no_evidence | not_found, page, excerpt, method, model)
        dw_risk_flag       (present => excerpt required; missing => no excerpt, says so)
        dw_extraction_run  (mode, model, location, who/when)  +  dw_audit_log (ids and field names only)
                              |
                      Q&A: verified field -> quoted passages -> verified AI answer
```

Principles enforced by tests: a value is a *fact* only with evidence found in the stored text; nothing is guessed (ambiguous numeric dates are not parsed); AI output cannot create evidence; no document text in logs or the audit log; every service method refuses strangers identically; the AI trust boundary (opt-in, external-model policy, untrusted-document prompt, strict JSON) is covered by 25+ tests.

Schema changes: five new tables (`dw_document`, `dw_document_page`, `dw_extraction_run`, `dw_extracted_field`, `dw_risk_flag`); created automatically at start-up; no Phase 1 table is altered, and an existing Phase 1 database upgrades in place (tested).

Bugs found by inspecting the running UI (not by the automated tests), then fixed with regression tests: the vendor field reported evidence from "the **other** party" for a vendor named "Other Co" (suffix stripping left a generic word); excerpts ended with the next clause's number.

## 14. Post-audit security remediation (December 2026)

Codex began remediation of six audit findings, then Claude continued the work. All changes
are on the `remediation` branch.

| # | Finding | Resolution | Tests |
|---|---|---|---|
| P1 | AI Q&A accepted false answers with valid citation IDs | Sentence-level grounding check: ≥60% of content words in each answer sentence must appear in a cited passage. Invented claims are rejected; close paraphrasing is accepted. | 8 Q&A tests including adversarial (fabricated, partly-supported, mixed) |
| P2 | Inherited Chat/Files endpoints callable when tabs hidden | `ktem/main.py`: entire Chat/Files block wrapped in `if build_legacy_workspace:`; components and handlers are not registered when disabled (down from 250 inherited endpoints to 17) | Structural test verifying `build_legacy_workspace` guard in source |
| P2b | (**New finding**) Signed-out user could call `create_user` API endpoint directly | `ktem/pages/resources/user.py`: `_require_admin()` guard added to `create_user`, `save_user`, `delete_user`; event registration includes `user_id` | 11 auth tests (structural + logic) |
| P3 | Exact vendor-name match exposed private aliases/website/notes | `services/vendors.py`: exact and alias matches on vendors the caller cannot see raise `Conflict` instead of silently reusing | Tests for hidden exact name, hidden alias, metadata non-exposure |
| P4 | `os.chmod(0o600)` does not restrict Windows NTFS permissions | `secure_path()` uses `icacls` on Windows (try-except with warning on failure); enforces `0o600`/`0o700` on POSIX | POSIX permission test |
| P5 | DOCX ZIP bomb passed upload validation | Aggregate uncompressed-size limit (250 MB), compression-ratio limit (100:1), path traversal and encrypted entry rejection | Tests for 100:1, 500:1 bombs, path traversal, zero-size entries |
| P6 | No migration version tracking | `dw_schema_migration` table; `init_db` always runs idempotent `create_all` + `ensure_columns`; version records are audit trail only | Migration upgrade tests from Phase 1 and Phase 2 baselines |

**Residual risks (documented, not fixed):**
- LLM/embedding/index/reranking/MCP admin handlers in the Resources tab lack backend
  auth checks. These are configuration tools that don't expose user data or contract
  content. Tab visibility is admin-only. Proper fix requires refactoring Gradio event
  wiring to inject `user_id`.
- Windows `icacls` logs a warning instead of raising on failure (by design: the host's
  default ACL applies). Manual verification on Windows is recommended.
- AI mode has not been run against a live provider.

## 15. Phase 3 implementation: deal evaluation [R3]

Implemented in `services/evaluation.py` (retrieval) and `intelligence/comparison.py` (comparison),
surfaced in the **Deal Evaluation** tab.

**Retrieval.** `EvaluationService.find_references` applies `visible_clause(user)` **and**
`role == 'historical'` in the SQL query itself, so a hidden document or another proposal can
never reach the ranking step [R4]. Amendments are excluded (they are not separate agreements;
the base document is compared instead). Candidates are ranked by same vendor (100), same
category (40), same currency (10), value proximity (up to 25, scaled by closeness) and recency
(up to 15, over a five-year window). Every point scored produces a human-readable reason that
is shown next to the reference, so the choice is auditable.

**Comparison.** Seven fixed categories (financial, payment, term and renewal, termination,
liability and indemnity, legal and governance, obligations). Each term is classified:

| Classification | Meaning |
|---|---|
| `direct` | Same unit and type; values placed side by side |
| `caveat` | Comparable but with a stated reservation (different currency, free text, scope assumption) |
| `none` | Missing on one side, or structurally different: both texts shown, no verdict |

Verdicts are produced only where there is a defensible direction, and always carry a reason
**and** the evidence locators:

* `contract_value` — same currency only; percentage difference stated; carries an explicit
  caveat that scope equivalence is **not** verified. Different currencies are never converted.
* `notice_period_days` — shorter notice is favourable (easier exit), with the mutual-obligation
  assumption stated. A difference of 5 days or less is reported as similar, not as a win.
* `auto_renewal` — automatic renewal is unfavourable (lock-in), consistent with the risk rules.
* Free text (governing law, liability wording, indemnity, obligations) — identical wording is
  the only verdict given; otherwise both excerpts are shown side by side with no verdict.

**No single score.** `ComparisonReport` deliberately exposes `verdict_counts` (a count per
verdict) and has no `score` or `overall` attribute; a test asserts those attributes do not exist.

**Proposals in the UI.** Contracts > Add contract has a *Document role* control. Proposals are
excluded from every dashboard figure by the existing `role='historical'` filters [R4], and are
the only documents the Deal Evaluation tab lists.

Covered by 31 tests (`test_evaluation.py`, `test_evaluation_ui.py`): historical-only retrieval,
visibility isolation (including a canary test), amendment exclusion, verdict reasoning, evidence
locators, currency non-conversion, missing values never guessed, and the no-single-score rule.

## 16. Extraction accuracy benchmark

The audit previously recorded that there was no accuracy benchmark. There is now one.

**Corpus.** 12 documents generated to look like real contracts: justified body text, running
headers and footers with page numbers, clauses that wrap mid-phrase, signature blocks, a day-rate
table in a DOCX, an amendment, an image-only scan, and drafting conventions from the US, UK,
India, Australia, Canada and Singapore. Ground truth was written by reading each document.

**Method.** Three corpora, used in order: a tuning set (6 documents), a hold-out set (3), and a
validation set (3) run once before any further change.

| Corpus | Before fixes | After fixes |
|---|---|---|
| Tuning (6 docs, 58 field checks) | 76% | 100% |
| Hold-out (3 docs, 33 checks) | 73% | 100% |
| Validation (3 docs, 33 checks, unseen) | — | **97% on first run**, 100% after the one failure was fixed |

**The honest number is 97%**: that is the rate measured on documents the rules had never been
exposed to. The 100% figures come from documents that were then used to correct the rules.
False positives were zero throughout: the rules never invented a value, and every remaining
error was a miss or a wrong pick, not a fabrication.

**Limitations of this benchmark.** The documents are written to be realistic but are not real
customer contracts; they are all in English; and the same person wrote both the documents and
the ground truth. It measures whether the rules survive real *formatting* and common drafting
variation. It does not measure performance on genuinely adversarial or badly scanned material.

Nine bugs were found and fixed this way, each now covered by a regression test in
`tests/test_extraction_real_documents.py`. The most serious: `effective_date` returned the
signing date rather than the commencement date on half the corpus, and line-wrapped clauses
matched nothing at all.

## 17. Phase 4 implementation: outcomes and vendor performance [R4]

Implemented in `db/models.py` (`dw_outcome`, `dw_outcome_issue`), `services/outcomes.py` and
the **Outcomes** tab.

**Outcomes are user-entered.** `OutcomeService` reads no contract text, no extracted field and
no AI output. One outcome per contract (unique constraint), recording status
(completed / terminated early / ongoing), on-time, in-budget, quality 1-5, would-use-again,
actual spend with its currency, end date, notes, and any number of issues categorised
(delivery, quality, support, billing, compliance, security, communication) and graded
low / medium / high.

**[R4] Historical only, twice over.** `record()` refuses a proposal with a clear message, and
`dw_outcome` carries a `CHECK (contract_role = 'historical')` constraint as the backstop. The
role is re-read from the contract on every write so it cannot drift. A test bypasses the
service and asserts the database rejects the row.

**Vendor performance is derived, never stored.** There is no score column anywhere; a test
asserts `dw_vendor` has no `score`/`rating`/`performance` column. `vendor_performance()`
computes every figure on demand by joining outcomes through `vendor_id`, filtered by
`visible_clause`, so two users with different visibility legitimately see different numbers.

**Small samples are reported as such.** Every rate is a `Rate(yes, n)` that refuses to produce
a percentage below `MIN_OUTCOME_SAMPLE` (3) and returns "insufficient data" with the sample
size instead. Average quality behaves the same way. `coverage_note` states what the figures
cover, what they exclude, and — when there are no outcomes at all — that performance is never
inferred from contract text.

**Currencies are never summed across**, as everywhere else: actual spend is grouped by currency.

**Dashboard.** A new tile shows outcome *coverage* (ended agreements that have been reviewed)
and a breakdown of recorded issues by severity. It is deliberately a coverage figure, not a
score.

Covered by 50 tests (`test_outcomes.py`, `test_outcomes_ui.py`) plus 8 end-to-end checks over
the real-document corpus: the database constraint, cross-user isolation, the insufficient-data
rule, currency separation, derived-not-cached behaviour, and proposals never being reviewable.

## 18. Phase 5 implementation: evidence-gated recommendations and reports

Implemented in `intelligence/recommendations.py` and `services/report.py`, surfaced in the
Deal Evaluation tab.

**The gate.** A recommendation is emitted only when the evidence for it exists, and it always
carries that evidence. There is no default advice and no fallback that guesses. Three sources,
each gated differently:

| Source | Gate |
|---|---|
| Comparison verdicts (Phase 3) | Only where a verdict was produced. A free-text term with no verdict never becomes advice |
| Risk findings (Phase 2) | Only for rules mapped to an action; a `present` finding must carry the excerpt it matched, or it is dropped |
| Recorded outcomes (Phase 4) | Only at or above `MIN_OUTCOME_SAMPLE` (3). Below that the vendor is reported as having no established track record, never as a bad one |

**Gaps are first-class.** `RecommendationSet.gaps` records what could *not* be assessed and
why: no comparable contract, too few outcomes, terms compared but not judged, no risk analysis.
The report gives them their own section so a reader can tell "checked and fine" apart from
"not checked".

**Correlation, not cause.** Every statement derived from recorded outcomes says so explicitly
("past delivery is correlated with future delivery, not a cause of it"), as section 5 requires.

**Dates get a difference, not a verdict.** A later expiry is good value or unwanted lock-in
depending on the deal, so date terms are classified `direct` and reported as a factual
difference with no verdict — rather than being lumped in with free text.

**Reports.** `ReportService` joins extraction, comparison, outcomes and recommendations into
one document and exports it as Markdown or a self-contained HTML page (no scripts, no external
requests, prints cleanly). All document-derived text is HTML-escaped; a test feeds a proposal
containing `<script>` and asserts it cannot inject markup.

Covered by 41 tests (`test_recommendations.py`, plus report tests in `test_evaluation_ui.py`)
and 10 end-to-end checks over the real-document corpus.

## 19. Outstanding issues and next steps

| Area | Issue | Plan |
|---|---|---|
| OCR | Scanned documents are detected, not read | Plug an engine into `OcrBackend` (Tesseract, or Kotaemon's Azure/Adobe readers) |
| AI mode | Implemented against a fake model in tests and checked with a local stub only; never run against a live provider | Run with a real key/Ollama and measure extraction accuracy on a labelled set |
| Extraction accuracy | **Benchmarked** (section 17): 100% on a 12-document labelled corpus, 97% measured on documents the rules had never seen. Corpus is synthetic-but-realistic, not real customer contracts | Re-measure on real contracts once available; extend the corpus to non-English drafting |
| Review UI | **Done**: accept / reject / correct in the Contract Intelligence tab | — |
| Retrieval | Lexical (BM25) only, one contract at a time | Phase 3: reuse Kotaemon embeddings for cross-contract similarity, scoped by `doc_ids` and visibility |
| Storage | Document text and files are unencrypted at rest | Optional encryption / documented host hardening |
| Upstream `print()` calls | Can log retrieved text in the inherited Chat path | Inherited workspace is hidden; route through the redacting logger before enabling AI over contract text in that path |
| Login | Credentials travel as a Gradio session value; throttle is per process | SSO (`KH_SSO_ENABLED`) for multi-user deployments |
| Windows | Not run on Windows by me | Follow README setup; report any failure |
| Gradio upgrade | Dynamic dropdown choices break on Gradio 5 | Pin to 4.x until reviewed |
