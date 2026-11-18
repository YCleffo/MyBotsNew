"""Unit tests for Core User, Access, RBAC, and Source Registry."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.models import AccessContext
from mybots.access.repository import (
    PERM_ADMIN_ACCESS,
    PERM_DOWNLOADS_CANCEL_OWN,
    PERM_DOWNLOADS_CREATE,
    PERM_SOURCES_USE,
    ROLE_USER,
    AccessRepository,
)
from mybots.access.service import AccessService
from mybots.core.errors import (
    AccessDeniedError,
    SourceRegistryError,
    UserBlockedError,
    UserNotFoundError,
)
from mybots.core.ids import new_id
from mybots.core.models import (
    TelegramIdentityInput,
    User,
    UserStatus,
)
from mybots.sources.models import (
    DownloadContext,
    DownloadResult,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
    Source,
    SourceMetadata,
)
from mybots.sources.registry import SourceRegistry

# ─── Mock / Test Adapters ───────────────────────────────────────────────────


class DummyAdapter:
    def __init__(self, key: str, prefixes: list[str]) -> None:
        self.key = key
        self.prefixes = prefixes

    def match(self, url: str) -> bool:
        return any(url.startswith(p) for p in self.prefixes)

    async def normalize(self, url: str) -> NormalizedSource:
        return NormalizedSource(normalized_url=url.strip().lower(), adapter_key=self.key)

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        return ResolvedContent(
            source=self.key,
            canonical_url=context.normalized_url,
            external_id=None,
            content_type="single",
            items=[ResolvedItem(position=1, external_id=None, media_kind="video")],
        )

    async def probe(self, context: Any) -> SourceMetadata:
        return SourceMetadata(title=f"Probed by {self.key}")

    async def download(self, context: DownloadContext) -> DownloadResult:
        return DownloadResult(success=True)


class MockAccessRepository:
    def __init__(self) -> None:
        self.contexts: dict[UUID, AccessContext] = {}

    async def get_access_context(self, session: Any, user_id: UUID) -> AccessContext | None:
        return self.contexts.get(user_id)

    async def assign_role(
        self, session: Any, user_id: UUID, role_code: str, granted_by_user_id: UUID | None
    ) -> None:
        pass

    async def remove_role(self, session: Any, user_id: UUID, role_code: str) -> None:
        pass


# ─── UUIDv7 Tests ────────────────────────────────────────────────────────────


def test_uuidv7_generation() -> None:
    id1 = new_id()
    import time

    time.sleep(0.005)
    id2 = new_id()
    assert isinstance(id1, UUID)
    assert isinstance(id2, UUID)
    assert id1 != id2
    assert id1.version == 7
    assert id2.version == 7
    # UUIDv7 are monotonically non-decreasing over time
    assert id1 < id2


# ─── Domain User Model Tests ─────────────────────────────────────────────────


def test_user_domain_model() -> None:
    uid = new_id()
    now = datetime.now(tz=UTC)
    user = User(
        id=uid,
        status=UserStatus.ACTIVE,
        display_name="Test User",
        locale="en",
        timezone="UTC",
        created_at=now,
        updated_at=now,
    )
    assert user.is_active is True
    assert user.is_blocked is False

    blocked_user = User(
        id=uid,
        status=UserStatus.BLOCKED,
        display_name="Blocked",
        locale="en",
        timezone="UTC",
        created_at=now,
        updated_at=now,
    )
    assert blocked_user.is_active is False
    assert blocked_user.is_blocked is True


def test_telegram_identity_input_normalization() -> None:
    inp = TelegramIdentityInput(
        telegram_user_id=123456789,
        username="  TestUser  ",
        first_name="  First  ",
        last_name=None,
        language_code="EN-US",
    )
    assert inp.clean_username == "TestUser"
    assert inp.clean_first_name == "First"
    assert inp.clean_language_code == "en-us"


# ─── AccessService Tests ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_access_service_has_and_require_permission() -> None:
    mock_repo = MockAccessRepository()
    service = AccessService(repository=cast(AccessRepository, mock_repo))

    user_id = new_id()
    ctx = AccessContext(
        user_id=user_id,
        is_active=True,
        roles=frozenset([ROLE_USER]),
        permissions=frozenset([PERM_DOWNLOADS_CREATE, PERM_DOWNLOADS_CANCEL_OWN, PERM_SOURCES_USE]),
    )
    mock_repo.contexts[user_id] = ctx

    session = cast(AsyncSession, None)
    fetched_ctx = await service.get_access_context(session, user_id)
    assert fetched_ctx == ctx
    assert service.has_permission(fetched_ctx, PERM_DOWNLOADS_CREATE) is True
    assert service.has_permission(fetched_ctx, PERM_ADMIN_ACCESS) is False

    # require_permission should pass for allowed
    service.require_permission(fetched_ctx, PERM_DOWNLOADS_CREATE)

    # require_permission should raise AccessDeniedError for forbidden
    with pytest.raises(AccessDeniedError) as exc_info:
        service.require_permission(fetched_ctx, PERM_ADMIN_ACCESS)
    assert exc_info.value.permission == PERM_ADMIN_ACCESS


@pytest.mark.asyncio
async def test_access_service_blocked_user_denied() -> None:
    mock_repo = MockAccessRepository()
    service = AccessService(repository=cast(AccessRepository, mock_repo))

    user_id = new_id()
    ctx = AccessContext(
        user_id=user_id,
        is_active=False,
        roles=frozenset([ROLE_USER]),
        permissions=frozenset([PERM_DOWNLOADS_CREATE]),
    )
    mock_repo.contexts[user_id] = ctx

    session = cast(AsyncSession, None)
    with pytest.raises(UserBlockedError):
        await service.get_access_context(session, user_id)


@pytest.mark.asyncio
async def test_access_service_user_not_found() -> None:
    mock_repo = MockAccessRepository()
    service = AccessService(repository=cast(AccessRepository, mock_repo))
    session = cast(AsyncSession, None)

    user_id = new_id()
    with pytest.raises(UserNotFoundError):
        await service.get_access_context(session, user_id)


# ─── SourceRegistry Tests ────────────────────────────────────────────────────


def test_source_registry_duplicate_key_rejection() -> None:
    registry = SourceRegistry()
    adapter1 = DummyAdapter("youtube", ["https://youtube.com", "https://youtu.be"])
    adapter2 = DummyAdapter("youtube", ["https://youtube.com"])

    registry.register(adapter1)
    with pytest.raises(SourceRegistryError, match="Duplicate adapter key"):
        registry.register(adapter2)


def test_source_registry_matching_and_filtering() -> None:
    registry = SourceRegistry()
    yt = DummyAdapter("yt_adapter", ["https://youtube.com/", "https://youtu.be/"])
    tg = DummyAdapter("tg_adapter", ["https://t.me/"])
    registry.register(yt)
    registry.register(tg)

    now = datetime.now(tz=UTC)
    # DB rows
    db_sources = [
        Source(
            id=new_id(),
            key="youtube",
            title="YouTube",
            adapter_key="yt_adapter",
            enabled=True,
            sort_order=10,
            capabilities={},
            public_config={},
            created_at=now,
            updated_at=now,
        ),
        Source(
            id=new_id(),
            key="telegram",
            title="Telegram",
            adapter_key="tg_adapter",
            enabled=False,  # disabled!
            sort_order=20,
            capabilities={},
            public_config={},
            created_at=now,
            updated_at=now,
        ),
    ]

    # Matching against enabled youtube source should succeed
    matched = registry.match_source("https://youtube.com/watch?v=123", db_sources)
    assert matched is not None
    source, adapter = matched
    assert source.key == "youtube"
    assert adapter.key == "yt_adapter"

    # Matching against disabled telegram source should return None
    assert registry.match_source("https://t.me/c/123/456", db_sources) is None


def test_source_registry_unknown_db_adapter_key_rejected() -> None:
    registry = SourceRegistry()
    now = datetime.now(tz=UTC)
    invalid_db_source = Source(
        id=new_id(),
        key="malicious",
        title="Malicious",
        adapter_key="non_existent_adapter",
        enabled=True,
        sort_order=1,
        capabilities={},
        public_config={},
        created_at=now,
        updated_at=now,
    )

    with pytest.raises(SourceRegistryError, match="references unknown adapter_key"):
        registry.validate_sources([invalid_db_source])


def test_source_registry_deterministic_ordering() -> None:
    registry = SourceRegistry()
    generic = DummyAdapter("generic_web", ["https://"])
    specific = DummyAdapter("specific", ["https://specific.com/"])
    registry.register(generic)
    registry.register(specific)

    now = datetime.now(tz=UTC)
    db_sources = [
        Source(
            id=new_id(),
            key="spec",
            title="Specific",
            adapter_key="specific",
            enabled=True,
            sort_order=10,  # Lower sort_order evaluated first
            capabilities={},
            public_config={},
            created_at=now,
            updated_at=now,
        ),
        Source(
            id=new_id(),
            key="gen",
            title="Generic",
            adapter_key="generic_web",
            enabled=True,
            sort_order=0,
            capabilities={},
            public_config={},
            created_at=now,
            updated_at=now,
        ),
    ]

    from dataclasses import replace

    db_sources.append(
        replace(db_sources[1], id=new_id(), key="legacy", adapter_key="dummy_test", sort_order=-1)
    )
    matched = registry.match_source("https://specific.com/video", db_sources)
    assert matched is not None
    assert matched[0].key == "spec"
    assert [row.key for row in registry.unknown_sources(db_sources)] == ["legacy"]
    assert registry.enabled_adapters_for(db_sources) == [specific, generic]
    fallback = registry.match_source("https://example.com/photo.png", db_sources)
    assert fallback is not None and fallback[0].key == "gen"
