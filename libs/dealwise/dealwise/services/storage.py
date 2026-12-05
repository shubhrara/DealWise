"""Safe storage of original contract files.

Files live under a DealWise-controlled directory with generated names. The
directory is NOT in a Gradio-served path; downloads go through an authorised
service call that copies the file to a temporary location.
"""

import hashlib
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from dealwise.constants import ALLOWED_EXTENSIONS
from dealwise.services.errors import ValidationError

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_MAGIC = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
    ".doc": (_OLE,),
    ".xls": (_OLE,),
}
_OOXML_DIR = {".docx": "word/", ".xlsx": "xl/"}
_TEXT_EXT = {".txt", ".md", ".html"}
_MAX_ZIP_ENTRIES = 20000
_MAX_OOXML_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
_MAX_OOXML_COMPRESSION_RATIO = 100


@dataclass
class StoredFile:
    rel_path: str
    file_name: str
    size: int
    sha256: str


def display_name(name: str) -> str:
    """Original file name for display: path stripped, control characters removed."""
    base = os.path.basename((name or "").replace("\\", "/"))
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    return base[:200] or "document"


def sanitize_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/"))
    base = re.sub(r"[^A-Za-z0-9._ ()\-]", "_", base).strip(" .")
    return base[:150] or "document"


def sha256_of(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fi:
        for block in iter(lambda: fi.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def validate_upload(path: str | Path, original_name: str, max_bytes: int) -> str:
    """Return the lower-cased extension or raise ValidationError."""
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"File type '{ext or 'unknown'}' is not supported. Allowed: "
            + ", ".join(ALLOWED_EXTENSIONS)
        )
    if not os.path.isfile(path):
        raise ValidationError("The upload is not a regular file.")
    size = os.path.getsize(path)
    if size == 0:
        raise ValidationError("The file is empty.")
    if size > max_bytes:
        raise ValidationError(
            f"The file is larger than the {max_bytes // (1024 * 1024)} MB upload limit."
        )
    with open(path, "rb") as fi:
        head = fi.read(8192)
    if ext == ".pdf" and b"%PDF" not in head[:1024]:
        raise ValidationError("The file does not look like a valid PDF.")
    if ext in _MAGIC and not any(head.startswith(m) for m in _MAGIC[ext]):
        raise ValidationError(f"The file content does not match its {ext} extension.")
    if ext in _OOXML_DIR:
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                infos = z.infolist()
        except zipfile.BadZipFile:
            raise ValidationError(f"The file does not look like a valid {ext} document.")
        total_uncompressed = 0
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts or info.flag_bits & 0x1:
                raise ValidationError("The Office document contains an unsafe archive entry.")
            if info.is_dir():
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > _MAX_OOXML_UNCOMPRESSED_BYTES:
                raise ValidationError("The Office document expands beyond the supported size limit.")
            if info.file_size and (not info.compress_size or info.file_size / info.compress_size > _MAX_OOXML_COMPRESSION_RATIO):
                raise ValidationError("The Office document has a suspicious compression ratio.")
        if (
            len(names) > _MAX_ZIP_ENTRIES
            or "[Content_Types].xml" not in names
            or not any(n.startswith(_OOXML_DIR[ext]) for n in names)
        ):
            raise ValidationError(f"The file does not look like a valid {ext} document.")
    if ext in _TEXT_EXT and b"\x00" in head:
        raise ValidationError("The file is not a text document.")
    return ext


_log = __import__("logging").getLogger("dealwise.storage")


def secure_path(path: str | Path, *, directory: bool = False) -> None:
    """Apply the strongest portable local-file protection available.

    POSIX modes are meaningful on Unix.  On Windows, chmod cannot create a
    private ACL, so try the built-in ``icacls`` utility. If icacls fails
    (permissions, path issues, or unusual environments), log a warning and
    continue — the file is still stored, but the host's default ACL applies.
    The Security & Privacy page documents this boundary.
    """
    p = Path(path)
    if os.name != "nt":
        os.chmod(p, 0o700 if directory else 0o600)
        return
    user = os.environ.get("USERNAME")
    if not user:
        _log.warning("Cannot determine the Windows account for secure file storage at %s.", p)
        return
    permission = "(OI)(CI)F" if directory else "R,W"
    try:
        result = subprocess.run(
            ["icacls", str(p), "/inheritance:r", "/grant:r", f"{user}:{permission}",
             "/remove:g", "Users", "Authenticated Users", "Everyone"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            _log.warning("icacls failed for %s (exit %d): %s", p, result.returncode,
                         (result.stderr or result.stdout or "").strip()[:200])
    except Exception as exc:
        _log.warning("Could not apply Windows permissions to %s: %s", p, exc)


def save_file(
    src_path: str | Path, original_name: str, root: Path, org_id: str, sha256: str
) -> StoredFile:
    safe = sanitize_filename(original_name)
    rel = Path(re.sub(r"[^A-Za-z0-9_\-]", "_", org_id)) / sha256[:2] / uuid.uuid4().hex / safe
    dest = (root / rel).resolve()
    if root.resolve() not in dest.parents:
        raise ValidationError("Invalid storage path.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    secure_path(dest.parent, directory=True)
    shutil.copyfile(src_path, dest)
    secure_path(dest)
    return StoredFile(rel.as_posix(), display_name(original_name), dest.stat().st_size, sha256)


def resolve_path(root: Path, rel_path: str) -> Path:
    """Resolve a stored relative path, refusing anything outside the root."""
    p = (root / rel_path).resolve()
    if root.resolve() not in p.parents:
        raise ValidationError("Invalid storage path.")
    return p


def remove_file(root: Path, rel_path: str | None) -> None:
    if not rel_path:
        return
    try:
        p = resolve_path(root, rel_path)
        p.unlink(missing_ok=True)
        try:
            p.parent.rmdir()
        except OSError:
            pass
    except ValidationError:
        return
