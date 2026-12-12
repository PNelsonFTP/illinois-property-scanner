"""Minimize public listing text and reject contact data before promotion."""

import re
from html import unescape
from urllib.parse import unquote

_EMAIL = re.compile(r"(?i)\b[\w.+-]{1,64}@[\w.-]+\.[a-z]{2,}\b")
_PHONE = re.compile(
    r"(?<![\d-])(?:\+?1[ .-])?(?:\([2-9]\d{2}\) *|[2-9]\d{2}[ .-])"
    r"[2-9]\d{2}[ .-]\d{4}(?![\d-])"
)
_CONTACT_KEY = re.compile(
    r'(?i)"(?:advertisers?|agents?|brokers?|owner(?:_name)?|phones?|mobile_phone|'
    r'email(?:_address)?|contacts?|private_remarks|showing_instructions|seller_name|'
    r'listing_agent(?:_name|_phone|_email)?|access_token|api_key|password)"\s*:'
)


def public_text(value: str) -> str:
    """Redact formatted contacts before truncating remarks for a public view."""
    return _PHONE.sub("[redacted]", _EMAIL.sub("[redacted]", unescape(value)))


def check_public_files(root, files):
    for name in files:
        path = root / name
        if path.is_symlink() or any((root / p).is_symlink() for p in path.relative_to(root).parents):
            raise ValueError(f"Unsafe release path {name}")
        if not path.exists():
            continue  # Obsolete generated area reports can be removed.
        content = unescape(unquote(path.read_text()))
        if (_CONTACT_KEY.search(content) or _PHONE.search(content)
                or ("@" in content and _EMAIL.search(content))):
            raise ValueError(f"Review possible contact or private data in {name}")
