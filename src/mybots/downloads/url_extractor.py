"""Pure URL extraction from user messages.

Extracts HTTP/HTTPS URLs with stable ordering, deduplication, punctuation stripping,
and length bounding.  No network access, no SSRF resolution at this stage.
"""

from __future__ import annotations

import re

# Match potential URLs starting with http:// or https://
_URL_PATTERN = re.compile(r"https?://(?:(?![,;]https?://)[^\s<>\"'{}|\\^`])+", re.IGNORECASE)

# Trailing punctuation to strip from extracted URLs
_TRAILING_PUNCTUATION = ".,;:!?)>]}\"'`"
_LEADING_PUNCTUATION = "(<[\"'`"


def extract_urls(text: str, max_items: int = 40) -> list[str]:
    """Extract ordered, deduplicated, clean HTTP/HTTPS URLs from raw text.

    Args:
        text: Plain user message text.
        max_items: Maximum number of URLs to return (from typed configuration).

    Returns:
        List of cleaned URL strings, capped at ``max_items``, preserving first appearance.
    """
    if not text:
        return []

    seen: set[str] = set()
    result: list[str] = []

    for match in _URL_PATTERN.finditer(text):
        raw_url = match.group(0)

        # Strip surrounding punctuation
        cleaned = raw_url.lstrip(_LEADING_PUNCTUATION).rstrip(_TRAILING_PUNCTUATION)

        # Verify minimal valid URL format
        if not cleaned.lower().startswith(("http://", "https://")):
            continue
        if len(cleaned) < 10:  # e.g. "http://a.b"
            continue

        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
            if len(result) >= max_items:
                break

    return result
