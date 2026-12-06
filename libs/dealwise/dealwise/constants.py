DEFAULT_ORG_ID = "default"

ROLE_HISTORICAL = "historical"
ROLE_PROPOSAL = "proposal"
ROLES = (ROLE_HISTORICAL, ROLE_PROPOSAL)

STATUSES = ("draft", "active", "expired", "terminated")
# computed only (never stored): a document replaced by a later revision
STATUS_SUPERSEDED = "superseded"
# computed only: an amendment / renewal / revision whose effective date is in the future
STATUS_SCHEDULED = "scheduled"

REL_ORIGINAL = "original"
REL_AMENDMENT = "amendment"
REL_RENEWAL = "renewal"
REL_REVISION = "revision"
RELATION_TYPES = (REL_ORIGINAL, REL_AMENDMENT, REL_RENEWAL, REL_REVISION)
BASE_RELATIONS = (REL_ORIGINAL, REL_RENEWAL, REL_REVISION)

VIS_ORG = "organization"
VIS_PRIVATE = "private"
VISIBILITIES = (VIS_ORG, VIS_PRIVATE)

# Extensions the upstream readers can parse (used for Phase 2 indexing).
ALLOWED_EXTENSIONS = (
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".txt", ".md", ".html",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff",
)  # fmt: skip

# Similarity (difflib ratio on normalised names) above which a vendor name is
# treated as a possible duplicate and the user is asked to confirm.
SIMILAR_VENDOR_THRESHOLD = 0.88

# ---------------------------------------------------------------------------- Phase 4 --------
OUTCOME_STATUSES = ("completed", "terminated_early", "ongoing")
ISSUE_SEVERITIES = ("low", "medium", "high")
ISSUE_CATEGORIES = (
    "delivery", "quality", "support", "billing", "compliance", "security", "communication",
)  # fmt: skip
# [R4] below this many recorded outcomes a vendor statistic is reported as insufficient data
# rather than as a number: three contracts is the smallest set worth describing at all.
MIN_OUTCOME_SAMPLE = 3
