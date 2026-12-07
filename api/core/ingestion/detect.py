"""Detect the REAL file type from its bytes ("magic bytes"), not from the name.

A file called report.pdf can be anything. The first bytes of a file usually say
what it really is:
  PDF  -> starts with "%PDF-"
  HWP  -> an OLE "compound file" (D0 CF 11 E0 ...) containing a FileHeader stream
          that starts with "HWP Document File"
  DOCX / XLSX / HWPX -> all ZIP files ("PK\\x03\\x04"); we look inside:
          word/document.xml -> DOCX, xl/workbook.xml -> XLSX,
          mimetype "application/hwp+zip" + Contents/ -> HWPX
"""

import io
import zipfile

import olefile

from core.ingestion.errors import UnsupportedFileError
from core.ingestion.models import FILE_TYPES, FileType

PDF_MAGIC = b"%PDF-"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
HWP_SIGNATURE = b"HWP Document File"

# A ZIP whose files unpack to more than this is refused (protects against "zip bombs").
MAX_UNZIPPED_BYTES = 300 * 1024 * 1024


def detect_type(data: bytes) -> FileType | None:
    """Return the real type, or None if it is none of the supported types."""
    if PDF_MAGIC in data[:1024]:  # usually at byte 0; some PDFs have a few junk bytes first
        return "pdf"
    if data.startswith(OLE_MAGIC):
        return "hwp" if _is_hwp(data) else None
    if data.startswith(ZIP_MAGIC):
        return _zip_type(data)
    return None


def check_file(data: bytes, filename: str) -> FileType:
    """Validate an upload: allowed extension AND content matching that extension."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in FILE_TYPES:
        allowed = ", ".join(t.upper() for t in FILE_TYPES)
        raise UnsupportedFileError(f"'.{extension or '?'}' files are not supported. Allowed: {allowed}.")
    detected = detect_type(data)
    if detected is None:
        raise UnsupportedFileError(
            f"This file is named .{extension} but its content is not a valid {extension.upper()} file."
        )
    if detected != extension:
        raise UnsupportedFileError(
            f"This file is named .{extension} but it is actually a {detected.upper()} file. "
            "Rename it or save it in the right format."
        )
    return detected


def _is_hwp(data: bytes) -> bool:
    try:
        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            if not ole.exists("FileHeader"):
                return False
            return bool(ole.openstream("FileHeader").read(32).startswith(HWP_SIGNATURE))
    except OSError:
        return False


def _zip_type(data: bytes) -> FileType | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if sum(i.file_size for i in infos) > MAX_UNZIPPED_BYTES:
                raise UnsupportedFileError("This file unpacks to an unreasonably large size and was refused.")
            names = {i.filename for i in infos}
            if "word/document.xml" in names:
                return "docx"
            if "xl/workbook.xml" in names:
                return "xlsx"
            if "mimetype" in names and any(n.startswith("Contents/") for n in names):
                mimetype = zf.read("mimetype")[:100].decode("ascii", "replace").strip()
                if mimetype == "application/hwp+zip":
                    return "hwpx"
    except zipfile.BadZipFile:
        return None
    return None
