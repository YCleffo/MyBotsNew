"""Strategy and selection planner for authenticated source attempts and rotations."""

from __future__ import annotations

from datetime import UTC, datetime

from mybots.config import SourceAuthSettings
from mybots.sources.access.models import (
    AuthProfileHealth,
    AuthProfileRef,
    ProfileHealthState,
    SourceAccessFailureKind,
)
from mybots.sources.access.pool import DiscoveredProfile


class AuthAttemptPlanner:
    """Selects eligible credential profiles and classifies failure progression."""

    def __init__(
        self,
        settings_or_cooldown: SourceAuthSettings | float = 300.0,
        max_cooldown_seconds: float = 3600.0,
    ) -> None:
        if isinstance(settings_or_cooldown, SourceAuthSettings):
            self.default_cooldown_seconds = float(settings_or_cooldown.default_cooldown_seconds)
            self.max_cooldown_seconds = float(settings_or_cooldown.max_cooldown_seconds)
        else:
            self.default_cooldown_seconds = float(settings_or_cooldown)
            self.max_cooldown_seconds = float(max_cooldown_seconds)

    def select_profile(
        self,
        source_key: str,
        discovered: list[DiscoveredProfile],
        health_map: dict[str, AuthProfileHealth],
        *,
        preferred_profile_id: str | None = None,
        now: datetime | None = None,
    ) -> AuthProfileRef | None:
        """Select the best eligible profile for an authenticated attempt.

        Fairness criteria:
        1. Preserves affinity if preferred_profile_id is eligible.
        2. Filters out invalid, quarantined, or actively cooling-down profiles.
        3. Prefers HEALTHY over UNKNOWN.
        4. Distributes load using least consecutive failures / least recently used.
        """
        current_time = now or datetime.now(UTC)

        eligible: list[tuple[int, float, DiscoveredProfile]] = []
        for profile in discovered:
            if not profile.is_valid:
                continue

            health = health_map.get(profile.profile_id)
            if health is not None:
                if health.state in (ProfileHealthState.INVALID, ProfileHealthState.QUARANTINED):
                    continue
                if health.cooldown_until is not None and health.cooldown_until > current_time:
                    continue

            # Check affinity
            if preferred_profile_id == profile.profile_id:
                return AuthProfileRef(source_key, profile.profile_id)

            # Ranking:
            # state score: HEALTHY (0), UNKNOWN (1), COOLDOWN (expired) (2)
            state_score = 1
            consecutive_failures = 0
            if health is not None:
                if health.state == ProfileHealthState.HEALTHY:
                    state_score = 0
                elif health.state == ProfileHealthState.COOLDOWN:
                    state_score = 2
                consecutive_failures = health.consecutive_failures

            eligible.append((state_score, float(consecutive_failures), profile))

        if not eligible:
            return None

        # Sort by state_score ascending, then consecutive failures ascending, then profile_id
        eligible.sort(key=lambda item: (item[0], item[1], item[2].profile_id))
        best_profile = eligible[0][2]
        return AuthProfileRef(source_key, best_profile.profile_id)

    def calculate_cooldown(
        self,
        failures: int,
        *,
        is_challenge: bool = False,
    ) -> float:
        """Calculate bounded cooldown duration using exponential backoff."""
        base = self.default_cooldown_seconds
        multiplier = 2.0 ** min(failures, 4)
        if is_challenge:
            base *= 5.0
        return min(base * multiplier, self.max_cooldown_seconds)

    @staticmethod
    def classify_rotation_action(
        kind: SourceAccessFailureKind,
    ) -> tuple[bool, bool, bool]:
        """Classify how to react to a failure.

        Returns (should_rotate: bool, is_quarantine: bool, is_invalid: bool).
        """
        if kind in (
            SourceAccessFailureKind.NOT_FOUND,
            SourceAccessFailureKind.REMOVED,
            SourceAccessFailureKind.GEO_RESTRICTED,
            SourceAccessFailureKind.UNSUPPORTED,
            SourceAccessFailureKind.PERMANENT_REMOTE,
        ):
            # Terminal content/system error — do NOT rotate profiles or burn cookies!
            return False, False, False

        if kind == SourceAccessFailureKind.NETWORK:
            # Network transport transient error — retryable, do NOT burn cookie pool
            return False, False, False

        if kind in (SourceAccessFailureKind.AUTH_EXPIRED, SourceAccessFailureKind.AUTH_INVALID):
            # Profile credentials expired or rejected permanently
            return True, False, True

        if kind == SourceAccessFailureKind.CHALLENGE_REQUIRED:
            # Bot/human check challenge — quarantine profile
            return True, True, False

        if kind in (SourceAccessFailureKind.RATE_LIMITED, SourceAccessFailureKind.TEMPORARY_BLOCK):
            # Profile rate limited — cooldown profile and try next eligible
            return True, False, False

        if kind in (
            SourceAccessFailureKind.AUTH_REQUIRED,
            SourceAccessFailureKind.PRIVATE_OR_RESTRICTED,
        ):
            # Anonymous attempt hit an auth barrier — proceed to pool
            return True, False, False

        return False, False, False
