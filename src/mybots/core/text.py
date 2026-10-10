"""Generic transport-neutral text normalizer for captions and descriptions."""

from __future__ import annotations

import html
import re

# Patterns compiled once at module load
_HTML_TAG = re.compile(r"<[^>]*>")
_BR_TAG = re.compile(r"<br\s*/?>", re.IGNORECASE)
_WHITESPACE_RUNS = re.compile(r"[ \t\r\n\xa0\u200b\u200c\u200d\ufeff]+")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize_text(text: str | None, *, max_length: int | None = None) -> str:
    """Return a clean, single-line, human-readable string from raw source text.

    Steps:
    1. HTML-unescape entities (&amp; → &, &#39; → ', etc.)
    2. Replace <br> tags with a space before stripping all other HTML tags.
    3. Replace CR/LF/tab/NBSP with regular space.
    4. Collapse repeated whitespace into a single space.
    5. Strip control characters (but preserve printable Unicode, emoji, URLs).
    6. Strip leading/trailing whitespace.
    7. Optionally truncate to max_length.
    """
    if not text:
        return ""

    # Step 1: HTML-unescape first (so &lt;br&gt; stays as-is but <br> is caught)
    result = html.unescape(text)

    # Step 2: Replace <br> tags with space before removing all HTML
    result = _BR_TAG.sub(" ", result)
    result = _HTML_TAG.sub(" ", result)

    # Step 3 + 4: Collapse all whitespace variants including NBSP into single space
    result = _WHITESPACE_RUNS.sub(" ", result)

    # Step 5: Strip non-printable control characters (preserves emoji, CJK, etc.)
    result = _CONTROL_CHARS.sub("", result)

    # Step 6: Strip
    result = result.strip()

    # Step 7: Truncate
    if max_length is not None and len(result) > max_length:
        result = result[:max_length].rstrip()

    return result


def normalize_for_caption(title: str | None, description: str | None) -> tuple[str, str]:
    """Return (clean_title, clean_description) for caption building.

    Both are normalized. Description is suitable for a single-line caption prefix.
    Returns empty strings for missing/empty inputs.
    """
    clean_title = normalize_text(title)
    clean_description = normalize_text(description)
    return clean_title, clean_description
