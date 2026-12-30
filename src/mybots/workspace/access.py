"""One access decision for a trusted Telegram identity or an authenticated web session."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.config import AppSettings
from mybots.workspace.contracts import Policy, Preferences, Problem, Viewer

ADMIN = """EXISTS (SELECT 1 FROM core.user_roles ur JOIN core.roles r ON r.id=ur.role_id
                   WHERE ur.user_id=u.id AND r.code='admin'
                   AND (ur.expires_at IS NULL OR ur.expires_at>now()))"""
NAME = "COALESCE(NULLIF(btrim(concat_ws(' ',t.first_name,t.last_name)),''),u.display_name,t.username,'Пользователь')"


@dataclass(frozen=True, slots=True)
class Actor:
    id: UUID
    telegram_id: int
    name: str
    username: str | None
    admin: bool
    owner: bool
    approved: bool
    preferences: Preferences
    policy: Policy
    vault: bool
    unlocked: bool
    session_id: UUID | None

    @property
    def available(self) -> bool:
        return self.approved or self.admin or not self.policy.approval_required

    def check(self) -> None:
        if not self.available:
            raise Problem("Заявка на вход отправлена. Дождитесь одобрения.", 403, "pending")

    def manage(self, *, owner: bool = False) -> None:
        if not self.admin or (owner and not self.owner):
            raise Problem("Недостаточно прав.", 403, "denied")

    def open_safe(self) -> None:
        if not self.unlocked:
            raise Problem("Откройте сейф с помощью PIN.", 403, "locked")

    def viewer(self, settings: AppSettings, bot: str) -> Viewer:
        return Viewer(
            id=self.id,
            telegram_id=self.telegram_id,
            name=self.name,
            username=self.username,
            admin=self.admin,
            owner=self.owner,
            approved=self.approved,
            available=self.available,
            maintenance=self.policy.maintenance,
            vault=self.vault,
            unlocked=self.unlocked,
            preferences=self.preferences,
            bot=bot,
            max_links=settings.downloads.max_items_per_request,
            upload_limit=settings.webapp.upload_max_bytes,
            quota=settings.webapp.user_quota_bytes,
        )


async def actor_for(
    session: AsyncSession, user_id: UUID, owner_id: int | None, session_id: UUID | None = None
) -> Actor:
    row = (
        (
            await session.execute(
                text(f"""
        SELECT t.telegram_user_id,t.username,{NAME} AS name,{ADMIN} AS admin,
            s.interface,s.send_as_document_by_default,m.approved, p.maintenance,p.approval_required,
            p.audio_archive,p.log_level, v.user_id IS NOT NULL AS vault,
            COALESCE(v.user_id IS NOT NULL AND w.vault_until>clock_timestamp(),false) AS unlocked
        FROM core.users u JOIN core.telegram_identities t ON t.user_id=u.id
        JOIN core.user_settings s ON s.user_id=u.id CROSS JOIN core.bot_policy p
        LEFT JOIN core.members m ON m.user_id=u.id
        LEFT JOIN auth.vaults v ON v.user_id=u.id
        LEFT JOIN auth.webapp_sessions w ON w.id=:sid AND w.user_id=u.id AND w.revoked_at IS NULL
            AND w.expires_at>now()
        WHERE u.id=:uid AND u.status='active' AND NOT t.is_bot
    """),
                {"uid": user_id, "sid": session_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise Problem("Доступ к боту закрыт.", 403, "blocked")
    owner = row["telegram_user_id"] == owner_id
    admin = owner or bool(row["admin"])
    if row["approved"] is None or (admin and not row["approved"]):
        # Free entry remains independent of an invitation. Switching on approval
        # does not silently promote every previous visitor.
        await session.execute(
            text("""
            INSERT INTO core.members(user_id,approved,requested_at,approved_at)
            VALUES(:uid,:admin,now(),CASE WHEN :admin THEN now() END)
            ON CONFLICT(user_id) DO UPDATE SET approved=true,approved_at=now()
            WHERE excluded.approved AND NOT core.members.approved
        """),
            {"uid": user_id, "admin": admin},
        )
    return Actor(
        id=user_id,
        telegram_id=row["telegram_user_id"],
        name=row["name"],
        username=row["username"],
        admin=admin,
        owner=owner,
        approved=admin or bool(row["approved"]),
        preferences=Preferences.model_validate(
            {**row["interface"], "as_file": row["send_as_document_by_default"]}
        ),
        policy=Policy.model_validate({key: row[key] for key in Policy.model_fields}),
        vault=row["vault"],
        unlocked=row["unlocked"],
        session_id=session_id,
    )


async def preferences(session: AsyncSession, actor: Actor, prefs: Preferences) -> Preferences:
    actor.check()
    await session.execute(
        text("""
       UPDATE core.user_settings SET interface=CAST(:prefs AS jsonb),
       send_as_document_by_default=:document,updated_at=now() WHERE user_id=:uid
    """),
        {
            "prefs": prefs.model_dump_json(exclude={"as_file"}),
            "document": prefs.as_file,
            "uid": actor.id,
        },
    )
    return prefs


async def audit(
    session: AsyncSession, actor_id: UUID, event: str, target: UUID | None = None
) -> None:
    await session.execute(
        text("""
        INSERT INTO core.audit_events(id,actor_user_id,event_type,entity_type,entity_id)
        VALUES(gen_random_uuid(),:actor,:action,'workspace',:target)
    """),
        {"actor": actor_id, "action": event, "target": target},
    )


async def user_lock(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:uid AS text),23))"),
        {"uid": str(user_id)},
    )
