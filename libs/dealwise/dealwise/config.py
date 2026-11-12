"""Runtime configuration, read from environment variables (never hard-coded)."""

import os
import tempfile
import time
from pathlib import Path

from decouple import config


def max_upload_bytes() -> int:
    return config("DEALWISE_MAX_UPLOAD_MB", default=50, cast=int) * 1024 * 1024


def persist_login() -> bool:
    """Keep browser credentials across browser restarts (less secure)."""
    return config("DEALWISE_PERSIST_LOGIN", default=False, cast=bool)


def require_strong_admin() -> bool:
    """Refuse to start while the default admin/admin credentials are valid."""
    return config("DEALWISE_REQUIRE_STRONG_ADMIN", default=False, cast=bool)


def legacy_workspace_enabled() -> bool:
    """Show the inherited Kotaemon Chat/Files tabs (shared index, no DealWise visibility rules)."""
    return config("DEALWISE_LEGACY_WORKSPACE", default=False, cast=bool)


def external_llm_policy() -> str:
    """What to do when AI-assisted analysis would send contract text to an EXTERNAL provider.

    'confirm' (default): the user must tick an explicit confirmation each time;
    'deny': external providers are never used (local models only);
    'allow': no per-run confirmation (for organisations that have approved the provider).
    """
    v = config("DEALWISE_EXTERNAL_LLM", default="confirm").strip().lower()
    return v if v in ("confirm", "deny", "allow") else "confirm"


def enabled() -> bool:
    return config("DEALWISE_ENABLED", default=True, cast=bool)


def storage_root(base: str | Path | None = None) -> Path:
    """Directory for original contract files (not served by Gradio)."""
    if base is None:
        from theflow.settings import settings

        base = getattr(settings, "KH_FILESTORAGE_PATH", "./dealwise_files")
    root = Path(base) / "dealwise"
    root.mkdir(parents=True, exist_ok=True)
    return root


DOWNLOAD_TTL_SECONDS = 3600


def download_dir() -> Path:
    """Folder for authorised download copies.

    It lives INSIDE Gradio's cache directory on purpose: Gradio does not make a second
    copy of files already in its cache, so this folder holds the only plaintext copy and
    ``purge_downloads`` can remove it. (If GRADIO_TEMP_DIR is unset, Gradio's default
    cache is ``<system temp>/gradio``.)
    """
    base = os.environ.get("GRADIO_TEMP_DIR") or str(Path(tempfile.gettempdir()) / "gradio")
    d = Path(base) / "dealwise_downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def purge_downloads(max_age: int = DOWNLOAD_TTL_SECONDS) -> int:
    """Delete download copies older than ``max_age`` seconds. Returns files removed."""
    removed = 0
    cutoff = time.time() - max_age
    for p in download_dir().rglob("*"):
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
            elif p.is_dir() and not any(p.iterdir()):
                p.rmdir()
        except OSError:
            pass
    return removed
