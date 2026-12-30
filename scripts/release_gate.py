"""Disposable-PostgreSQL offline gate shared by development and GitHub CI."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote

import asyncpg

from mybots.config import PostgresSettings
from mybots.db.health import EXPECTED_ALEMBIC_REVISION

ROOT = Path(__file__).resolve().parent.parent


def docker_network_args() -> list[str]:
    if os.name == "nt":
        network = os.getenv("MYBOTS_TEST_DOCKER_NETWORK")
        if not network or network == "mybots_default":
            raise RuntimeError("Set MYBOTS_TEST_DOCKER_NETWORK to the isolated test network")
        return ["--network", network]
    return ["--add-host", "host.docker.internal:host-gateway"]


def local_psql(settings: PostgresSettings, database: str, sql: str) -> str:
    """Use the compose PostgreSQL socket on Windows/Python 3.14 gate hosts."""
    container = subprocess.run(
        ["docker", "compose", "ps", "-q", "postgres"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not container:
        raise RuntimeError("Compose PostgreSQL container is not running")
    network = docker_network_args()[1]
    attached = subprocess.run(
        ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", container],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if network not in json.loads(attached):
        raise RuntimeError("Compose PostgreSQL is outside the isolated test network")
    return subprocess.run(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            settings.user,
            "-d",
            database,
            "-Atc",
            sql,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def run(name: str, command: list[str], *, env: dict[str, str] | None = None) -> None:
    print(f"\n== {name} ==", flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True)


def check_hygiene() -> None:
    for directory in ("src", "tests", "migrations"):
        for path in (ROOT / directory).rglob("*.py"):
            content = path.read_text(encoding="utf-8")
            for marker in ("type: ignore", "pyright: ignore", "# noqa"):
                if marker in content:
                    raise RuntimeError(
                        f"Forbidden suppression {marker} in {path.relative_to(ROOT)}"
                    )
    tracked = subprocess.run(
        ["git", "ls-files", "runtime/cookies"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    if tracked.strip():
        raise RuntimeError("Cookie material is tracked by Git")
    check_secret_scan()


def check_secret_scan() -> None:
    env_path = ROOT / ".env"
    if not env_path.is_file():
        print("Secret scan: no local .env; archive and tracked-path checks still apply", flush=True)
        return
    example_values: dict[str, str] = {}
    example_path = ROOT / ".env.example"
    if example_path.is_file():
        for line in example_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                example_values[key.strip()] = value.strip().strip("\"'")
    secrets: dict[str, bytes] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        is_documented_placeholder = (
            value == example_values.get(key)
            and re.search(r"change|example|your|replace|placeholder", value, re.I) is not None
        )
        if (
            key.endswith(("_PASSWORD", "_TOKEN", "_SECRET"))
            and len(value) >= 12
            and not is_documented_placeholder
        ):
            secrets[key] = value.encode("utf-8")
    if not secrets:
        print("Secret scan: no eligible local secret values", flush=True)
        return
    paths = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    checked = 0
    for raw_path in paths:
        if not raw_path:
            continue
        relative = Path(os.fsdecode(raw_path))
        path = ROOT / relative
        if not path.is_file() or path.is_symlink():
            continue
        content = path.read_bytes()
        for key, secret in secrets.items():
            if secret in content:
                raise RuntimeError(f"Local {key} value found in source file {relative}")
        checked += 1
    print(f"Secret scan: checked {checked} source files against local secret values", flush=True)


def create_source_archive(archive: Path) -> None:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        raise RuntimeError("PowerShell is required for source archive gate")
    subprocess.run(
        [
            shell,
            "-NoProfile",
            "-File",
            "scripts/create-project-zip.ps1",
            "-OutputPath",
            str(archive),
            "-Full",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )


def check_source_archive() -> None:
    print("\n== Source archive hygiene ==", flush=True)
    with tempfile.TemporaryDirectory(prefix="mybots-source-archive-") as directory:
        archive = Path(directory) / "mybots-source.zip"
        create_source_archive(archive)
        with zipfile.ZipFile(archive) as handle:
            names = handle.namelist()
        unsafe = [
            name
            for name in names
            if name.startswith(("runtime/", "data/"))
            or (Path(name).name.startswith(".env") and Path(name).name != ".env.example")
        ]
        if unsafe:
            raise RuntimeError("Source archive contains operator material")
        print(f"Checked {len(names)} source archive entries", flush=True)


def maintenance_address(settings: PostgresSettings) -> tuple[str, int]:
    host = os.getenv("MYBOTS_TEST_ADMIN_HOST") or settings.host
    port = int(os.getenv("MYBOTS_TEST_ADMIN_PORT") or settings.port)
    if host == "postgres" and os.name == "nt":
        host = "127.0.0.1"
        port = int(os.getenv("POSTGRES_PUBLISH_PORT", "55432"))
    return host, port


async def database_action(
    settings: PostgresSettings, name: str, *, create: bool
) -> tuple[str, int]:
    if not re.fullmatch(r"mybots_gate_[0-9a-f]{16}", name):
        raise ValueError("Unsafe disposable database name")
    host, port = maintenance_address(settings)
    connection = await asyncpg.connect(
        host=host,
        port=port,
        user=settings.user,
        password=settings.password.get_secret_value(),
        database="postgres",
    )
    try:
        if create:
            await connection.execute(f'CREATE DATABASE "{name}"')
        else:
            await connection.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    finally:
        await connection.close()
    return host, port


async def verify_migration(
    settings: PostgresSettings, name: str, host: str, port: int, *, populated: bool
) -> None:
    connection = await asyncpg.connect(
        host=host,
        port=port,
        user=settings.user,
        password=settings.password.get_secret_value(),
        database=name,
    )
    try:
        revision = await connection.fetchval("SELECT version_num FROM alembic_version")
        if revision != EXPECTED_ALEMBIC_REVISION:
            raise RuntimeError(f"Migration rehearsal ended at {revision}")
        if not await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
            "WHERE table_schema='delivery' AND table_name='telegram_file_cache')"
        ):
            raise RuntimeError("Telegram file cache table is missing")
        if populated and not await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.users u JOIN core.members m ON m.user_id=u.id "
            "WHERE m.approved AND u.id='00000000-0000-4000-8000-000000000005')"
        ):
            raise RuntimeError("Populated migration rehearsal lost its sentinel user or approval")
    finally:
        await connection.close()


async def seed_rehearsal(settings: PostgresSettings, name: str, host: str, port: int) -> None:
    connection = await asyncpg.connect(
        host=host,
        port=port,
        user=settings.user,
        password=settings.password.get_secret_value(),
        database=name,
    )
    try:
        await connection.execute(
            "INSERT INTO core.users (id, display_name) VALUES "
            "('00000000-0000-4000-8000-000000000005', 'gate-sentinel')"
        )
    finally:
        await connection.close()


def gate_database_action(settings: PostgresSettings, name: str, *, create: bool) -> tuple[str, int]:
    if not re.fullmatch(r"mybots_gate_[0-9a-f]{16}", name):
        raise ValueError("Unsafe disposable database name")
    if os.name == "nt":
        sql = f'CREATE DATABASE "{name}"' if create else f'DROP DATABASE "{name}" WITH (FORCE)'
        local_psql(settings, "postgres", sql)
        return maintenance_address(settings)
    return asyncio.run(database_action(settings, name, create=create))


def gate_verify_migration(
    settings: PostgresSettings, name: str, host: str, port: int, *, populated: bool
) -> None:
    if os.name != "nt":
        asyncio.run(verify_migration(settings, name, host, port, populated=populated))
        return
    revision = local_psql(settings, name, "SELECT version_num FROM alembic_version")
    if revision != EXPECTED_ALEMBIC_REVISION:
        raise RuntimeError(f"Migration rehearsal ended at {revision}")
    exists = local_psql(
        settings, name, "SELECT to_regclass('delivery.telegram_file_cache') IS NOT NULL"
    )
    if exists != "t":
        raise RuntimeError("Telegram file cache table is missing")
    if populated:
        sentinel = local_psql(
            settings,
            name,
            "SELECT EXISTS (SELECT 1 FROM core.users u JOIN core.members m ON m.user_id=u.id "
            "WHERE m.approved AND u.id='00000000-0000-4000-8000-000000000005')",
        )
        if sentinel != "t":
            raise RuntimeError("Populated migration rehearsal lost its sentinel user or approval")


def gate_seed_rehearsal(settings: PostgresSettings, name: str, host: str, port: int) -> None:
    if os.name != "nt":
        asyncio.run(seed_rehearsal(settings, name, host, port))
        return
    local_psql(
        settings,
        name,
        "INSERT INTO core.users (id, display_name) VALUES "
        "('00000000-0000-4000-8000-000000000005', 'gate-sentinel')",
    )


def check_historical_sources(
    settings: PostgresSettings, name: str, host: str, port: int, *, seed: bool
) -> None:
    if seed:
        sql = """
            INSERT INTO sources.sources (id, key, title, adapter_key, enabled, sort_order)
            VALUES
                ('019c3000-0000-7000-8000-000000000019', 'instagram', 'Historical', 'dummy_test', true, 0),
                ('019c3000-0000-7000-8000-000000000020', 'old_disabled', 'Historical', 'dummy_test_2', false, 1);
            INSERT INTO media.media_items (id, source_id, external_id)
            VALUES ('019c3000-0000-7000-8000-000000000021', '019c3000-0000-7000-8000-000000000019',
                    'historical-gate-test');
        """
    else:
        sql = """
            SELECT (
                EXISTS (SELECT 1 FROM sources.sources WHERE adapter_key = 'instagram' AND enabled)
                AND EXISTS (
                    SELECT 1 FROM media.media_items m JOIN sources.sources s ON m.source_id = s.id
                    WHERE m.external_id = 'historical-gate-test' AND s.key = 'instagram'
                        AND s.adapter_key = 'dummy_test' AND s.enabled
                )
                AND EXISTS (SELECT 1 FROM sources.sources WHERE adapter_key = 'dummy_test_2' AND NOT enabled)
            )::int
        """

    if os.name == "nt":
        result = local_psql(settings, name, sql)
    else:

        async def query() -> str:
            connection = await asyncpg.connect(
                host=host,
                port=port,
                user=settings.user,
                password=settings.password.get_secret_value(),
                database=name,
            )
            try:
                if seed:
                    await connection.execute(sql)
                    return ""
                return str(await connection.fetchval(sql))
            finally:
                await connection.close()

        result = asyncio.run(query())
    if not seed and result != "1":
        raise RuntimeError(
            "Migration did not preserve historical sources and their media reference"
        )


def run_migration(revision: str, env: dict[str, str], name: str, port: int, label: str) -> None:
    if os.name == "nt":
        command = [
            "docker",
            "run",
            "--rm",
            *docker_network_args(),
            "-e",
            "POSTGRES_HOST=postgres",
            "-e",
            "POSTGRES_PORT=5432",
            "-e",
            f"POSTGRES_DB={name}",
            "-e",
            "POSTGRES_USER",
            "-e",
            "POSTGRES_PASSWORD",
            "mybots:release-gate",
            "python",
            "-m",
            "alembic",
            "upgrade",
            revision,
        ]
    else:
        command = [sys.executable, "-m", "alembic", "upgrade", revision]
    run(label, command, env=env)


def migration_rehearsals(settings: PostgresSettings) -> None:
    for revision in (
        "0020_public_sources",
        "0018_source_access_hardening",
        "0017_asset_role",
        "0016_telegram_action_tokens",
        "0015_source_auth_profiles",
        "0014_asset_media_kind",
        "0005_auth_webapp_sessions_and_rbac_manage",
    ):
        name = f"mybots_gate_{uuid.uuid4().hex[:16]}"
        host, port = gate_database_action(settings, name, create=True)
        env = gate_environment(settings, name, host, port)
        populated = revision.startswith(("0005_", "0020_"))
        historical = revision.startswith("0018_")
        try:
            run_migration(revision, env, name, port, f"Migration baseline {revision}")
            if populated:
                gate_seed_rehearsal(settings, name, host, port)
            if historical:
                check_historical_sources(settings, name, host, port, seed=True)
            run_migration("head", env, name, port, f"Migration {revision} to HEAD")
            gate_verify_migration(settings, name, host, port, populated=populated)
            if historical:
                check_historical_sources(settings, name, host, port, seed=False)
        finally:
            gate_database_action(settings, name, create=False)
            print(f"Removed disposable migration database {name}", flush=True)


def gate_environment(settings: PostgresSettings, name: str, host: str, port: int) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        POSTGRES_DB=name,
        POSTGRES_USER=settings.user,
        POSTGRES_PASSWORD=settings.password.get_secret_value(),
        POSTGRES_HOST=host,
        POSTGRES_PORT=str(port),
        APP_ENV="test",
        TELEGRAM_BOT_TOKEN="",
    )
    env["MYBOTS_TEST_DATABASE_URL"] = (
        f"postgresql+asyncpg://{quote(settings.user)}:"
        f"{quote(settings.password.get_secret_value())}@{host}:{port}/{name}"
    )
    return env


def docker_smoke(env: dict[str, str], name: str, port: int, *, image_built: bool = False) -> None:
    image = "mybots:release-gate"
    if not image_built:
        run("Docker build", ["docker", "build", "-t", image, "-f", "Dockerfile", "."])
    host = "postgres" if os.name == "nt" else "host.docker.internal"
    container_port = 5432 if os.name == "nt" else port
    docker_env = [
        "-e",
        f"POSTGRES_HOST={host}",
        "-e",
        f"POSTGRES_PORT={container_port}",
        "-e",
        f"POSTGRES_DB={name}",
        "-e",
        "POSTGRES_USER",
        "-e",
        "POSTGRES_PASSWORD",
        "-e",
        "TELEGRAM_BOT_TOKEN=",
    ]
    prefix = ["docker", "run", "--rm", *docker_network_args()]
    run(
        "Docker startup diagnostics",
        [*prefix, *docker_env, image, "python", "-m", "mybots.diagnostics"],
        env=env,
    )
    run(
        "Docker runtime startup",
        [*prefix, *docker_env, "-e", "APP_RUN_FOREVER=false", image, "python", "-m", "mybots"],
        env=env,
    )
    run(
        "Docker image excludes cookie material",
        [*prefix, image, "test", "!", "-e", "/run/mybots/cookies"],
    )
    with tempfile.TemporaryDirectory(prefix="mybots-cookie-mount-") as cookie_dir:
        os.chmod(cookie_dir, 0o755)
        run(
            "Docker cookie mount is read-only",
            [
                *prefix,
                "--mount",
                f"type=bind,source={cookie_dir},target=/run/mybots/cookies,readonly",
                image,
                "python",
                "-c",
                "from pathlib import Path; "
                "p=Path('/run/mybots/cookies/.gate-write'); "
                "assert not p.exists(); "
                "assert not __import__('os').access(p.parent, __import__('os').W_OK)",
            ],
        )
    docker_shutdown_smoke(env, docker_env, image)


def docker_shutdown_smoke(env: dict[str, str], docker_env: list[str], image: str) -> None:
    container_name = f"mybots-gate-{uuid.uuid4().hex[:16]}"
    command = [
        "docker",
        "run",
        "-d",
        "--name",
        container_name,
        *docker_network_args(),
        *docker_env,
        "-e",
        "APP_RUN_FOREVER=true",
        image,
        "python",
        "-m",
        "mybots",
    ]
    print("\n== Docker SIGTERM shutdown ==", flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True, capture_output=True)
    try:
        ready = False
        for _ in range(30):
            logs = subprocess.run(
                ["docker", "logs", container_name], capture_output=True, text=True, check=True
            )
            if "runtime_ready" in logs.stdout:
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RuntimeError("Docker runtime did not become ready before SIGTERM check")
        subprocess.run(
            ["docker", "stop", "-t", "180", container_name], check=True, capture_output=True
        )
        logs = subprocess.run(
            ["docker", "logs", container_name], capture_output=True, text=True, check=True
        )
        if "runtime_closed" not in logs.stdout:
            raise RuntimeError("Docker runtime did not close cleanly on SIGTERM")
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)


def offline_tests(env: dict[str, str], settings: PostgresSettings, name: str) -> None:
    """Run on the CI Python version when the host uses another interpreter."""
    if sys.version_info[:2] == (3, 12) and os.name != "nt":
        run(
            "Mandatory offline tests",
            [sys.executable, "-m", "pytest", "-q", "-m", "not live"],
            env=env,
        )
        run(
            "Local performance benchmark",
            [sys.executable, "-m", "scripts.benchmark_gate"],
            env=env,
        )
        return

    image = "mybots:release-gate"
    container_env = env.copy()
    container_env["POSTGRES_HOST"] = "postgres"
    container_env["POSTGRES_PORT"] = "5432"
    container_env["MYBOTS_TEST_DATABASE_URL"] = (
        f"postgresql+asyncpg://{quote(settings.user)}:"
        f"{quote(settings.password.get_secret_value())}@postgres:5432/{name}"
    )
    with tempfile.TemporaryDirectory(prefix="mybots-offline-source-") as directory:
        snapshot = Path(directory)
        archive = snapshot / "source.zip"
        checkout = snapshot / "checkout"
        create_source_archive(archive)
        with zipfile.ZipFile(archive) as handle:
            handle.extractall(checkout)
        run(
            "Mandatory offline tests on target Python 3.12",
            [
                "docker",
                "run",
                "--rm",
                "--network",
                os.getenv("MYBOTS_TEST_DOCKER_NETWORK", "mybots-test_default"),
                "-u",
                "root",
                "--mount",
                f"type=bind,source={checkout},target=/app",
                "-w",
                "/app",
                "-e",
                "POSTGRES_USER",
                "-e",
                "POSTGRES_PASSWORD",
                "-e",
                "POSTGRES_HOST",
                "-e",
                "POSTGRES_PORT",
                "-e",
                "POSTGRES_DB",
                "-e",
                "MYBOTS_TEST_DATABASE_URL",
                "-e",
                "TELEGRAM_BOT_TOKEN=",
                "-e",
                "APP_ENV=test",
                image,
                "bash",
                "-lc",
                "pip install -q -e '.[dev]' && python -m pytest -q -m 'not live' --disable-warnings && python -m scripts.benchmark_gate",
            ],
            env=container_env,
        )
    # The production image intentionally excludes Git. Exercise the two
    # repository hygiene tests with the host Git instead of accepting skips.
    run(
        "Repository hygiene with Git",
        [sys.executable, "-m", "pytest", "-q", "tests/test_repo_hygiene.py"],
        env=env,
    )
    return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--telegram-live", action="store_true")
    args = parser.parse_args()
    if args.telegram_live and not args.live:
        parser.error("--telegram-live requires --live")

    run("yt-dlp version", [sys.executable, "-m", "yt_dlp", "--version"])
    for binary in ("ffmpeg", "ffprobe", "git"):
        run(f"{binary} prerequisite", [binary, "-version" if binary != "git" else "--version"])
    if not args.fast:
        run("Docker prerequisite", ["docker", "version", "--format", "{{.Server.Version}}"])
        run(
            "Docker build",
            ["docker", "build", "-t", "mybots:release-gate", "-f", "Dockerfile", "."],
        )

    settings = PostgresSettings()
    database_name: str | None = None
    try:
        if args.fast:
            env = os.environ.copy()
            run(
                "Fast unit tests",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-m",
                    "not live",
                    "--ignore=tests/integration",
                    "--ignore=tests/e2e",
                    "--ignore=tests/live",
                ],
                env=env,
            )
        else:
            database_name = f"mybots_gate_{uuid.uuid4().hex[:16]}"
            host, port = gate_database_action(settings, database_name, create=True)
            env = gate_environment(settings, database_name, host, port)
            print(f"Created disposable PostgreSQL database {database_name}", flush=True)
            run_migration("head", env, database_name, port, "Migrations fresh to HEAD")
            gate_verify_migration(settings, database_name, host, port, populated=False)
            migration_rehearsals(settings)
            docker_smoke(env, database_name, port, image_built=True)
            offline_tests(env, settings, database_name)
        check_hygiene()
        check_source_archive()
        run(
            "Ruff",
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "src",
                "tests",
                "migrations",
                "scripts/release_gate.py",
                "scripts/benchmark_gate.py",
            ],
        )
        run(
            "Ruff format",
            [
                sys.executable,
                "-m",
                "ruff",
                "format",
                "--check",
                "src",
                "tests",
                "migrations",
                "scripts/release_gate.py",
                "scripts/benchmark_gate.py",
            ],
        )
        run("Pyright strict", [sys.executable, "-m", "pyright"])
        run("Git whitespace", ["git", "diff", "--check"])
        if args.live:
            if not os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL"):
                raise RuntimeError("Live YouTube URL is required")
            run(
                "Live source tests",
                [sys.executable, "-m", "pytest", "-q", "-m", "live", "tests/live"],
                env=env,
            )
        print("\nMyBots release gate passed.", flush=True)
        return 0
    finally:
        if database_name is not None:
            gate_database_action(settings, database_name, create=False)
            print(f"Removed disposable PostgreSQL database {database_name}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
