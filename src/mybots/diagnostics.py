from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import asdict, dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from mybots.config import load_settings
from mybots.db.engine import create_engine
from mybots.db.health import check_database, get_alembic_revision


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
        await check_database(engine)
        return {"ready": True, "revision": await get_alembic_revision(engine)}
    except Exception as exc:  # diagnostics intentionally summarizes external failure
        return {"ready": False, "error_type": type(exc).__name__}


async def diagnose() -> dict[str, object]:
    settings = load_settings()
    engine = create_engine(settings.postgres)
    try:
        report: dict[str, object] = {
            "postgres": await _db(engine),
            "ffmpeg": asdict(
                await _run_version(settings.media.ffmpeg_bin, "-hide_banner", "-version")
            ),
            "ffprobe": asdict(
                await _run_version(settings.media.ffprobe_bin, "-hide_banner", "-version")
            ),
            "h264_nvenc_compiled": await _has_encoder(settings.media.ffmpeg_bin, "h264_nvenc"),
            "nvidia_smi": asdict(await _run_version("nvidia-smi")),
            "telegram_api": {
                "configured_base_url": settings.telegram.bot_api_base_url,
                "local_mode": settings.telegram.bot_api_local_mode,
                "bot_token_configured": bool(
                    settings.telegram.bot_token and settings.telegram.bot_token.get_secret_value()
                ),
            },
        }
        return report
    finally:
        await engine.dispose()


def main() -> None:
    print(json.dumps(asyncio.run(diagnose()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
