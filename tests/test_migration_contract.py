from pathlib import Path


def test_initial_migration_contains_required_schemas_and_queue_contract() -> None:
    migration = Path("migrations/versions/0001_greenfield.py").read_text(encoding="utf-8")
    for schema in ("core", "sources", "downloads", "media", "jobs", "delivery"):
        assert f"CREATE SCHEMA IF NOT EXISTS {schema}" in migration
    assert "FOR UPDATE" not in migration  # queue claim belongs to repository code, not schema DDL
    assert "uq_jobs_type_idempotency" in migration
    assert "ix_jobs_claim" in migration


def test_runtime_source_does_not_create_schema() -> None:
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in Path("src/mybots").rglob("*.py")
    ).lower()
    assert "create_all(" not in source
    assert "alter table" not in source
    assert "create table" not in source
