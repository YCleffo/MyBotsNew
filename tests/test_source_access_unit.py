"""Comprehensive unit tests for the generic source access foundation, cookie pools, and rotation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.config import SourceAuthSettings
from mybots.db.models.sources import SourceAuthProfileRow
from mybots.sources.access.material import CookieMaterialProvider, compute_profile_id
from mybots.sources.access.models import (
    AuthProfileHealth,
    AuthProfileRef,
    FailureScope,
    ProfileHealthState,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.parser import validate_netscape_cookie_file
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry
from mybots.sources.access.repository import AuthProfileRepository
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpExecutionError
from mybots.sources.youtube.classifier import classify_youtube_error

VALID_NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    "# https://curl.haxx.se/rfc/cookie_spec.html\n"
    ".example.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\tsecret_cookie_val\n"
)

HTTPONLY_NETSCAPE = (
    "# Netscape HTTP Cookie File\n#HttpOnly_.example.com\tTRUE\t/\tTRUE\t2147483647\tsid\tval123\n"
)


@pytest.mark.parametrize(
    "reason",
    [
        "Sign in to confirm you’re not a bot. Use cookies.",
        "Sign in to confirm you are not a bot",
        "Sign in to confirm you're not a bot (socket timeout)",
        "Подтвердите, что вы не робот",
    ],
)
@pytest.mark.parametrize("authenticated", [False, True])
def test_youtube_human_check_precedes_login_hints(reason: str, authenticated: bool) -> None:
    failure = classify_youtube_error(
        YtDlpExecutionError("denied", 1, reason), authenticated=authenticated
    )
    assert isinstance(failure, SourceAccessFailure)
    assert failure.kind == SourceAccessFailureKind.CHALLENGE_REQUIRED
    assert not failure.retryable
    rotate, quarantine, _ = AuthAttemptPlanner.classify_rotation_action(failure.kind, failure.scope)
    assert not rotate and quarantine == authenticated


def test_youtube_hour_limit_and_membership_do_not_rotate_profiles() -> None:
    failure = classify_youtube_error(
        YtDlpExecutionError(
            "denied",
            1,
            "Your account has been rate-limited by YouTube for up to an hour. Check cookies.",
        ),
        authenticated=True,
    )
    assert isinstance(failure, SourceAccessFailure)
    assert failure.kind == SourceAccessFailureKind.RATE_LIMITED
    assert failure.cooldown_seconds == 3600
    private = classify_youtube_error(
        YtDlpExecutionError("denied", 1, "Private video. Sign in."), authenticated=True
    )
    assert isinstance(private, SourceAccessFailure)
    assert private.scope == FailureScope.CONTENT
    assert not AuthAttemptPlanner.classify_rotation_action(private.kind, private.scope)[0]


def test_youtube_auth_failure_uses_actual_cookie_context() -> None:
    canary = "MYBOTS_TEST_SECRET_COOKIE_92F7C1"
    stderr = YtDlpExecutionError(
        "yt-dlp failed", 1, f"Sign in to confirm your account; cookie={canary}"
    )
    anonymous = classify_youtube_error(stderr, authenticated=False)
    authenticated = classify_youtube_error(stderr, authenticated=True)
    assert isinstance(anonymous, SourceAccessFailure)
    assert anonymous.kind == SourceAccessFailureKind.AUTH_REQUIRED
    assert isinstance(authenticated, SourceAccessFailure)
    assert authenticated.kind == SourceAccessFailureKind.AUTH_INVALID
    assert authenticated.scope == FailureScope.PROFILE
    assert canary not in str(anonymous)
    assert canary not in str(authenticated)


class DummyAsyncSession:
    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield


class DummySessionFactory:
    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[DummyAsyncSession]:
        yield DummyAsyncSession()

    @asynccontextmanager
    async def __call__(self) -> AsyncGenerator[DummyAsyncSession]:
        yield DummyAsyncSession()


class InMemoryAuthProfileRepository(AuthProfileRepository):
    """In-memory stub for testing health persistence and recovery across restarts."""

    def __init__(self) -> None:
        self.health_records: dict[tuple[str, str], AuthProfileHealth] = {}
        self.delays: dict[str, float] = {}

    async def source_cooldown_remaining(self, session: Any, source_key: str) -> float:
        return self.delays.get(source_key, 0.0)

    async def extend_source_cooldown(self, session: Any, source_key: str, seconds: float) -> None:
        self.delays[source_key] = max(seconds, self.delays.get(source_key, 0.0))

    async def get_health_map(self, session: Any, source_key: str) -> dict[str, AuthProfileHealth]:
        return {
            pid: health for (sk, pid), health in self.health_records.items() if sk == source_key
        }

    async def record_success(
        self,
        session: Any,
        source_key: str,
        profile_key: str,
        *,
        expected_revision: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        self.health_records[(source_key, profile_key)] = AuthProfileHealth(
            source_key=source_key,
            profile_id=profile_key,
            state=ProfileHealthState.HEALTHY,
            consecutive_failures=0,
            last_success_at=now,
            cooldown_until=None,
            last_seen_at=now,
        )

    async def record_failure(
        self,
        session: Any,
        source_key: str,
        profile_key: str,
        kind: SourceAccessFailureKind,
        cooldown_seconds: float,
        *,
        quarantine: bool = False,
        invalid: bool = False,
        expected_revision: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        curr = self.health_records.get((source_key, profile_key))
        failures = (curr.consecutive_failures + 1) if curr else 1
        if invalid:
            state = ProfileHealthState.INVALID
            cooldown_until = None
        elif quarantine:
            state = ProfileHealthState.QUARANTINED
            cooldown_until = now + timedelta(seconds=cooldown_seconds)
        else:
            state = ProfileHealthState.COOLDOWN
            cooldown_until = now + timedelta(seconds=cooldown_seconds)

        self.health_records[(source_key, profile_key)] = AuthProfileHealth(
            source_key=source_key,
            profile_id=profile_key,
            state=state,
            consecutive_failures=failures,
            last_failure_at=now,
            last_failure_code=kind.value,
            cooldown_until=cooldown_until,
            last_seen_at=now,
        )

    async def reset_modified_profile(
        self,
        session: Any,
        source_key: str,
        profile_key: str,
        material_revision: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        self.health_records[(source_key, profile_key)] = AuthProfileHealth(
            source_key=source_key,
            profile_id=profile_key,
            state=ProfileHealthState.UNKNOWN,
            consecutive_failures=0,
            last_seen_at=now,
        )


# =====================================================================
# 1. COOKIE DISCOVERY & VALIDATION TESTS
# =====================================================================


def test_validate_netscape_cookie_file(tmp_path: Path) -> None:
    # Valid normal cookie
    valid_file = tmp_path / "valid.txt"
    valid_file.write_text(VALID_NETSCAPE, encoding="utf-8")
    assert validate_netscape_cookie_file(valid_file, max_bytes=1024) is True

    # Valid HttpOnly cookie
    httponly_file = tmp_path / "httponly.cookies"
    httponly_file.write_text(HTTPONLY_NETSCAPE, encoding="utf-8")
    assert validate_netscape_cookie_file(httponly_file, max_bytes=1024) is True

    # Empty file
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("", encoding="utf-8")
    assert validate_netscape_cookie_file(empty_file, max_bytes=1024) is False

    # Invalid syntax (no tab separators)
    invalid_file = tmp_path / "bad.txt"
    invalid_file.write_text("random bad content that is not cookies", encoding="utf-8")
    assert validate_netscape_cookie_file(invalid_file, max_bytes=1024) is False

    # Oversized file
    oversized = tmp_path / "big.txt"
    oversized.write_text(VALID_NETSCAPE * 100, encoding="utf-8")
    assert validate_netscape_cookie_file(oversized, max_bytes=50) is False

    # Non-existent file
    assert validate_netscape_cookie_file(tmp_path / "does_not_exist.txt", max_bytes=1024) is False


def test_cookie_material_provider_security(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    youtube_dir = tmp_path / "youtube"
    youtube_dir.mkdir(parents=True)
    normal_file = youtube_dir / "account-1.txt"
    normal_file.write_text(VALID_NETSCAPE, encoding="utf-8")

    # Safe resolution
    resolved = provider.resolve_profile_path("youtube", "account-1.txt")
    assert resolved == normal_file

    # Directory traversal rejection
    with pytest.raises(ValueError, match="Path traversal"):
        provider.resolve_profile_path("youtube", "../instagram/secret.txt")

    with pytest.raises(ValueError, match="Path traversal"):
        provider.resolve_profile_path("youtube", "/etc/passwd")


@pytest.mark.asyncio
async def test_cookie_discovery_and_hot_reload(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    settings = SourceAuthSettings(cookie_root=tmp_path, rescan_seconds=1)
    registry = CookieProfileRegistry.from_settings(settings, provider)

    # Empty cookie root -> empty
    discovered = await registry.get_profiles_for_source("youtube")
    assert len(discovered) == 0

    # Add source directory with multiple files, arbitrary names and no extensions
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1").write_text(VALID_NETSCAPE, encoding="utf-8")
    (yt_dir / "acc2.txt").write_text(VALID_NETSCAPE, encoding="utf-8")
    (yt_dir / "corrupted.txt").write_text("not netscape", encoding="utf-8")
    subdir = yt_dir / "nested_dir"
    subdir.mkdir()  # Directory entries must be ignored

    # Wait for rescan_seconds to expire to verify automatic hot-reload
    await asyncio.sleep(1.05)
    discovered = await registry.get_profiles_for_source("youtube")
    # Only the 2 valid Netscape files should be discovered; corrupted skipped, subdir ignored
    assert len(discovered) == 2
    filenames = {p.file_path.name for p in discovered}
    assert filenames == {"acc1", "acc2.txt"}

    # Opaque profile ID is deterministic
    id1 = compute_profile_id("youtube", "acc1")
    assert id1 in {p.profile_id for p in discovered}

    # Hot reload: add new file
    (yt_dir / "acc3").write_text(VALID_NETSCAPE, encoding="utf-8")
    await registry.scan_source("youtube", force=True)
    discovered_after_add = await registry.get_profiles_for_source("youtube")
    assert len(discovered_after_add) == 3

    # Hot reload: remove file
    (yt_dir / "acc1").unlink()
    await registry.scan_source("youtube", force=True)
    discovered_after_remove = await registry.get_profiles_for_source("youtube")
    assert len(discovered_after_remove) == 2
    assert "acc1" not in {p.file_path.name for p in discovered_after_remove}


async def test_expiry_during_rescan_interval_and_operator_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "instagram"
    root.mkdir()
    path = root / "account.txt"
    path.write_text(VALID_NETSCAPE, encoding="ascii")
    registry = CookieProfileRegistry(tmp_path, rescan_seconds=3600)
    [profile] = await registry.scan_source("instagram")
    with monkeypatch.context() as clock:
        clock.setattr("mybots.sources.access.pool.time.time", lambda: 2147483647.0)
        assert await registry.scan_source("instagram") == []
        assert await registry.scan_source("instagram", force=True) == []
        replacement = tmp_path / "replacement"
        replacement.write_text(
            VALID_NETSCAPE.replace("2147483647", "2147483650") + "\n", encoding="ascii"
        )
        replacement.replace(path)
        [updated] = await registry.scan_source("instagram", force=True)
        assert updated.profile_id == profile.profile_id
        assert updated.material_revision != profile.material_revision

    # Before a rescan an invalid replacement must never be sent to the extractor.
    path.write_text("invalid", encoding="ascii")
    with pytest.raises(FileNotFoundError):
        async with registry.lease_profile(AuthProfileRef("instagram", profile.profile_id)):
            pytest.fail("The cached profile was replaced with invalid material")


async def test_replacement_preserves_active_limits_and_ignores_old_results() -> None:
    repo = AuthProfileRepository()
    row = SourceAuthProfileRow(
        source_key="instagram",
        profile_key="fixture",
        state="invalid",
        material_revision="old",
        consecutive_failures=1,
    )
    session = AsyncMock(spec=AsyncSession)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(repo, "get_or_create", AsyncMock(return_value=row))
        await repo.reset_modified_profile(session, "instagram", "fixture", "new")
        assert row.state == ProfileHealthState.UNKNOWN.value
        await repo.record_failure(
            session,
            "instagram",
            "fixture",
            SourceAccessFailureKind.AUTH_EXPIRED,
            0,
            invalid=True,
            expected_revision="old",
        )
        assert row.state == ProfileHealthState.UNKNOWN.value and row.consecutive_failures == 0
        await repo.record_failure(
            session,
            "instagram",
            "fixture",
            SourceAccessFailureKind.CHALLENGE_REQUIRED,
            600,
            quarantine=True,
            expected_revision="new",
        )
        await repo.reset_modified_profile(session, "instagram", "fixture", "later")
        await repo.record_success(session, "instagram", "fixture", expected_revision="new")
        assert row.state == ProfileHealthState.QUARANTINED.value
        assert row.cooldown_until is not None and row.cooldown_until > datetime.now(UTC)
        assert row.material_revision == "later"


@pytest.mark.parametrize(
    "kind", [SourceAccessFailureKind.RATE_LIMITED, SourceAccessFailureKind.CHALLENGE_REQUIRED]
)
async def test_instagram_source_limit_blocks_further_operations(
    tmp_path: Path, kind: SourceAccessFailureKind
) -> None:
    root = tmp_path / "instagram"
    root.mkdir()
    for name in ("a", "b"):
        (root / name).write_text(VALID_NETSCAPE, encoding="ascii")
    registry = CookieProfileRegistry(tmp_path)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    policy = SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL
    calls: list[bool] = []

    async def operation(path: Path | None) -> str:
        calls.append(path is not None)
        if path is None:
            raise SourceAccessFailure(SourceAccessFailureKind.AUTH_REQUIRED, "login required")
        raise SourceAccessFailure(
            kind,
            "stop",
            cooldown_seconds=7200.0,
            scope=FailureScope.PROFILE
            if kind == SourceAccessFailureKind.CHALLENGE_REQUIRED
            else FailureScope.SOURCE,
        )

    for expected in (kind, SourceAccessFailureKind.RATE_LIMITED):
        service = SourceAccessService(registry, repo, AuthAttemptPlanner(), sessions)
        with pytest.raises(SourceAccessFailure) as raised:
            await service.execute_access(
                "instagram", policy, operation, persist_source_cooldown=True
            )
        assert raised.value.kind == expected
        assert raised.value.cooldown_seconds == 7200.0
    assert calls == [False, True]


# =====================================================================
# 2. ANONYMOUS FIRST TESTS
# =====================================================================


@pytest.mark.asyncio
async def test_anonymous_first_success_never_touches_cookies(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "cookie.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    accessed_cookies: list[Path] = []

    async def mock_operation(temp_cookies: Path | None) -> str:
        if temp_cookies is not None:
            accessed_cookies.append(temp_cookies)
        return "content_success"

    result, auth_ref = await service.execute_access(
        source_key="youtube",
        policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        operation=mock_operation,
    )

    assert result == "content_success"
    assert auth_ref is None
    assert len(accessed_cookies) == 0
    # No health repository updates were made because cookies were never touched
    assert len(repo.health_records) == 0


@pytest.mark.asyncio
async def test_anonymous_auth_required_falls_back_to_cookie(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    calls: list[bool] = []

    async def mock_operation(temp_cookies: Path | None) -> str:
        calls.append(temp_cookies is not None)
        if temp_cookies is None:
            # Anonymous attempt fails with AUTH_REQUIRED
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_REQUIRED,
                message="Sign in to confirm you are not a bot",
                source_key="youtube",
            )
        # Authenticated attempt with cookie succeeds
        assert await asyncio.to_thread(temp_cookies.is_file)
        return "authenticated_success"

    result, auth_ref = await service.execute_access(
        source_key="youtube",
        policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        operation=mock_operation,
    )

    assert result == "authenticated_success"
    # First attempt was anonymous (False), second was cookie (True)
    assert calls == [False, True]
    assert auth_ref is not None
    assert auth_ref.source_key == "youtube"
    # Repository recorded success for the profile
    assert repo.health_records[("youtube", auth_ref.profile_id)].state == ProfileHealthState.HEALTHY


@pytest.mark.asyncio
async def test_anonymous_terminal_not_found_does_not_rotate_cookies(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    attempts = 0

    async def mock_operation(temp_cookies: Path | None) -> str:
        nonlocal attempts
        attempts += 1
        raise SourceAccessFailure(
            kind=SourceAccessFailureKind.NOT_FOUND,
            message="Video does not exist",
            source_key="youtube",
        )

    with pytest.raises(SourceAccessFailure) as exc_info:
        await service.execute_access(
            source_key="youtube",
            policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
            operation=mock_operation,
        )

    assert exc_info.value.kind == SourceAccessFailureKind.NOT_FOUND
    # Must terminate immediately without trying cookie profiles!
    assert attempts == 1
    assert len(repo.health_records) == 0


@pytest.mark.asyncio
async def test_anonymous_network_failure_does_not_exhaust_cookies(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    attempts = 0

    async def mock_operation(temp_cookies: Path | None) -> str:
        nonlocal attempts
        attempts += 1
        raise SourceAccessFailure(
            kind=SourceAccessFailureKind.NETWORK,
            message="Connection reset by peer",
            source_key="youtube",
        )

    with pytest.raises(SourceAccessFailure):
        await service.execute_access(
            source_key="youtube",
            policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
            operation=mock_operation,
        )

    # Must NOT rotate through cookie pool on network error
    assert attempts == 1
    assert len(repo.health_records) == 0


# =====================================================================
# 3. PROFILE ROTATION & HEALTH TESTS
# =====================================================================


@pytest.mark.asyncio
async def test_profile_rotation_expired_then_succeeds(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")
    (yt_dir / "acc2.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    cookie_call_count = 0

    async def mock_operation(temp_cookies: Path | None) -> str:
        nonlocal cookie_call_count
        if temp_cookies is None:
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_REQUIRED,
                message="Sign in required",
                source_key="youtube",
            )
        cookie_call_count += 1
        if cookie_call_count == 1:
            # First profile is expired
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_EXPIRED,
                message="Session expired",
                source_key="youtube",
            )
        # Second profile succeeds
        return "profile_b_success"

    result, auth_ref = await service.execute_access(
        source_key="youtube",
        policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        operation=mock_operation,
    )

    assert result == "profile_b_success"
    assert cookie_call_count == 2
    assert auth_ref is not None
    # Second profile succeeded and was recorded healthy
    assert repo.health_records[("youtube", auth_ref.profile_id)].state == ProfileHealthState.HEALTHY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (SourceAccessFailureKind.CHALLENGE_REQUIRED, ProfileHealthState.QUARANTINED),
        (SourceAccessFailureKind.RATE_LIMITED, ProfileHealthState.COOLDOWN),
        (SourceAccessFailureKind.TEMPORARY_BLOCK, ProfileHealthState.COOLDOWN),
    ],
)
async def test_profile_limit_stops_before_another_account(
    tmp_path: Path, kind: SourceAccessFailureKind, expected: ProfileHealthState
) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")
    (yt_dir / "acc2.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    cookie_call_count = 0

    async def mock_operation(temp_cookies: Path | None) -> str:
        nonlocal cookie_call_count
        if temp_cookies is None:
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_REQUIRED,
                message="Sign in required",
                source_key="youtube",
            )
        cookie_call_count += 1
        raise SourceAccessFailure(kind=kind, message="Stop", source_key="youtube")

    with pytest.raises(SourceAccessFailure) as caught:
        await service.execute_access(
            source_key="youtube",
            policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
            operation=mock_operation,
        )
    assert caught.value.kind == kind
    assert cookie_call_count == 1
    assert [row.state for row in repo.health_records.values()] == [expected]


@pytest.mark.asyncio
async def test_all_profiles_in_cooldown_raises_retryable(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    id1 = compute_profile_id("youtube", "acc1.txt")
    await repo.record_failure(
        None,
        "youtube",
        id1,
        SourceAccessFailureKind.RATE_LIMITED,
        planner.calculate_cooldown(1),
    )

    async def mock_operation(temp_cookies: Path | None) -> str:
        if temp_cookies is None:
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_REQUIRED,
                message="Sign in required",
                source_key="youtube",
            )
        return "success"

    with pytest.raises(SourceAccessFailure) as exc_info:
        await service.execute_access(
            source_key="youtube",
            policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
            operation=mock_operation,
        )

    # Proves requirement 19: durable retry instead of permanent failure when cooldown active
    assert exc_info.value.kind == SourceAccessFailureKind.RATE_LIMITED
    assert exc_info.value.retryable is True

    await repo.record_failure(
        None,
        "youtube",
        id1,
        SourceAccessFailureKind.CHALLENGE_REQUIRED,
        planner.calculate_cooldown(2, is_challenge=True),
        quarantine=True,
    )
    with pytest.raises(SourceAccessFailure) as quarantined:
        await service.execute_access(
            source_key="youtube",
            policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
            operation=mock_operation,
        )
    assert quarantined.value.kind == SourceAccessFailureKind.RATE_LIMITED
    assert quarantined.value.retryable is True


@pytest.mark.asyncio
async def test_quarantined_profile_becomes_eligible_after_cooldown(tmp_path: Path) -> None:
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "account.txt").write_text(VALID_NETSCAPE, encoding="utf-8")
    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, CookieMaterialProvider(tmp_path))
    profiles = await registry.scan_source("youtube")
    profile_id = compute_profile_id("youtube", "account.txt")
    planner = AuthAttemptPlanner(settings)
    health = AuthProfileHealth(
        source_key="youtube",
        profile_id=profile_id,
        state=ProfileHealthState.QUARANTINED,
        cooldown_until=datetime.now(UTC) - timedelta(seconds=1),
    )

    assert planner.select_profile("youtube", profiles, {profile_id: health}) == AuthProfileRef(
        "youtube", profile_id
    )


# =====================================================================
# 4. RESOLVE -> DOWNLOAD AUTH AFFINITY TESTS
# =====================================================================


@pytest.mark.asyncio
async def test_auth_affinity_prefers_resolved_profile(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")
    (yt_dir / "acc2.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path)
    registry = CookieProfileRegistry.from_settings(settings, provider)
    planner = AuthAttemptPlanner(settings)
    repo = InMemoryAuthProfileRepository()
    sessions = cast(async_sessionmaker[AsyncSession], DummySessionFactory())
    service = SourceAccessService(registry, repo, planner, sessions)

    id2 = compute_profile_id("youtube", "acc2.txt")
    preferred_ref = AuthProfileRef("youtube", id2)

    download_cookies: list[Path] = []

    async def mock_download(temp_cookies: Path | None) -> str:
        if temp_cookies is None:
            raise SourceAccessFailure(
                kind=SourceAccessFailureKind.AUTH_REQUIRED,
                message="Sign in required",
                source_key="youtube",
            )
        download_cookies.append(temp_cookies)
        return "downloaded"

    # Explicitly ask to use preferred profile
    result, auth_ref = await service.execute_access(
        source_key="youtube",
        policy=SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        preferred_profile_id=preferred_ref.profile_id,
        operation=mock_download,
    )

    assert result == "downloaded"
    assert auth_ref is not None
    assert auth_ref.profile_id == id2
    assert len(download_cookies) == 1


# =====================================================================
# 5. PER-PROFILE CONCURRENCY GUARD TESTS
# =====================================================================


@pytest.mark.asyncio
async def test_per_profile_concurrency_guard(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    (yt_dir / "acc1.txt").write_text(VALID_NETSCAPE, encoding="utf-8")

    settings = SourceAuthSettings(cookie_root=tmp_path, profile_max_concurrency=1)
    registry = CookieProfileRegistry.from_settings(settings, provider)

    id1 = compute_profile_id("youtube", "acc1.txt")
    ref = AuthProfileRef("youtube", id1)

    concurrent_leases = 0
    max_observed_concurrent = 0

    async def worker() -> None:
        nonlocal concurrent_leases, max_observed_concurrent
        async with registry.lease_profile(ref) as temp_copy:
            assert await asyncio.to_thread(temp_copy.is_file)
            concurrent_leases += 1
            if concurrent_leases > max_observed_concurrent:
                max_observed_concurrent = concurrent_leases
            await asyncio.sleep(0.05)
            concurrent_leases -= 1

    await asyncio.gather(worker(), worker(), worker())

    # With concurrency limit = 1, max concurrent leases must NEVER exceed 1
    assert max_observed_concurrent == 1
