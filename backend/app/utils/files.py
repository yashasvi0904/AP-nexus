"""File-signature sniffing and filename sanitisation.

We identify files by their magic bytes, not by extension or the client-supplied MIME type,
both of which are trivially wrong or spoofed.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath, PureWindowsPath

SUPPORTED_KINDS = {"pdf", "png", "jpeg"}
ALLOWED_EXTENSIONS = {".pdf": "pdf", ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}

KIND_LABELS = {
    "pdf": "PDF document",
    "png": "PNG image",
    "jpeg": "JPEG image",
    "gif": "GIF image",
    "tiff": "TIFF image",
    "webp": "WebP image",
    "bmp": "BMP image",
    "heic": "HEIC image",
    "zip": "ZIP archive / Office document (.docx, .xlsx)",
    "ole": "legacy Office document (.doc, .xls)",
    "exe": "Windows executable",
    "elf": "Linux executable",
    "html": "HTML page",
    "rtf": "RTF document",
    "text": "plain text file",
    "unknown": "unrecognised binary file",
}


def sniff_kind(head: bytes) -> str:
    """Classify content from its first bytes."""
    if not head:
        return "unknown"
    # PDF header may be preceded by junk bytes; spec allows it within the first 1024 bytes.
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"BM"):
        return "bmp"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "heic"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if head.startswith(b"MZ"):
        return "exe"
    if head.startswith(b"\x7fELF"):
        return "elf"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    sample = head[:512].lstrip().lower()
    if sample.startswith((b"<!doctype html", b"<html")):
        return "html"
    try:
        head[:512].decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unknown"


def extension_of(filename: str) -> str:
    name = PureWindowsPath(PurePosixPath(filename).name).name
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def sanitize_filename(filename: str | None, max_len: int = 120) -> str:
    """Strip any path components, control chars and non-portable characters."""
    if not filename:
        return "upload"
    name = PureWindowsPath(PurePosixPath(filename).name).name  # drop both / and \ paths
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    name = re.sub(r"_{2,}", "_", name)
    if not name:
        return "upload"
    if len(name) > max_len:
        ext = extension_of(name)
        name = name[: max_len - len(ext)] + ext
    return name
