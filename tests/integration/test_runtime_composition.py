"""Runtime composition gate: verifies registries are frozen and capability-filtered."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

import pytest

from mybots.bootstrap import Runtime
from mybots.config import load_settings
from mybots.db.models.jobs import JobRow
from mybots.jobs.models import JobResourceClass
from mybots.jobs.scheduler import JobScheduler
from mybots.jobs.worker import JobWorker
from mybots.sources.public_video import PUBLIC_VIDEO_SOURCES


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "telegram_enabled,telegram_only", [(False, False), (True, False), (True, True)]
)
async def test_runtime_registries_are_frozen_and_capability_filtered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, telegram_enabled: bool, telegram_only: bool
) -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("MYBOTS_TEST_DATABASE_URL is not set; skipping runtime composition gate")
    parsed = urlsplit(url)
    monkeypatch.setenv("POSTGRES_HOST", parsed.hostname or "")
    monkeypatch.setenv("POSTGRES_PORT", str(parsed.port or 5432))
    monkeypatch.setenv("POSTGRES_USER", parsed.username or "")
    monkeypatch.setenv("POSTGRES_PASSWORD", parsed.password or "")
    monkeypatch.setenv("POSTGRES_DB", parsed.path.lstrip("/"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fixture-token" if telegram_enabled else "")
    monkeypatch.setenv("APP_TELEGRAM_ONLY", str(telegram_only))
    monkeypatch.setenv("WEBAPP_ENABLED", str(telegram_only))
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MEDIA_TEMP_ROOT", str(tmp_path / "tmp"))
    load_settings.cache_clear()

    async def no_background_start(_self: object) -> None:
        return None

    monkeypatch.setattr(JobScheduler, "start", no_background_start)
    monkeypatch.setattr(JobWorker, "start", no_background_start)
    runtime = await Runtime.create()
    try:
        assert runtime.source_registry.registered_keys == frozenset(
            {
                "youtube",
                "instagram",
                "generic_web",
                "spotify",
                "soundcloud",
                "yandex_music",
                *PUBLIC_VIDEO_SOURCES,
            }
        )
        assert runtime.fetch_backend_registry.registered_keys == frozenset(
            {"safe_http", "yt_dlp", "instagram", "public_video", "open_audio"}
        )
        expected_handlers = {"download", "asset_acquisition", "audio_derivation"}
        if telegram_enabled:
            expected_handlers.update(
                {
                    "delivery",
                    "telegram_update",
                    "telegram_cleanup",
                    "telegram_buttons",
                    "audio_send",
                    "media_edit",
                    "telegram_import",
                }
            )
        if telegram_only:
            expected_handlers.difference_update(
                {"media_edit", "telegram_import", "audio_derivation"}
            )
            assert runtime.workspace and runtime.workspace.storage.telegram_only
            assert not runtime.settings.webapp.enabled and not runtime.workspace.base
            assert not (tmp_path / "media").exists()
        assert runtime.job_worker.handler_registry.registered_types == expected_handlers
        dummy = cast(Any, SimpleNamespace(key="invalid", job_type="invalid"))
        with pytest.raises(Exception, match="frozen"):
            runtime.source_registry.register(dummy)
        with pytest.raises(Exception, match="cannot register"):
            runtime.fetch_backend_registry.register(dummy)
        with pytest.raises(Exception, match="frozen"):
            runtime.job_worker.handler_registry.register(dummy)
        if not telegram_enabled:
            queue = uuid.uuid4().hex
            async with runtime.session_factory() as session:
                async with session.begin():
                    job, _created = await runtime.job_service.enqueue(
                        session,
                        "delivery",
                        JobResourceClass.TELEGRAM,
                        f"missing-handler:{queue}",
                        {"delivery_id": str(uuid.uuid4())},
                    )
                    row = await session.get(JobRow, job.id)
                    assert row is not None
                    row.queue_name = queue
            async with runtime.session_factory() as session:
                async with session.begin():
                    claimed = await runtime.job_worker.repository.claim_next_job(
                        session=session,
                        worker_id="no-telegram",
                        lease_seconds=90,
                        allowed_job_types=runtime.job_worker.handler_registry.registered_types,
                        queue_name=queue,
                    )
                    assert claimed is None
    finally:
        await runtime.close()
        load_settings.cache_clear()
