from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from mybots.config import TelegramSettings, load_settings
from mybots.db.engine import create_engine
from mybots.db.health import EXPECTED_ALEMBIC_REVISION, get_alembic_revision
from mybots.media.video import nvenc_available
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.polling import POLL_HEARTBEAT


@dataclass(slots=True)
class CommandResult:
    available: bool
    first_line: str | None = None


async def _run_version(binary: str, *args: str) -> CommandResult:
    resolved = shutil.which(binary)
    if resolved is None:
        return CommandResult(available=False)
    proc = await asyncio.create_subprocess_exec(
        resolved,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    line = stdout.decode(errors="replace").splitlines()[0] if stdout else None
    return CommandResult(available=proc.returncode == 0, first_line=line)


async def _has_encoder(ffmpeg: str, encoder: str) -> bool:
    resolved = shutil.which(ffmpeg)
    if resolved is None:
        return False
    proc = await asyncio.create_subprocess_exec(
        resolved,
        "-hide_banner",
        "-encoders",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    return proc.returncode == 0 and encoder in stdout.decode(errors="replace")


async def _db(engine: AsyncEngine) -> dict[str, object]:
    try:
        async with asyncio.timeout(5):
            revision = await get_alembic_revision(engine)
        return {
            "ready": revision == EXPECTED_ALEMBIC_REVISION,
            "revision": revision,
            "expected_revision": EXPECTED_ALEMBIC_REVISION,
        }
    except Exception as exc:  # diagnostics intentionally summarizes external failure
        return {"ready": False, "error_type": type(exc).__name__}


def _poll_state() -> tuple[float | None, bool]:
    try:
        timestamp, _, workers = POLL_HEARTBEAT.read_text(encoding="ascii").partition(" ")
        return max(0.0, time.time() - float(timestamp)), workers == "1"
    except (OSError, ValueError):
        return None, False


async def _telegram(settings: TelegramSettings) -> dict[str, object]:
    age, workers_ready = _poll_state()
    token = settings.bot_token
    configured = token is not None and bool(token.get_secret_value())
    result: dict[str, object] = {
        "local_mode": settings.bot_api_local_mode,
        "bot_token_configured": configured,
        "last_successful_poll_age_seconds": age,
        "poll_ready": age is not None and age < settings.poll_timeout_seconds + 30,
        "get_me_ready": False,
        "workers_ready": workers_ready,
    }
    if configured and token is not None:
        gateway = TelegramGateway(
            TelegramBotApiClient(base_url=settings.bot_api_base_url, token=token, timeout_seconds=5)
        )
        try:
            async with asyncio.timeout(5):
                result["get_me_ready"] = (await gateway.get_me()).is_bot
        except Exception as exc:
            result["error_type"] = type(exc).__name__
        finally:
            await gateway.close()
    return result


async def _operational_counts(engine: AsyncEngine) -> dict[str, object]:
    async with engine.connect() as connection:
        queue = await connection.execute(
            text("""
                SELECT resource_class::text, status::text, count(*)
                FROM jobs.jobs GROUP BY resource_class, status
                ORDER BY resource_class, status
            """)
        )
        pending_age, active_leases = (
            await connection.execute(
                text("""
                    SELECT EXTRACT(EPOCH FROM now() - min(created_at)
                               FILTER (WHERE status = 'pending'))::double precision,
                           count(*) FILTER (WHERE status = 'running' AND lease_until > now())
                    FROM jobs.jobs
                """)
            )
        ).one()
        unknown_sends = await connection.scalar(
            text("SELECT count(*) FROM delivery.deliveries WHERE last_error_code = :code"),
            {"code": "telegram_send_ambiguous"},
        )
        inbox = await connection.scalar(
            text("SELECT count(*) FROM telegram.updates WHERE status != 'processed'")
        )
        profiles = await connection.execute(
            text("SELECT source_key, state, count(*) FROM sources.auth_profiles GROUP BY 1, 2")
        )
    return {
        "queue_counts": [
            dict(resource=resource, status=status, count=count) for resource, status, count in queue
        ],
        "oldest_pending_age_seconds": pending_age,
        "active_leases": active_leases,
        "ambiguous_deliveries": unknown_sends,
        "unprocessed_updates": inbox,
        "auth_profiles": [
            dict(source=source, state=state, count=count) for source, state, count in profiles
        ],
    }


def _free_space(path: Path) -> int | None:
    for candidate in (path, *path.parents):
        if candidate.is_dir():
            return shutil.disk_usage(candidate).free
    return None


async def health() -> bool:
    settings = load_settings()
    engine = create_engine(settings.postgres)
    try:
        database, telegram = await asyncio.gather(_db(engine), _telegram(settings.telegram))
        return _production_status(database, telegram) == "RUNNING"
    finally:
        await engine.dispose()


def _production_status(database: dict[str, object], telegram: dict[str, object]) -> str:
    if not database["ready"] or not telegram["bot_token_configured"]:
        return "NOT_READY"
    if not (telegram["poll_ready"] and telegram["get_me_ready"] and telegram["workers_ready"]):
        return "DEGRADED"
    return "RUNNING"


async def diagnose() -> dict[str, object]:
    settings = load_settings()
    engine = create_engine(settings.postgres)
    try:
        database, telegram = await asyncio.gather(_db(engine), _telegram(settings.telegram))
        report: dict[str, object] = {
            "status": _production_status(database, telegram),
            "telegram_only": settings.runtime.telegram_only,
            "webapp_enabled": settings.webapp.enabled,
            "postgres": database,
            "ffmpeg": asdict(
                await _run_version(settings.media.ffmpeg_bin, "-hide_banner", "-version")
            ),
            "ffprobe": asdict(
                await _run_version(settings.media.ffprobe_bin, "-hide_banner", "-version")
            ),
            "h264_nvenc_compiled": await _has_encoder(settings.media.ffmpeg_bin, "h264_nvenc"),
            "preferred_video_backend": settings.media.preferred_video_backend,
            "nvenc_ready": await nvenc_available(settings.media.ffmpeg_bin)
            if settings.media.preferred_video_backend != "cpu"
            else False,
            "nvidia_smi": asdict(await _run_version("nvidia-smi")),
            "telegram_api": telegram,
            "media_free_bytes": _free_space(settings.media.root),
            "temp_free_bytes": _free_space(settings.media.temp_root),
        }
        try:
            async with asyncio.timeout(5):
                report["work"] = await _operational_counts(engine)
        except Exception as exc:
            report["work"] = {"error_type": type(exc).__name__}
        return report
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--health", action="store_true")
    if parser.parse_args().health:
        raise SystemExit(0 if asyncio.run(health()) else 1)
    print(json.dumps(asyncio.run(diagnose()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
