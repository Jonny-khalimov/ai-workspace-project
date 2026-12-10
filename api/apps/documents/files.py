"""Pure helpers for uploaded files: names, checksums, storage paths. No I/O."""

import hashlib
import re
import unicodedata
from urllib.parse import unquote
from uuid import UUID

from core.ingestion.models import FileType

MAX_SAFE_NAME = 80


def repair_filename(filename: str) -> str:
    """Undo the two common ways a Korean file name arrives garbled.

    1. Mojibake: UTF-8 bytes read as Latin-1/CP1252, e.g. "붙임" -> "ë¶\\x99ì\\x9e\\x84".
       Older websites send the name in a header the browser decodes as Latin-1, so the
       file is SAVED on disk with that broken name. Encoding back to Latin-1/CP1252 and
       decoding as UTF-8 restores it. A real Latin-1 name like "café.pdf" is not valid
       UTF-8 after this, so it is left alone.
    2. Percent-encoding: some HTTP clients send "%EB%B6%99%EC%9E%84.hwp".
    """
    name = filename
    if re.search(r"%[0-9A-Fa-f]{2}", name):
        decoded = unquote(name, errors="strict") if _is_valid_percent_utf8(name) else name
        if decoded != name:
            name = decoded
    if any("\x80" <= ch <= "\xff" for ch in name) or any(ch in _CP1252_ONLY for ch in name):
        for codec in ("latin-1", "cp1252"):
            try:
                restored = name.encode(codec).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if restored != name and any(ord(ch) > 0x7F for ch in restored):
                return restored
    return name


# Characters CP1252 shows for bytes 0x80-0x9F (where Latin-1 has invisible control codes).
_CP1252_ONLY = set(bytes(range(0x80, 0xA0)).decode("cp1252", errors="ignore"))


def _is_valid_percent_utf8(name: str) -> bool:
    try:
        unquote(name, errors="strict")
    except UnicodeDecodeError:
        return False
    return True


def normalize_filename(filename: str) -> str:
    """Repair garbled names, Unicode NFC, drop any folder part.

    macOS sends Korean file names decomposed (NFD): "한" arrives as the jamo
    "ㅎ"+"ㅏ"+"ㄴ". It looks the same but is a different string, so searching,
    sorting and duplicate checks would break. NFC recombines it into "한".
    """
    # NFC first too: macOS stores the garbled "ë" as "e" + a combining mark (NFD), which
    # is not a Latin-1 character, so the repair only works on the recomposed form.
    name = unicodedata.normalize("NFC", repair_filename(unicodedata.normalize("NFC", filename or "")))
    name = name.replace("\\", "/").rsplit("/", 1)[-1]  # "C:\\docs\\a.pdf" or "../a.pdf" -> "a.pdf"
    return name.strip().strip(".") or "document"


def display_title(filename: str) -> str:
    """The Korean title we show in the UI: the normalized name without its extension."""
    name = normalize_filename(filename)
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.strip() or "document"


def safe_storage_name(filename: str, file_type: FileType) -> str:
    """An ASCII-only name for the Storage path (Storage keys reject many non-ASCII characters).

    "연차 규정(2024).hwp" -> "2024.hwp"; "한글.hwp" -> "document.hwp". The Korean title
    is kept in the database, so nothing is lost; the path stays unique via document_id.
    """
    stem = display_title(filename)
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_stem).strip("-._")[:MAX_SAFE_NAME]
    return f"{ascii_stem or 'document'}.{file_type}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def storage_folder(org_id: UUID, team_id: UUID, document_id: UUID, owner_id: UUID | None = None) -> str:
    """{org_id}/{team_id}/{document_id}: the Storage policies check the first two parts.
    Private documents (Feature 2): {org_id}/private/{owner_id}/{document_id}, readable only by the owner."""
    if owner_id is not None:
        return f"{org_id}/private/{owner_id}/{document_id}"
    return f"{org_id}/{team_id}/{document_id}"
