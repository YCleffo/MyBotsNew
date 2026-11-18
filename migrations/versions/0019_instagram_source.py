"""Register the Instagram adapter before the generic web fallback."""

from alembic import op
from sqlalchemy import text

revision = "0019_instagram_source"
down_revision = "0018_source_access_hardening"
branch_labels = None
depends_on = None

INSTAGRAM_ID = "019c3000-0000-7000-8000-000000000019"


def upgrade() -> None:
    op.get_bind().execute(
        text("""
        INSERT INTO sources.sources
            (id, key, title, adapter_key, enabled, sort_order, capabilities, public_config,
             created_at, updated_at)
        SELECT
            CASE WHEN EXISTS (SELECT 1 FROM sources.sources WHERE id = CAST(:seed_id AS uuid))
                 THEN gen_random_uuid() ELSE CAST(:seed_id AS uuid) END,
            CASE WHEN EXISTS (SELECT 1 FROM sources.sources WHERE key = 'instagram')
                 THEN 'instagram_' || replace(gen_random_uuid()::text, '-', '')
                 ELSE 'instagram' END,
            'Instagram', 'instagram', true, 110,
            jsonb_build_object(
                'content', ARRAY['video', 'image', 'reel', 'carousel', 'story'],
                'actions', ARRAY['auto', 'all', 'video', 'image', 'audio', 'metadata_only'],
                'collections', true
            ),
            '{}'::jsonb, now(), now()
        WHERE NOT EXISTS (SELECT 1 FROM sources.sources WHERE adapter_key = 'instagram')
        ON CONFLICT DO NOTHING
        """),
        {"seed_id": INSTAGRAM_ID},
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM sources.sources WHERE adapter_key = 'instagram') THEN
                RAISE EXCEPTION 'Instagram source seed did not reserve an adapter row';
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        ALTER TABLE delivery.delivery_items ADD COLUMN send_started_at timestamptz;
        """
    )
    op.execute(
        """
        CREATE TABLE sources.access_cooldowns (
            source_key varchar(128) PRIMARY KEY,
            cooldown_until timestamptz NOT NULL
        )
        """
    )


def downgrade() -> None:
    raise RuntimeError("Migration 0019 is forward-only. Restore the matched backup and image.")
