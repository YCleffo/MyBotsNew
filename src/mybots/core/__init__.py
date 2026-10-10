"""Core domain models, text utilities, and presentation layer."""

from mybots.core.presentation import (
    ResultAction,
    ResultAsset,
    ResultPresentation,
    ResultPresentationBuilder,
    source_label_fallback,
)
from mybots.core.text import normalize_for_caption, normalize_text
from mybots.core.types import JSONObject, JSONScalar, JSONValue

__all__ = [
    "JSONObject",
    "JSONScalar",
    "JSONValue",
    "ResultAction",
    "ResultAsset",
    "ResultPresentation",
    "ResultPresentationBuilder",
    "normalize_for_caption",
    "normalize_text",
    "source_label_fallback",
]
