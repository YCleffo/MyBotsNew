"""YouTube-specific error classifier translating generic yt-dlp failures into typed source access failures."""

from __future__ import annotations

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.sources.access.models import SourceAccessFailure, SourceAccessFailureKind
from mybots.sources.backends.yt_dlp import (
    YtDlpAssetTooLargeError,
    YtDlpExecutionError,
    YtDlpOutputLimitError,
    YtDlpTimeoutError,
)


def classify_youtube_error(exc: Exception) -> Exception:
    """Translate generic yt-dlp subprocess errors into YouTube domain and typed access failures."""
    if isinstance(exc, YtDlpTimeoutError):
        return RetryableJobError("YouTube operation timed out", "youtube_timeout")

    if isinstance(exc, YtDlpAssetTooLargeError):
        return PermanentJobError("YouTube asset is too large", "youtube_asset_too_large")

    if isinstance(exc, YtDlpOutputLimitError):
        return PermanentJobError("yt-dlp output exceeded its limit", "youtube_output_limit")

    if isinstance(exc, YtDlpExecutionError):
        message = exc.stderr.lower()
        if any(term in message for term in ("po token", "po-token", "pot required")):
            return PermanentJobError("YouTube format requires a token", "youtube_token_required")

        if any(
            term in message
            for term in ("sign in", "login", "cookies", "private video", "members-only")
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED,
                "YouTube authentication is required",
                retryable=False,
            )

        if any(term in message for term in ("http error 429", "too many requests")):
            return SourceAccessFailure(
                SourceAccessFailureKind.RATE_LIMITED,
                "YouTube rate limit reached",
                retryable=True,
            )

        if any(
            term in message
            for term in ("timed out", "connection", "http error 403", "http error 5")
        ):
            return RetryableJobError(
                "YouTube is temporarily unavailable", "youtube_temporary_error"
            )

        if any(
            term in message for term in ("unavailable", "deleted", "not available in your country")
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.NOT_FOUND,
                "YouTube video is unavailable",
                retryable=False,
            )

        if "geo-restricted" in message:
            return SourceAccessFailure(
                SourceAccessFailureKind.GEO_RESTRICTED,
                "YouTube video is geo-restricted",
                retryable=False,
            )

        if any(
            term in message
            for term in ("requested format is not available", "no video formats found")
        ):
            return PermanentJobError(
                "YouTube media format is unavailable", "youtube_format_unavailable"
            )

        return RetryableJobError(
            "YouTube acquisition failed temporarily", "youtube_temporary_error"
        )

    return exc
