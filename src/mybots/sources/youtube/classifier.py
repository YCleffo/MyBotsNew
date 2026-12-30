"""YouTube-specific error classifier translating generic yt-dlp failures into typed source access failures."""

from __future__ import annotations

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.sources.access.models import (
    AuthProfileRef,
    FailureScope,
    SourceAccessFailure,
    SourceAccessFailureKind,
)
from mybots.sources.backends.yt_dlp import (
    YtDlpAssetTooLargeError,
    YtDlpExecutionError,
    YtDlpOutputLimitError,
    YtDlpTimeoutError,
)


def classify_youtube_error(
    exc: Exception,
    *,
    auth_context: AuthProfileRef | None = None,
    authenticated: bool = False,
) -> Exception:
    """Translate generic yt-dlp subprocess errors into YouTube domain and typed access failures.

    Specific checks are evaluated strictly before general substring checks (e.g. geo-restrictions
    and removals are evaluated before generic 'unavailable').
    """
    if isinstance(exc, YtDlpTimeoutError):
        return SourceAccessFailure(
            SourceAccessFailureKind.NETWORK,
            "YouTube operation timed out",
            scope=FailureScope.TRANSPORT,
            retryable=True,
            source_key="youtube",
            profile_id=auth_context.profile_id if auth_context else None,
        )

    if isinstance(exc, YtDlpAssetTooLargeError):
        return PermanentJobError("YouTube asset is too large", "youtube_asset_too_large")

    if isinstance(exc, YtDlpOutputLimitError):
        return PermanentJobError("yt-dlp output exceeded its limit", "youtube_output_limit")

    if isinstance(exc, YtDlpExecutionError):
        message = " ".join(exc.stderr.casefold().replace("’", "'").split())

        # A verification prompt takes precedence over the accompanying login hint.
        if any(
            term in message
            for term in (
                "captcha",
                "not a bot",
                "not a robot",
                "challenge",
                "verify you are human",
                "verify you're human",
                "unusual traffic",
                "что вы не робот",
            )
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.CHALLENGE_REQUIRED,
                "YouTube presented a bot verification challenge",
                scope=FailureScope.PROFILE
                if auth_context or authenticated
                else FailureScope.SOURCE,
                retryable=False,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        # Rate limits take precedence over network or cookie advice.
        if any(
            term in message
            for term in (
                "http error 429",
                "http 429",
                "too many requests",
                "rate-limited by youtube",
                "rate limited by youtube",
            )
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.RATE_LIMITED,
                "YouTube rate limit reached",
                cooldown_seconds=3600 if "up to an hour" in message else None,
                scope=FailureScope.PROFILE
                if auth_context or authenticated
                else FailureScope.SOURCE,
                retryable=True,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        # Temporary blocks
        if any(term in message for term in ("temporarily blocked", "block your ip")):
            return SourceAccessFailure(
                SourceAccessFailureKind.TEMPORARY_BLOCK,
                "YouTube temporarily blocked access",
                scope=FailureScope.PROFILE
                if auth_context or authenticated
                else FailureScope.SOURCE,
                retryable=True,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        # Network / Transport errors
        if any(
            term in message
            for term in (
                "timed out",
                "connection refused",
                "network is unreachable",
                "name or service not known",
                "nodename nor servname",
                "tls connection",
                "ssl error",
                "socket",
            )
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.NETWORK,
                "Network transport error reaching YouTube",
                scope=FailureScope.TRANSPORT,
                retryable=True,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        # Token requirements
        if any(term in message for term in ("po token", "po-token", "pot required")):
            return PermanentJobError("YouTube format requires a token", "youtube_token_required")

        # Geo restriction (MUST be checked before generic "unavailable"!)
        if any(
            term in message
            for term in (
                "not available in your country",
                "who has blocked it in your country",
                "geo-restricted",
                "geographic restriction",
            )
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.GEO_RESTRICTED,
                "YouTube video is geo-restricted in this region",
                scope=FailureScope.CONTENT,
                retryable=False,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        # Removed by uploader (MUST be checked before generic "unavailable"!)
        if any(
            term in message
            for term in (
                "removed by the uploader",
                "video has been removed",
                "account associated with this video has been terminated",
            )
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.REMOVED,
                "YouTube video was removed by uploader",
                scope=FailureScope.CONTENT,
                retryable=False,
                source_key="youtube",
                profile_id=auth_context.profile_id if auth_context else None,
            )

        if (authenticated or auth_context) and any(
            term in message
            for term in ("members-only", "members only", "private video", "this video is private")
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.PRIVATE_OR_RESTRICTED,
                "Access to this video is restricted",
                scope=FailureScope.CONTENT,
                source_key="youtube",
            )

        # Authentication / Login required
        if any(
            term in message
            for term in ("sign in", "login", "cookies", "private video", "members-only")
        ):
            if auth_context is not None or authenticated:
                # In authenticated context, rejecting credentials means the cookie profile is invalid or expired
                return SourceAccessFailure(
                    SourceAccessFailureKind.AUTH_INVALID,
                    "YouTube rejected the provided cookie profile",
                    scope=FailureScope.PROFILE,
                    retryable=False,
                    source_key="youtube",
                    profile_id=auth_context.profile_id if auth_context else None,
                )
            return SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED,
                "YouTube authentication is required",
                scope=FailureScope.PROFILE,
                retryable=False,
                source_key="youtube",
            )

        # Unsupported URL
        if any(term in message for term in ("unsupported url", "is not a valid url")):
            return SourceAccessFailure(
                SourceAccessFailureKind.UNSUPPORTED,
                "Unsupported YouTube URL",
                scope=FailureScope.CONTENT,
                retryable=False,
                source_key="youtube",
            )

        # Remote 5xx or transient errors
        if any(term in message for term in ("http error 5", "internal server error")):
            return SourceAccessFailure(
                SourceAccessFailureKind.TEMPORARY_REMOTE,
                "YouTube server error (HTTP 5xx)",
                scope=FailureScope.SOURCE,
                retryable=True,
                source_key="youtube",
            )

        # Format errors contain "unavailable" but are not missing content.
        if any(
            term in message
            for term in ("requested format is not available", "no video formats found")
        ):
            return PermanentJobError(
                "YouTube media format is unavailable", "youtube_format_unavailable"
            )

        # Generic unavailable / Not found (after specific geo and removed checks)
        if any(
            term in message for term in ("unavailable", "deleted", "not found", "does not exist")
        ):
            return SourceAccessFailure(
                SourceAccessFailureKind.NOT_FOUND,
                "YouTube video is unavailable or not found",
                scope=FailureScope.CONTENT,
                retryable=False,
                source_key="youtube",
            )

        return RetryableJobError(
            "YouTube acquisition failed temporarily", "youtube_temporary_error"
        )

    return exc
