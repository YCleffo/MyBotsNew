"""Strategy and selection planner for authenticated source attempts and rotations."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime

from mybots.config import SourceAuthSettings
from mybots.sources.access.models import (
    AuthProfileHealth,
    AuthProfileRef,
    FailureScope,
    ProfileHealthState,
    SourceAccessFailureKind,
)
from mybots.sources.access.pool import DiscoveredProfile


class AuthAttemptPlanner:
    """Selects eligible credential profiles and classifies failure progression with fairness."""

    def __init__(
        self,
        settings_or_cooldown: SourceAuthSettings | float = 300.0,
        max_cooldown_seconds: float = 3600.0,
        *,
        random_func: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(settings_or_cooldown, SourceAuthSettings):
            self.default_cooldown_seconds = float(settings_or_cooldown.default_cooldown_seconds)
            self.max_cooldown_seconds = float(settings_or_cooldown.max_cooldown_seconds)
        else:
            self.default_cooldown_seconds = float(settings_or_cooldown)
            self.max_cooldown_seconds = float(max_cooldown_seconds)
        self._random_func = random_func or random.random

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
        4. Expired cooldowns are eligible but ranked lower than never-failed.
        5. Prefers fewer consecutive failures.
        6. LRU / load balancing: prefers oldest last_success_at / last_seen_at.
        7. Stable profile_id tie breaker for determinism.
        """
        current_time = now or datetime.now(UTC)

        # First: check affinity if preferred_profile_id is provided
        if preferred_profile_id is not None:
            disc = next(
                (p for p in discovered if p.profile_id == preferred_profile_id and p.is_usable),
                None,
            )
            if disc is not None:
                health = health_map.get(preferred_profile_id)
                eligible = True
                if health is not None:
                    if health.state == ProfileHealthState.INVALID or (
                        health.state == ProfileHealthState.QUARANTINED
                        and health.cooldown_until is None
                    ):
                        eligible = False
                    elif health.cooldown_until is not None and health.cooldown_until > current_time:
                        eligible = False
                if eligible:
                    return AuthProfileRef(source_key, preferred_profile_id)

        # Rank all eligible profiles
        # (state_score, consecutive_failures, last_used_timestamp, profile_id, profile)
        eligible_candidates: list[tuple[int, int, float, str, DiscoveredProfile]] = []
        for profile in discovered:
            if not profile.is_usable:
                continue

            health = health_map.get(profile.profile_id)
            if health is not None:
                if health.state == ProfileHealthState.INVALID or (
                    health.state == ProfileHealthState.QUARANTINED and health.cooldown_until is None
                ):
                    continue
                if health.cooldown_until is not None and health.cooldown_until > current_time:
                    continue

            # Ranking:
            # state score: HEALTHY (0), UNKNOWN (1), COOLDOWN (expired) (2)
            state_score = 1
            consecutive_failures = 0
            last_used_ts = 0.0

            if health is not None:
                if health.state == ProfileHealthState.HEALTHY:
                    state_score = 0
                elif health.state in (
                    ProfileHealthState.COOLDOWN,
                    ProfileHealthState.QUARANTINED,
                ):
                    state_score = 2
                consecutive_failures = health.consecutive_failures
                if health.last_success_at is not None:
                    last_used_ts = health.last_success_at.timestamp()
                elif health.last_seen_at is not None:
                    last_used_ts = health.last_seen_at.timestamp()

            eligible_candidates.append(
                (
                    state_score,
                    consecutive_failures,
                    last_used_ts,
                    profile.profile_id,
                    profile,
                )
            )

        if not eligible_candidates:
            return None

        # Sort:
        # 1. state_score ascending (HEALTHY=0, UNKNOWN=1, COOLDOWN=2)
        # 2. consecutive_failures ascending
        # 3. last_used_ts ascending (oldest first = LRU fairness)
        # 4. profile_id ascending (stable tie-breaker)
        eligible_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        best_profile = eligible_candidates[0][4]
        return AuthProfileRef(source_key, best_profile.profile_id)

    def calculate_cooldown(
        self,
        failures: int,
        *,
        is_challenge: bool = False,
        apply_jitter: bool = True,
    ) -> float:
        """Calculate bounded cooldown duration using exponential backoff with jitter."""
        base = self.default_cooldown_seconds
        multiplier = 2.0 ** min(failures, 4)
        if is_challenge:
            base *= 5.0
        val = base * multiplier

        if apply_jitter:
            # Jitter factor between 0.8 and 1.2
            jitter = 0.8 + (0.4 * self._random_func())
            val *= jitter

        return min(val, self.max_cooldown_seconds)

    @staticmethod
    def classify_rotation_action(
        kind: SourceAccessFailureKind,
        scope: FailureScope = FailureScope.PROFILE,
    ) -> tuple[bool, bool, bool]:
        """Classify how to react to a failure.

        Returns (should_rotate: bool, is_quarantine: bool, is_invalid: bool).
        """
        # Terminal content errors or network/transport errors never burn/rotate profiles
        if kind in (
            SourceAccessFailureKind.NOT_FOUND,
            SourceAccessFailureKind.REMOVED,
            SourceAccessFailureKind.GEO_RESTRICTED,
            SourceAccessFailureKind.UNSUPPORTED,
            SourceAccessFailureKind.PERMANENT_REMOTE,
            SourceAccessFailureKind.NETWORK,
        ) or scope in (FailureScope.CONTENT, FailureScope.TRANSPORT):
            return False, False, False

        # Source-wide rate limit or source-wide temporary failure: retry at source level, do NOT burn all profiles
        if scope == FailureScope.SOURCE:
            return False, False, False

        # Authenticated credential invalid or expired
        if kind in (SourceAccessFailureKind.AUTH_EXPIRED, SourceAccessFailureKind.AUTH_INVALID):
            return True, False, True

        # Bot check challenge
        if kind == SourceAccessFailureKind.CHALLENGE_REQUIRED:
            return True, True, False

        # Profile-level rate limit or temporary block
        if kind in (SourceAccessFailureKind.RATE_LIMITED, SourceAccessFailureKind.TEMPORARY_BLOCK):
            return True, False, False

        # Anonymous hit an auth barrier
        if kind in (
            SourceAccessFailureKind.AUTH_REQUIRED,
            SourceAccessFailureKind.PRIVATE_OR_RESTRICTED,
        ):
            return True, False, False

        return False, False, False
