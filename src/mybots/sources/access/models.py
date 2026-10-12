"""Domain models, enums, and failure taxonomy for source access and authentication."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


class SourceAuthPolicy(enum.StrEnum):
    """Declarative access policy for a source adapter."""

    ANONYMOUS_ONLY = "anonymous_only"
    ANONYMOUS_THEN_COOKIE_POOL = "anonymous_then_cookie_pool"
    COOKIE_POOL_ONLY = "cookie_pool_only"


@dataclass(frozen=True, slots=True)
class AuthProfileRef:
    """Safe opaque reference to an authenticated profile.

    Contains NO secret values, NO filesystem paths, and NO usernames.
    """

    source_key: str
    profile_id: str


class FailureScope(enum.StrEnum):
    """Scope of failure impact: whether it affects content, a profile, a source, or transport."""

    CONTENT = "content"
    PROFILE = "profile"
    SOURCE = "source"
    TRANSPORT = "transport"


class SourceAccessFailureKind(enum.StrEnum):
    """Transport-neutral classification of access and resolution failures."""

    AUTH_REQUIRED = "auth_required"
    AUTH_INVALID = "auth_invalid"
    AUTH_EXPIRED = "auth_expired"
    PRIVATE_OR_RESTRICTED = "private_or_restricted"
    CHALLENGE_REQUIRED = "challenge_required"
    RATE_LIMITED = "rate_limited"
    TEMPORARY_BLOCK = "temporary_block"
    NOT_FOUND = "not_found"
    REMOVED = "removed"
    GEO_RESTRICTED = "geo_restricted"
    UNSUPPORTED = "unsupported"
    NETWORK = "network"
    TEMPORARY_REMOTE = "temporary_remote"
    PERMANENT_REMOTE = "permanent_remote"


class SourceAccessFailure(Exception):
    """Structured exception carrying a classified failure kind, scope, and retry semantics."""

    def __init__(
        self,
        kind: SourceAccessFailureKind,
        message: str,
        *,
        scope: FailureScope = FailureScope.PROFILE,
        retryable: bool = False,
        source_key: str | None = None,
        profile_id: str | None = None,
        cooldown_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.scope = scope
        self.message = message
        self.retryable = retryable
        self.source_key = source_key
        self.profile_id = profile_id
        self.cooldown_seconds = cooldown_seconds


class ProfileHealthState(enum.StrEnum):
    """Operational health state of a credential profile."""

    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    COOLDOWN = "cooldown"
    QUARANTINED = "quarantined"
    INVALID = "invalid"


@dataclass(frozen=True, slots=True)
class AuthProfileHealth:
    """Technical operational health metadata for a profile.

    Contains strictly NO secret material and NO raw paths.
    """

    source_key: str
    profile_id: str
    state: ProfileHealthState
    consecutive_failures: int = 0
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None
    last_failure_code: str | None = None
    cooldown_until: datetime | None = None
    last_seen_at: datetime | None = None
    material_revision: str | None = None
    lease_owner: str | None = None
    lease_token: UUID | None = None
    lease_until: datetime | None = None
