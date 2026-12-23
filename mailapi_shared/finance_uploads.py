"""Detect finance attachments by content and decode them in a bounded child."""
import os
from pathlib import Path
import tempfile

from .finance_previews import attachment_preview


MAX_ATTACHMENTS = 20
MAX_FILE_BYTES = 10 * 1024 * 1024


def actual_type(content):
    if content.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ValueError("Unsupported attachment content")


def validated_type(content, directory):
    media_type, suffix = actual_type(content)
    with tempfile.TemporaryDirectory(prefix=".finance-check-", dir=directory) as temporary:
        root = Path(temporary)
        source = root / ("source" + suffix)
        descriptor = os.open(source, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
        # Existing worker limits pages/pixels, times out, and never runs OCR.
        # Its output is temporary: failed submissions cannot leave preview caches.
        attachment_preview(source, root / "decoded", "validation")
    return media_type, suffix
