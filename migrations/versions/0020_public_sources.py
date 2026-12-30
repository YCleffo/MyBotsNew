"""Register public video adapters without claiming existing operator entries."""

from alembic import op
from sqlalchemy import text

revision = "0020_public_sources"
down_revision = "0019_instagram_source"
branch_labels = None
depends_on = None

# Keep the migration independent of future changes to the live catalog.
_SOURCES = {
    "vk": "VK Видео",
    "tiktok": "TikTok",
    "twitter": "X (Twitter)",
    "rutube": "RUTUBE",
    "vimeo": "Vimeo",
    "twitch": "Twitch",
    "reddit": "Reddit",
    "facebook": "Facebook",
    "dailymotion": "Dailymotion",
    "ok": "Одноклассники",
    "threads": "Threads",
    "pinterest": "Pinterest",
    "bilibili": "Bilibili",
    "likee": "Likee",
}


def upgrade() -> None:
    conn = op.get_bind()
    for order, (key, title) in enumerate(_SOURCES.items(), 120):
        conn.execute(
            text("""
            INSERT INTO sources.sources(id,key,title,adapter_key,sort_order,enabled,capabilities)
            SELECT gen_random_uuid(),
                   CASE WHEN EXISTS(SELECT 1 FROM sources.sources WHERE key=:key)
                        THEN :key || '_' || replace(gen_random_uuid()::text, '-', '')
                        ELSE :key END, :title, :key, :position, true,
                   jsonb_build_object('public_only', true, 'content',
                       CASE WHEN :key = 'threads' THEN ARRAY['video','image','carousel']
                            ELSE ARRAY['video'] END)
            WHERE NOT EXISTS (SELECT 1 FROM sources.sources WHERE adapter_key=:key)
        """),
            {"key": key, "title": title, "position": order},
        )
    op.execute("""
        CREATE UNIQUE INDEX uq_mirror_telegram_binding ON mirror.rules(owner_user_id,source_id)
        WHERE match_config->>'mode'='telegram_copy' AND source_id IS NOT NULL
    """)


def downgrade() -> None:
    raise RuntimeError("Restore the matching backup and image to retain source references.")
