# DealWise

**AI-Powered Contract & Deal Intelligence Platform**

DealWise helps organisations manage agreements, track vendors and lifecycles, and understand what their contracts actually say, with every extracted fact traced back to the page it came from.

## Project Status

**All five phases implemented.** Foundation, Contract Intelligence (security-remediated), Deal Evaluation, Outcomes, and Decision Support.

| Capability | Status |
|---|---|
| Contract repository, vendors, dashboard, lifecycle (amendments / renewals / revisions) | Implemented |
| Contract-level visibility, user roles, audit log, password hardening | Implemented |
| Document ingestion: PDF (real page numbers), DOCX, TXT, HTML | Implemented |
| Scanned / image-only documents | **Detected and reported; OCR itself is not included** (partial) |
| Structured extraction (18 fields) with page + verbatim excerpt for every value | Implemented (rule-based, English contracts); **97% accuracy measured on unseen documents** |
| AI-assisted extraction and answers (optional, opt-in, evidence-checked) | Implemented; **needs a configured model and has not been run against a live provider** |
| Risk screening (evidence-based, 14 rules incl. missing clauses) | Implemented |
| Question answering on one contract, with page citations | Implemented |
| Human review (accept / reject / correct) of extracted fields | Implemented (Contract Intelligence > Extracted fields) |
| Proposal evaluation: per-category comparison against historical contracts | Implemented (Phase 3) |
| Recorded outcomes and vendor performance derived from them | Implemented (Phase 4) |
| Evidence-gated recommendations and exportable reports | Implemented (Phase 5) |

## Features

### Contract Repository & Vendors
- Upload, organise, search and filter contracts; per-contract visibility (organisation / private).
- Lifecycle: amendments, renewals and revisions with a validity window that is separate from the revised terms; "which version was active on date D".
- Central vendor records with aliases, duplicate detection and administrator merge.
- Dashboard: agreements, deadlines, value per currency (never summed across currencies).

### Contract Intelligence (Phase 2)
- **Evidence for every value.** A value is shown as a fact only if a verbatim excerpt supporting it is found in the stored text. Otherwise it is shown as *Not found* (nothing in the contract) or *NOT verified* (an AI suggestion that the document does not support).
- **Rules first, AI optional.** The default mode runs entirely on your server. AI-assisted mode sends text to the configured model only if you choose it, and, for non-local models, confirm each time (`DEALWISE_EXTERNAL_LLM`: `confirm` | `deny` | `allow`). Model replies are parsed strictly, the contract is treated as untrusted input, and invented quotations are rejected.
- **Risk screening.** Auto-renewal, long notice periods, one-sided termination, unlimited liability, unilateral price changes, broad indemnities, vague wording, and missing essential clauses. Each finding explains why it was flagged and cites its source. *Not legal advice.*
- **Questions about a contract.** Answers come from verified fields, quoted passages, or an AI answer that must cite passages that were actually supplied. If nothing relevant exists the answer says so.
- **Human review.** Accept, reject or correct any extracted value. Rejected values stop being used as facts (including by Q&A); corrections are kept alongside the original with their history.

### Deal Evaluation (Phase 3)
- **Upload a proposal.** Set a document's role to *Proposal* when adding it. Proposals are kept out of every dashboard figure, count and total.
- **Comparable contracts are found for you**, ranked by vendor, category, currency, value proximity and recency, with the reason for each match shown. Retrieval is filtered to historical documents you are allowed to see, in the query itself.
- **Terms are compared per category** (financial, payment, term and renewal, termination, liability, legal, obligations) and are never reduced to a single score.
- **Every term is classified** as directly comparable, comparable with caveats, or not comparable. A term that is missing on either side is reported as missing, never guessed.
- **Verdicts carry their reasoning and evidence.** Each favourable/unfavourable/similar verdict states why, and names the pages it was read from. Currencies are never converted, and free-text clauses are shown side by side without a verdict.

