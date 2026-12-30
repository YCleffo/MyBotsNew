"""One library, access policy and durable requests for Telegram and the Mini App."""

from alembic import op

revision = "0021_miniapp"
down_revision = "0020_public_sources"
branch_labels = None
depends_on = None

_DDL = (
    """CREATE TABLE core.bot_policy (
        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
        maintenance boolean NOT NULL DEFAULT false,
        approval_required boolean NOT NULL DEFAULT false,
        audio_archive boolean NOT NULL DEFAULT true,
        log_level smallint NOT NULL DEFAULT 2 CHECK (log_level BETWEEN 0 AND 3),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "INSERT INTO core.bot_policy DEFAULT VALUES",
    """INSERT INTO core.user_roles(user_id,role_id)
       SELECT u.id,r.id FROM core.users u CROSS JOIN core.roles r WHERE r.code='user'
       ON CONFLICT DO NOTHING""",
    """CREATE TABLE core.members (
        user_id uuid PRIMARY KEY REFERENCES core.users ON DELETE CASCADE,
        approved boolean NOT NULL DEFAULT false,
        requested_at timestamptz, approved_at timestamptz,
        approved_by uuid REFERENCES core.users ON DELETE SET NULL
    )""",
    """INSERT INTO core.members(user_id,approved,approved_at)
       SELECT id,true,now() FROM core.users WHERE status='active'""",
    """ALTER TABLE core.user_settings ADD COLUMN interface jsonb NOT NULL DEFAULT '{}'::jsonb""",
    """CREATE TABLE auth.links (
        id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        digest char(64) NOT NULL UNIQUE,
        purpose text NOT NULL CHECK (purpose IN ('browser','invite','recovery')),
        expires_at timestamptz NOT NULL, consumed_at timestamptz,
        consumed_by uuid REFERENCES core.users ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX ix_auth_links_owner ON auth.links(owner_id, purpose, expires_at)",
    """CREATE TABLE auth.vaults (
        user_id uuid PRIMARY KEY REFERENCES core.users ON DELETE CASCADE,
        pin_hash text NOT NULL, attempts smallint NOT NULL DEFAULT 0,
        locked_until timestamptz, recovery_sent_at timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE auth.webapp_sessions ADD COLUMN vault_until timestamptz",
    """CREATE TABLE gallery.lists (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        kind text NOT NULL CHECK (kind IN ('folder','playlist')),
        title varchar(100) NOT NULL CHECK (length(btrim(title)) > 0),
        parent_id uuid, cover_id uuid REFERENCES media.assets ON DELETE SET NULL,
        description varchar(600) NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(user_id, id),
        FOREIGN KEY (user_id,parent_id) REFERENCES gallery.lists(user_id,id) ON DELETE RESTRICT
    )""",
    "CREATE INDEX ix_gallery_lists_parent ON gallery.lists(user_id,kind,parent_id)",
    "DROP INDEX gallery.uq_gallery_entries_user_media",
    """ALTER TABLE gallery.entries
        ADD COLUMN asset_id uuid REFERENCES media.assets ON DELETE CASCADE,
        ADD COLUMN folder_id uuid,
        ADD COLUMN is_private boolean NOT NULL DEFAULT false,
        ADD COLUMN album_id uuid,
        ADD COLUMN position integer NOT NULL DEFAULT 1,
        ADD COLUMN original_name varchar(255),
        ADD COLUMN origin text NOT NULL DEFAULT 'telegram',
        ADD COLUMN resume_ms bigint NOT NULL DEFAULT 0 CHECK (resume_ms>=0),
        ADD COLUMN last_played_at timestamptz,
        ADD CONSTRAINT uq_gallery_file UNIQUE(user_id,asset_id),
        ADD FOREIGN KEY(user_id,folder_id) REFERENCES gallery.lists(user_id,id) ON DELETE RESTRICT""",
    "CREATE UNIQUE INDEX uq_gallery_entries_unspecified ON gallery.entries(user_id,media_item_id) WHERE asset_id IS NULL",
    "CREATE INDEX ix_gallery_browse ON gallery.entries(user_id,is_private,folder_id,saved_at DESC) WHERE deleted_at IS NULL",
    "CREATE INDEX ix_gallery_albums ON gallery.entries(user_id,album_id,position)",
    """CREATE TABLE gallery.playlist_items (
        user_id uuid NOT NULL, list_id uuid NOT NULL, asset_id uuid NOT NULL, position integer NOT NULL,
        PRIMARY KEY(list_id,asset_id),
        FOREIGN KEY (user_id,list_id) REFERENCES gallery.lists(user_id,id) ON DELETE CASCADE,
        FOREIGN KEY (user_id,asset_id) REFERENCES gallery.entries(user_id,asset_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE gallery.queries (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        kind text NOT NULL CHECK (kind IN ('recent','filter')),
        name varchar(150) NOT NULL, filters jsonb NOT NULL DEFAULT '{}',
        updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(user_id,kind,name)
    )""",
    """CREATE TABLE gallery.shares (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        name varchar(120) NOT NULL, password_hash text, expires_at timestamptz NOT NULL,
        allow_download boolean NOT NULL DEFAULT false,
        max_views integer CHECK (max_views>0), views integer NOT NULL DEFAULT 0,
        disabled_at timestamptz, revision integer NOT NULL DEFAULT 1,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(user_id,id)
    )""",
    """CREATE TABLE gallery.share_items (
        user_id uuid NOT NULL, share_id uuid NOT NULL, asset_id uuid NOT NULL, position integer NOT NULL,
        PRIMARY KEY(share_id,asset_id),
        FOREIGN KEY (user_id,share_id) REFERENCES gallery.shares(user_id,id) ON DELETE CASCADE,
        FOREIGN KEY (user_id,asset_id) REFERENCES gallery.entries(user_id,asset_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE gallery.uploads (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        name varchar(255) NOT NULL, size_bytes bigint NOT NULL CHECK (size_bytes>0),
        received bigint NOT NULL DEFAULT 0 CHECK(received>=0 AND received<=size_bytes),
        folder_id uuid, created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL, asset_id uuid REFERENCES media.assets ON DELETE CASCADE,
        FOREIGN KEY(user_id,folder_id) REFERENCES gallery.lists(user_id,id) ON DELETE RESTRICT
    )""",
    "CREATE INDEX ix_uploads_expiry ON gallery.uploads(expires_at)",
    """CREATE TABLE gallery.bookmarks (
        id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES core.users ON DELETE CASCADE,
        source_key text NOT NULL, url text NOT NULL, title varchar(240) NOT NULL,
        saved_at timestamptz NOT NULL DEFAULT now(), UNIQUE(user_id,url)
    )""",
    """CREATE TABLE downloads.deferred (
        request_id uuid PRIMARY KEY REFERENCES downloads.requests ON DELETE CASCADE,
        deferred_at timestamptz NOT NULL DEFAULT now()
    )""",
    """INSERT INTO sources.sources(id,key,title,adapter_key,sort_order,enabled,capabilities)
        SELECT gen_random_uuid(),k,t,k,n,true,jsonb_build_object('links_only',true)
        FROM (VALUES ('spotify','Spotify',151),('yandex_music','Яндекс Музыка',152),
                     ('soundcloud','SoundCloud',153)) AS p(k,t,n)
        WHERE NOT EXISTS(SELECT 1 FROM sources.sources s WHERE s.key=p.k OR s.adapter_key=p.k)""",
    """CREATE VIEW gallery.receipts AS
       SELECT d.user_id, d.id AS album_id, di.asset_id, a.media_item_id,
              di.position, COALESCE(di.sent_at,d.created_at) AS saved_at
       FROM delivery.deliveries d
       JOIN delivery.delivery_items di ON di.delivery_id=d.id AND di.status='sent'
       JOIN media.assets a ON a.id=di.asset_id AND a.state='available'
       JOIN media.media_items m ON m.id=a.media_item_id
       JOIN core.telegram_identities t ON t.user_id=d.user_id AND t.telegram_user_id=d.telegram_chat_id
       WHERE d.status='sent' AND d.target_kind='telegram' AND d.kind IS DISTINCT FROM 'video_note'
         AND d.download_request_id IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM downloads.request_items q
             WHERE q.request_id=d.download_request_id AND q.source_id=m.source_id
             AND q.options->>'operator_auth'='true')""",
    """INSERT INTO gallery.entries(id,user_id,media_item_id,asset_id,album_id,position,saved_at)
        SELECT gen_random_uuid(),user_id,media_item_id,asset_id,album_id,position,saved_at
        FROM gallery.receipts ORDER BY saved_at DESC ON CONFLICT(user_id,asset_id) DO NOTHING""",
    """CREATE VIEW gallery.library AS
       SELECT e.id AS entry_id,e.user_id,e.asset_id,e.folder_id,e.is_private,e.is_favorite,
              e.title_override, e.tags,e.origin,e.original_name,e.album_id,e.position,e.saved_at,
              e.deleted_at,e.resume_ms,e.last_played_at,
              a.media_item_id,a.storage_key,a.media_kind,a.mime_type,a.size_bytes,a.width,a.height,
              a.duration_ms,a.audio_codec,a.video_codec,a.filename,a.sha256,
              COALESCE(s.adapter_key,'upload') AS source_key,COALESCE(s.title,'Мои файлы') AS source_title,
              COALESCE(e.title_override,NULLIF(m.title,''),e.original_name,s.title,'Файл') AS title,
              m.author_name,m.description,m.canonical_url
       FROM gallery.entries e
       JOIN media.assets a ON a.id=e.asset_id AND a.media_item_id=e.media_item_id AND a.state='available'
       JOIN media.media_items m ON m.id=e.media_item_id
       LEFT JOIN sources.sources s ON s.id=m.source_id
       WHERE e.origin<>'telegram' OR EXISTS (SELECT 1 FROM gallery.receipts r WHERE r.user_id=e.user_id
           AND r.album_id=e.album_id AND r.asset_id=e.asset_id)""",
)


def upgrade() -> None:
    for statement in _DDL:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("Restore the matching database and image to preserve files and permissions.")
