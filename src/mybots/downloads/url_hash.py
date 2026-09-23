"""Canonical SHA-256 URL hashing for deduplication and persistence.

Specification:
  1. Strip leading and trailing whitespace.
  2. Parse URL with ``urllib.parse.urlsplit``.
  3. Lowercase scheme and netloc (hostname + port).
  4. Strip fragment entirely (fragments do not identify media on server side).
  5. Normalize path (default to '/' if empty).
  6. Reassemble URL: ``{scheme}://{netloc}{path}{'?' + query if query else ''}``.
  7. Compute UTF-8 SHA-256 hex digest (64 lowercase hex characters).
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit, urlunsplit


def normalize_url_for_hashing(url: str) -> str:
    """Produce the canonical string representation of a URL before hashing."""
    trimmed = url.strip()
    split = urlsplit(trimmed)
    scheme = split.scheme.lower()
    netloc = split.netloc.lower()
    path = split.path or "/"
    # Fragment is intentionally stripped
    return urlunsplit((scheme, netloc, path, split.query, ""))


def compute_url_hash(url: str) -> str:
    """Return 64-char lowercase SHA-256 hex digest of the normalized URL."""
    canonical = normalize_url_for_hashing(url)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