### Outcomes and vendor performance (Phase 4)
- **Record what actually happened.** For any ended agreement: on time, in budget, quality (1-5), would you use them again, actual spend, and a list of specific issues by category and severity.
- **Outcomes are facts you enter, never inferences.** Nothing here reads contract text or AI output.
- **Vendor performance is derived, never stored.** There is no vendor score column; every figure is computed on demand by joining outcomes through the vendor, over the agreements you can see.
- **Small samples are said to be small.** Below 3 recorded outcomes a rate is reported as *insufficient data* instead of a percentage, and every figure states the sample it came from.
- **A vendor with no outcomes is described, not scored**: the page says so rather than guessing from their contracts.
- Proposals can never carry an outcome, enforced in the service layer and by a database constraint.
- The dashboard shows outcome *coverage* (how many ended agreements have been reviewed), not a performance score.

### Decision support and reports (Phase 5)
- **Recommendations are evidence-gated.** One is produced only when specific evidence supports it, and it always names that evidence: the clause it was read from, the comparison it came out of, or the sample of recorded outcomes behind it.
- Three gated sources: comparison verdicts (a term with no verdict never becomes advice), risk rules (a "present" finding must quote the text it matched), and recorded outcomes (used only at or above 3 outcomes).
- **What could not be assessed is reported too**, so you can tell "checked and fine" from "not checked".
- Anything drawn from past outcomes is phrased as a correlation, never a cause.
- **Export** the full report as a self-contained web page or Markdown: recommendations, gaps, vendor track record, the whole per-category comparison, risk findings and every extracted term with its page.

### Security & Access
- Authentication with salted PBKDF2 hashing, login throttling and session-only browser credentials.
- Every query is scoped by contract visibility; hidden contracts are indistinguishable from missing ones.
- The inherited Kotaemon Chat/Files workspace uses a shared index that does **not** enforce DealWise visibility. It is **disabled by default** (`DEALWISE_LEGACY_WORKSPACE=true` to enable it) — when disabled, its components and Gradio endpoints are not registered. DealWise never writes contract content into it (enforced by a test).
- User management endpoints (create, edit, delete users) require server-side admin authentication, preventing unsigned-in callers from creating accounts via the API.
- Uploaded DOCX/XLSX files are checked for ZIP bomb patterns (compression ratio, total uncompressed size, path traversal).
- On Windows, stored contract files are secured with NTFS ACLs via `icacls`; on POSIX, `0o600`/`0o700` permissions apply.
- Database migrations are tracked in `dw_schema_migration` and are fully idempotent.
- A Security & Privacy page lists each configured model (local or external, never showing keys) and what DealWise sends where.

## Technology Stack

