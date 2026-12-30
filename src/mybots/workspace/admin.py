"""Operational controls shared by the private chat and the administration screen."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.service import JobService
from mybots.logging import set_event_level
from mybots.sources.access.pool import CookieProfileRegistry
from mybots.workspace.access import ADMIN, NAME, Actor, audit, user_lock
from mybots.workspace.contracts import (
    AccessChange,
    Audit,
    ChangePolicy,
    Health,
    Overview,
    People,
    Person,
    Policy,
    Problem,
    Result,
)


async def read_policy(db: AsyncSession, *, lock: bool = False) -> Policy:
    sql = "SELECT maintenance,approval_required,audio_archive,log_level FROM core.bot_policy"
    return Policy.model_validate(
        (await db.execute(text(sql + (" FOR SHARE" if lock else "")))).mappings().one()
    )


async def set_policy(db: AsyncSession, actor: Actor, change: ChangePolicy) -> Policy:
    actor.manage(owner=True)
    params = change.model_dump()
    if not change.model_dump(exclude_none=True):
        raise Problem("Выберите настройку.")
    policy = Policy.model_validate(
        (
            await db.execute(
                text("""
        UPDATE core.bot_policy SET maintenance=COALESCE(:maintenance,maintenance),
            approval_required=COALESCE(:approval_required,approval_required),
            audio_archive=COALESCE(:audio_archive,audio_archive),
            log_level=COALESCE(:log_level,log_level),updated_at=now()
        RETURNING maintenance,approval_required,audio_archive,log_level
    """),
                params,
            )
        )
        .mappings()
        .one()
    )
    if change.maintenance is False:
        await db.execute(
            text("""
            WITH resumed AS (DELETE FROM downloads.deferred RETURNING request_id)
            UPDATE jobs.jobs SET available_at=now(),updated_at=now() WHERE status='pending'
                AND request_id IN (SELECT request_id FROM resumed) AND available_at='infinity'
        """)
        )
    for name, value in change.model_dump(exclude_none=True).items():
        await audit(db, actor.id, f"policy.{name}.{str(value).lower()}")
    set_event_level(policy.log_level)
    return policy


async def people(
    db: AsyncSession,
    actor: Actor,
    owner_id: int | None,
    q: str = "",
    offset: int = 0,
    pending: bool = False,
    uid: UUID | None = None,
    limit: int = 30,
) -> People:
    actor.manage()
    rows = (
        (
            await db.execute(
                text(f"""
        WITH members AS (
            SELECT u.id,t.telegram_user_id AS telegram_id,{NAME} AS name,t.username,u.status,
                {ADMIN} AS role_admin,COALESCE(t.telegram_user_id=:owner,false) AS owner,
                COALESCE(m.approved,false) AS allowed,m.requested_at,
                greatest(t.last_seen_at,(SELECT max(last_seen_at) FROM auth.webapp_sessions WHERE user_id=u.id)) AS last_seen
            FROM core.users u JOIN core.telegram_identities t ON t.user_id=u.id
            LEFT JOIN core.members m ON m.user_id=u.id
            WHERE (CAST(:uid AS uuid) IS NULL OR u.id=:uid)
                AND (strpos(lower(concat_ws(' ',{NAME},t.username,CAST(t.telegram_user_id AS text),CAST(u.id AS text))),lower(:q))>0)
        ), page AS (
            SELECT *, count(*) OVER() AS total FROM members
            WHERE NOT :pending OR (NOT allowed AND NOT role_admin AND NOT owner AND status='active')
            ORDER BY last_seen DESC,id OFFSET :offset LIMIT :limit
        )
        SELECT p.id,p.telegram_id,p.name,p.username,p.status,p.role_admin OR p.owner AS admin,
            p.owner,p.allowed OR p.role_admin OR p.owner AS approved,p.requested_at,p.last_seen,
            (SELECT count(*) FROM downloads.requests WHERE user_id=p.id) AS downloads,
            f.files,f.size,p.total
        FROM page p CROSS JOIN LATERAL (
            SELECT count(*) AS files,coalesce(sum(size_bytes),0) AS size
            FROM gallery.library WHERE user_id=p.id AND deleted_at IS NULL
        ) f ORDER BY last_seen DESC,p.id
    """),
                {
                    "owner": owner_id,
                    "q": q.strip().lstrip("@")[:120],
                    "offset": offset,
                    "limit": limit,
                    "uid": uid,
                    "pending": pending,
                },
            )
        )
        .mappings()
        .all()
    )
    return People(
        users=[
            Person.model_validate({k: v for k, v in row.items() if k != "total"}) for row in rows
        ],
        total=rows[0]["total"] if rows else 0,
    )


async def change_access(
    db: AsyncSession,
    actor: Actor,
    owner_id: int | None,
    target: UUID,
    change: AccessChange,
    downloads: DownloadRequestService,
    jobs: JobService,
) -> Result:
    op = change.action
    actor.manage(owner=op in ("promote", "demote", "remove"))
    if actor.id == target:
        raise Problem("Собственные права изменить нельзя.")
    await user_lock(db, target)
    users = await people(db, actor, owner_id, uid=target)
    if not users.users:
        raise Problem("Пользователь не найден.", 404)
    person = users.users[0]
    if person.owner or (person.admin and not actor.owner):
        raise Problem("Нет доступа к управлению этой учётной записью.", 403)
    params = {"target": target, "actor": actor.id}
    roles = AccessRepositoryImpl()
    if op in ("promote", "approve") and person.status != "active":
        raise Problem("Сначала восстановите доступ.")
    if op in ("promote", "approve", "restore"):
        await db.execute(
            text("""
            INSERT INTO core.members(user_id,approved,approved_at,approved_by)
            VALUES(:target,true,now(),:actor) ON CONFLICT (user_id) DO UPDATE
            SET approved=true,approved_by=:actor,approved_at=now()
        """),
            params,
        )
    if op == "promote":
        await roles.assign_role(db, target, "admin", granted_by_user_id=actor.id)
    if op in ("demote", "remove", "block"):
        await roles.remove_role(db, target, "admin")
        await db.execute(
            text(
                "UPDATE auth.links SET consumed_at=now() WHERE owner_id=:target AND consumed_at IS NULL"
            ),
            params,
        )
    if op == "restore":
        await db.execute(
            text(
                "UPDATE core.users SET status='active',updated_at=now(),deleted_at=NULL WHERE id=:target"
            ),
            params,
        )
    if op in ("block", "remove"):
        await db.execute(
            text("""UPDATE core.users SET status=CASE WHEN :remove THEN 'deleted' ELSE 'blocked' END::core.core_user_status,
                    updated_at=now(), deleted_at=CASE WHEN :remove THEN now() END WHERE id=:target"""),
            {**params, "remove": op == "remove"},
        )
        await db.execute(
            text("UPDATE core.members SET approved=false,approved_at=NULL WHERE user_id=:target"),
            params,
        )
        await db.execute(
            text(
                "UPDATE auth.webapp_sessions SET revoked_at=now() WHERE user_id=:target AND revoked_at IS NULL"
            ),
            params,
        )
        await db.execute(
            text(
                "UPDATE gallery.shares SET disabled_at=now(),revision=revision+1 WHERE user_id=:target AND disabled_at IS NULL"
            ),
            params,
        )
        for rid in (
            await db.scalars(
                text("""SELECT id FROM downloads.requests
            WHERE user_id=:target AND status IN ('received','queued','running')"""),
                params,
            )
        ).all():
            await downloads.cancel_request(db, rid)
        await db.execute(
            text(
                "DELETE FROM downloads.deferred WHERE request_id IN (SELECT id FROM downloads.requests WHERE user_id=:target)"
            ),
            params,
        )
        for jid in (
            await db.scalars(
                text("""SELECT id FROM jobs.jobs WHERE owner_user_id=:target
            AND status IN ('pending','leased','running','retry_wait')"""),
                params,
            )
        ).all():
            await jobs.cancel_job(db, jid)
        await db.execute(
            text("""UPDATE delivery.deliveries SET status='cancelled',updated_at=now()
                       WHERE user_id=:target AND status IN ('pending','queued')"""),
            params,
        )
    await audit(db, actor.id, f"member.{op}", target)
    return Result(
        message={
            "block": "Доступ закрыт",
            "restore": "Доступ восстановлен",
            "approve": "Вход разрешён",
            "remove": "Учётная запись отключена. Данные сохранены",
            "promote": "Администратор назначен",
            "demote": "Права администратора сняты",
        }[op]
    )


async def profile_health(
    db: AsyncSession, actor: Actor, registry: CookieProfileRegistry | None
) -> list[Health]:
    actor.manage()
    results: list[Health] = []
    for key in ("instagram", "youtube"):
        profiles = await registry.scan_source(key) if registry else []
        states = {
            row.profile_key: row
            for row in await db.execute(
                text("""
            SELECT profile_key,state,cooldown_until>now() AS paused FROM sources.auth_profiles
            WHERE source_key=:key"""),
                {"key": key},
            )
        }
        values = Health(
            source=key, count=len(profiles), usable=0, cooldown=0, quarantined=0, invalid=0
        )
        for profile in profiles:
            health = states.get(profile.profile_id)
            if health and health.state == "quarantined":
                values.quarantined += 1
            elif health and health.state == "invalid":
                values.invalid += 1
            elif health and health.paused:
                values.cooldown += 1
            else:
                values.usable += 1
        results.append(values)
    return results


async def overview(
    db: AsyncSession, actor: Actor, registry: CookieProfileRegistry | None
) -> Overview:
    actor.manage()
    row = (
        (
            await db.execute(
                text("""
        SELECT count(*) AS users,count(*) FILTER(WHERE u.status='active') AS active,
               count(*) FILTER(WHERE u.status='active' AND NOT m.approved AND p.approval_required) AS pending,
               (SELECT count(*) FROM gallery.library WHERE deleted_at IS NULL) AS files,
               (SELECT coalesce(sum(size_bytes),0) FROM gallery.library WHERE deleted_at IS NULL) AS size,
               (SELECT max(received_at) FROM telegram.updates) AS last_received,
               (SELECT max(sent_at) FROM delivery.deliveries) AS last_sent,
               (SELECT count(*) FROM downloads.deferred) AS deferred
        FROM core.users u CROSS JOIN core.bot_policy p LEFT JOIN core.members m ON m.user_id=u.id
    """)
            )
        )
        .mappings()
        .one()
    )
    events = (
        await db.execute(
            text("""
        SELECT a.created_at AS at, a.event_type AS action, u.display_name AS name
        FROM core.audit_events a LEFT JOIN core.users u ON u.id=a.actor_user_id
        WHERE a.entity_type='workspace' ORDER BY a.created_at DESC LIMIT 25
    """)
        )
    ).mappings()
    jobs = {
        r[0]: r[1]
        for r in await db.execute(
            text("""
        SELECT status,count(*) FROM jobs.jobs
        WHERE created_at>=now()-interval '24 hours' OR status IN ('running','pending','leased','retry_wait') GROUP BY status
    """)
        )
    }
    return Overview(
        **dict(row),
        policy=actor.policy,
        jobs=jobs,
        inbox={
            r[0]: r[1]
            for r in await db.execute(
                text("""SELECT status,count(*) FROM telegram.updates
            WHERE received_at>=now()-interval '24 hours' OR status!='processed' GROUP BY status""")
            )
        },
        outbox={
            r[0]: r[1]
            for r in await db.execute(
                text("""SELECT status,count(*) FROM delivery.deliveries
            WHERE created_at>=now()-interval '24 hours' OR status IN ('pending','queued','sending') GROUP BY status""")
            )
        },
        profiles=await profile_health(db, actor, registry),
        events=[Audit.model_validate(x) for x in events],
    )
