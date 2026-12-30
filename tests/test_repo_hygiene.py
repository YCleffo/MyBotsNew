"""Repository hygiene and developer tooling safety tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from mybots.modules.api.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_frontend_contract_matches_backend() -> None:
    snapshot = (REPO_ROOT / "frontend/openapi.json").read_text(encoding="utf-8")
    assert json.loads(snapshot) == create_app().openapi()


def test_compose_forwards_configured_limits() -> None:
    compose = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        key, _, default = line.partition("=")
        if (
            key.startswith(("JOBS_", "SOURCE_AUTH_", "TELEGRAM_MAX_"))
            and key != "SOURCE_AUTH_COOKIE_ROOT"
        ):
            assert f"{key}: ${{{key}:-{default}}}" in compose


def test_gitignore_has_zip_rule() -> None:
    gitignore_path = REPO_ROOT / ".gitignore"
    assert gitignore_path.is_file(), ".gitignore must exist"
    content = gitignore_path.read_text(encoding="utf-8")
    lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "*.zip" in lines, ".gitignore must contain '*.zip'"


def test_env_example_not_ignored() -> None:
    gitignore_path = REPO_ROOT / ".gitignore"
    content = gitignore_path.read_text(encoding="utf-8")
    assert "!.env.example" in content, ".gitignore must explicitly preserve '!.env.example'"


def test_dockerignore_ignores_sensitive_and_generated() -> None:
    dockerignore_path = REPO_ROOT / ".dockerignore"
    assert dockerignore_path.is_file(), ".dockerignore must exist"
    content = dockerignore_path.read_text(encoding="utf-8")
    lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert any(".env" in line for line in lines), ".dockerignore must ignore .env"
    assert any(".venv" in line for line in lines), ".dockerignore must ignore .venv"
    assert any("pycache" in line for line in lines), ".dockerignore must ignore __pycache__"
    assert any("zip" in line for line in lines), ".dockerignore must ignore *.zip"


def _run_git_ls_files() -> list[str]:
    git_dir = REPO_ROOT / ".git"
    if not git_dir.exists():
        pytest.skip("Not a git checkout with .git metadata")
    try:
        res = subprocess.run(
            ["git", "ls-files"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        return [f.strip().replace("\\", "/") for f in res.stdout.splitlines() if f.strip()]
    except (subprocess.SubprocessError, FileNotFoundError) as exc:
        pytest.skip(f"Git executable unavailable or failed: {exc}")


def test_no_tracked_forbidden_artifacts() -> None:
    files = _run_git_ls_files()
    forbidden_exact = {".env"}
    forbidden_prefixes = (
        ".venv/",
        ".pytest_cache/",
        ".ruff_cache/",
        ".pyright/",
        "runtime/",
        "data/",
        "logs/",
        "storage/",
        "tmp/",
    )
    forbidden_suffixes = (".zip", ".7z", ".rar", ".tar.gz", ".tgz", ".pyc", ".pyo")

    violations: list[str] = []
    for f in files:
        if f in forbidden_exact:
            violations.append(f)
        if any(f.startswith(p) for p in forbidden_prefixes):
            violations.append(f)
        if any(f.endswith(s) for s in forbidden_suffixes):
            violations.append(f)
        if "__pycache__/" in f or ".egg-info/" in f:
            violations.append(f)

    assert not violations, f"Forbidden files tracked in git: {violations}"


def test_starter_manifest_not_tracked() -> None:
    files = _run_git_ls_files()
    assert "STARTER_MANIFEST.txt" not in files, "STARTER_MANIFEST.txt must not be tracked in git"