Python 3.11, Gradio 4.39 (via the Kotaemon/KTEM application framework), SQLite with SQLAlchemy/SQLModel, PyMuPDF and python-docx (already part of the framework's core dependencies), pytest.

## Project Structure

```text
DealWise/
├── app.py, flowsettings.py
├── libs/
│   ├── dealwise/                 # the DealWise product
│   │   ├── dealwise/
│   │   │   ├── db/               # tables (dw_*) and migrations
│   │   │   ├── services/         # contracts, vendors, lifecycle, metrics, storage, evaluation
│   │   │   ├── intelligence/     # ingestion, extraction, risks, Q&A, comparison
│   │   │   ├── security/, ui/, devtools/
│   │   └── tests/                # 425 tests
│   ├── kotaemon/                 # upstream framework (retained)
│   └── ktem/                     # upstream Gradio application framework (retained)
├── DEALWISE_AUDIT.md             # architecture, security review, resolved/outstanding issues
├── pyproject.toml, uv.lock
└── NOTICE, LICENSE.txt
```

## Setup (Windows 11, Git Bash, Python 3.11, uv)

Use the project's `uv.lock` pins. Do **not** run `uv sync` or `pip install -e .` at the repository root: the root project depends on `kotaemon[all]`, which pulls in PyTorch, CUDA wheels and `llama-cpp-python` (needs a C++ compiler), none of which DealWise needs. Installing the packages separately avoids that.

```bash
uv venv --python 3.11 .venv                      # no --system-site-packages: global packages can shadow pinned ones

# pinned dependency closure from uv.lock (about 260 packages, no torch)
uv export --frozen --no-dev --no-hashes --no-emit-project --no-emit-workspace --package kotaemon -o req-kotaemon.txt
uv export --frozen --no-dev --no-hashes --no-emit-project --no-emit-workspace --package ktem     -o req-ktem.txt
uv pip install --python .venv/Scripts/python.exe --no-deps -r req-kotaemon.txt -r req-ktem.txt

# the three local packages
uv pip install --python .venv/Scripts/python.exe --no-deps -e libs/kotaemon -e libs/ktem -e libs/dealwise
uv pip install --python .venv/Scripts/python.exe pytest

uv pip check --python .venv/Scripts/python.exe   # expect: All installed packages are compatible
```

**Already installed with `uv pip install -e ...` and seeing `langchain.schema` / `huggingface_hub` errors?** Run the same `uv pip install ... -r req-*.txt` line: it downgrades the mismatched packages in place. The framework needs the LangChain **0.2** line: 1.x fails (`langchain.schema` was removed) and 0.3.x fails at import (a metaclass conflict). Do not install the unpinned dependency ranges.

### Configuration

Copy `.env.example` to `.env` (never commit it). Nothing is required to start, but set a strong admin password **before first start**:

| Variable | Default | Purpose |
|---|---|---|
| `KH_FEATURE_USER_MANAGEMENT_PASSWORD` | `admin` | Initial admin password. Change it. |
| `DEALWISE_REQUIRE_STRONG_ADMIN` | `false` | Refuse to start while admin/admin works |
| `DEALWISE_LEGACY_WORKSPACE` | `false` | Show the inherited Chat/Files tabs (shared index; not for restricted contracts) |
| `DEALWISE_EXTERNAL_LLM` | `confirm` | `confirm`, `deny` or `allow` for AI mode with non-local models |
| `DEALWISE_MAX_UPLOAD_MB` | `50` | Upload size limit |
| `DEALWISE_PERSIST_LOGIN` | `false` | Keep credentials after the browser closes (less secure) |
| `DEALWISE_ENABLED` | `true` | `false` runs the stock Kotaemon UI |

**API keys:** none are needed for Phase 1 or for rules-based Phase 2. For AI-assisted mode, configure a model in the app's Resources/Settings (or the provider variables in `.env.example`, e.g. `OPENAI_API_KEY`, or a local Ollama endpoint). Keys stay in `.env`/the app database, never in source control.

### Run and test

```bash
.venv/Scripts/python.exe app.py                  # http://127.0.0.1:7860
cd libs/dealwise && ../../.venv/Scripts/python.exe -m pytest
```

Optional: `python -m dealwise.devtools.seed_demo` adds labelled demo contracts (`--remove` deletes them); `python -m dealwise.devtools.browser_review` runs an automated browser review (needs `pip install playwright` and a Chromium).

## Roadmap

| Phase | Focus | Status |
|---|---|---|
| 1 | Foundation: repository, vendors, dashboard, lifecycle, access control | Implemented and stabilised |
| 2 | Contract intelligence: ingestion, extraction with provenance, risks, cited Q&A | Core implemented |
| 3 | Deal evaluation: compare a proposal with historical contracts | Implemented |
| 4 | Historical outcomes and vendor performance from recorded outcomes | Implemented |
| 5 | Evidence-gated decision support and reporting | Implemented |

## Important Notes

- Automated analysis can miss clauses and misread text. It is decision support, **not legal advice**.
- Configure credentials before exposing the application beyond your machine. Do not commit `.env` files, databases or `ktem_app_data/`.
- Contract text is stored unencrypted in the local SQLite database and file store; protect the host accordingly.
- Known limitations and outstanding issues are tracked in [`DEALWISE_AUDIT.md`](DEALWISE_AUDIT.md).

## Acknowledgements

DealWise builds upon and extends the Kotaemon and KTEM open-source framework components ([Cinnamon/kotaemon](https://github.com/Cinnamon/kotaemon)). Their original licensing, copyright notices and attribution are retained. The framework is distributed under the Apache License 2.0.

## License

This project retains the applicable Apache License 2.0 terms and upstream notices. See [LICENSE.txt](LICENSE.txt) and [NOTICE](NOTICE).
