"""Database initialization and default settings bootstrap."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import get_settings
from app.db.models import AppSetting, Base, CandidateProfile
from app.db.session import get_engine, get_session_factory

DEFAULT_APP_SETTINGS: dict[str, Any] = {
    "deepseek_api_key": "",
    "deepseek_primary_model": "deepseek-flash",
    "deepseek_fallback_model": "deepseek-v4-pro",
    "daily_budget_rmb": 10.0,
    "per_task_budget_rmb": 2.0,
    "require_portal_submit_confirm": True,
    "boss_auto_send_resume": False,
    "boss_auto_sync_enabled": False,
    "boss_reply_mode": "draft_only",
    "boss_auto_exchange_wechat": False,
    "boss_auto_schedule_interview": False,
    "boss_max_auto_turns_per_chat": 8,
    "boss_reply_cooldown_seconds": 45,
    "boss_auto_propose_wechat_after_turns": 2,
    "boss_reply_goal": "wechat_or_interview",
    "boss_daily_apply_limit": 30,
    "boss_scan_interval_minutes": 1,
    "portal_scan_interval_minutes": 120,
    "portal_scan_off_peak_only": True,
    "auto_portal_discovery_enabled": False,
    "windows_toast_enabled": True,
    "target_roles": [],
    "target_cities": [],
    "target_industries": [],
    "job_type": "",
    "min_match_score": 60,
}

DEFAULT_PROFILE_FIELDS: list[dict[str, Any]] = [
    {"key": "full_name", "category": "basic", "label": "姓名", "value": "", "is_pii": True, "pii_placeholder": "{{FULL_NAME}}"},
    {"key": "phone", "category": "basic", "label": "手机号", "value": "", "is_pii": True, "pii_placeholder": "{{PHONE}}"},
    {"key": "email", "category": "basic", "label": "邮箱", "value": "", "is_pii": True, "pii_placeholder": "{{EMAIL}}"},
    {"key": "wechat", "category": "basic", "label": "微信号", "value": "", "is_pii": True, "pii_placeholder": "{{WECHAT}}"},
    {"key": "id_card", "category": "basic", "label": "身份证号", "value": "", "is_pii": True, "pii_placeholder": "{{ID_CARD}}"},
    {"key": "home_address", "category": "basic", "label": "家庭住址", "value": "", "is_pii": True, "pii_placeholder": "{{HOME_ADDRESS}}"},
    {"key": "emergency_phone", "category": "basic", "label": "紧急联系人电话", "value": "", "is_pii": True, "pii_placeholder": "{{EMERGENCY_PHONE}}"},
    {"key": "student_id", "category": "education", "label": "学号", "value": "", "is_pii": True, "pii_placeholder": "{{STUDENT_ID}}"},
    {"key": "university", "category": "education", "label": "毕业院校", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "major", "category": "education", "label": "专业", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "degree", "category": "education", "label": "学历", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "gpa", "category": "education", "label": "GPA / 排名", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "graduation_date", "category": "education", "label": "毕业时间", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "expected_salary", "category": "preference", "label": "期望薪资", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "earliest_start_date", "category": "preference", "label": "最快到岗时间", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "preferred_cities", "category": "preference", "label": "期望城市", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "available_interview_slots", "category": "preference", "label": "可面试空闲时段", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "internship_duration", "category": "preference", "label": "可实习时长 / 出勤天数", "value": "", "is_pii": False, "pii_placeholder": None},
    {"key": "reply_style_notes", "category": "preference", "label": "HR 沟通补充说明", "value": "", "is_pii": False, "pii_placeholder": None},
]


async def _apply_sqlite_column_migrations(conn: Any) -> None:
    """Safely add newly introduced columns to existing SQLite tables without data loss."""
    migrations: list[tuple[str, str, str]] = [
        ("job_leads", "skip_reason", "TEXT NOT NULL DEFAULT ''"),
        ("job_leads", "company_size", "VARCHAR(32) NOT NULL DEFAULT ''"),
        ("job_leads", "campaign_id", "VARCHAR(36)"),
        ("job_leads", "account_key", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("job_leads", "delivery_stage", "VARCHAR(32) NOT NULL DEFAULT 'pending_review'"),
        ("job_leads", "evidence_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("job_leads", "match_reason", "TEXT NOT NULL DEFAULT ''"),
        ("job_leads", "attachment_note", "TEXT NOT NULL DEFAULT ''"),
        ("job_leads", "cost_rmb", "FLOAT NOT NULL DEFAULT 0"),
        ("job_leads", "external_chat_id", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("job_leads", "dry_run", "BOOLEAN NOT NULL DEFAULT 0"),
        ("job_leads", "attempt_day", "VARCHAR(10) NOT NULL DEFAULT ''"),
        ("applications", "account_key", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("applications", "external_chat_id", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("apply_campaigns", "authorization_status", "VARCHAR(16) NOT NULL DEFAULT 'none'"),
        ("apply_campaigns", "account_key", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("apply_campaigns", "authorized_day", "VARCHAR(10) NOT NULL DEFAULT ''"),
        ("apply_campaigns", "last_run_day", "VARCHAR(10) NOT NULL DEFAULT ''"),
        ("apply_campaigns", "next_retry_at", "DATETIME"),
        ("apply_campaigns", "grant_json", "TEXT NOT NULL DEFAULT ''"),
        ("apply_campaigns", "dry_run", "BOOLEAN NOT NULL DEFAULT 0"),
        ("apply_campaigns", "revision", "INTEGER NOT NULL DEFAULT 1"),
        ("boss_conversations", "account_key", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("boss_conversations", "last_message_sender", "VARCHAR(16) NOT NULL DEFAULT 'unknown'"),
        ("boss_conversations", "goal_status", "VARCHAR(32) NOT NULL DEFAULT 'active'"),
        ("boss_conversations", "autopilot_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
        ("boss_conversations", "turn_count", "INTEGER NOT NULL DEFAULT 0"),
        ("boss_conversations", "auto_reply_count", "INTEGER NOT NULL DEFAULT 0"),
        ("boss_conversations", "thread_messages_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("boss_conversations", "conversation_summary", "TEXT NOT NULL DEFAULT ''"),
        ("boss_conversations", "next_action", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("boss_conversations", "handoff_reason", "TEXT NOT NULL DEFAULT ''"),
        ("boss_conversations", "hr_wechat", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("boss_conversations", "interview_details_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("boss_conversations", "wechat_exchanged", "BOOLEAN NOT NULL DEFAULT 0"),
        ("boss_conversations", "interview_scheduled", "BOOLEAN NOT NULL DEFAULT 0"),
        ("boss_conversations", "last_auto_reply_at", "DATETIME"),
        ("boss_conversations", "last_replied_msg_hash", "VARCHAR(128)"),
    ]
    for table_name, col_name, col_ddl in migrations:
        res = await conn.execute(text(f"PRAGMA table_info({table_name})"))
        existing_cols = {row[1] for row in res.fetchall()}
        if col_name not in existing_cols:
            await conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))

    await conn.execute(text(
        "UPDATE boss_handpicks SET state=CASE WHEN state='sending' THEN 'uncertain' ELSE 'failed' END,"
        "version=version+1, changed_at=CURRENT_TIMESTAMP, reason=CASE WHEN state='sending' "
        "THEN '运行中断，回执待核实' ELSE '服务重启，未发送' END WHERE state IN ('queued','reviewing','sending')"
    ))
    await conn.execute(text(
        "UPDATE job_leads SET approval_status='failed', delivery_stage='failed', skip_reason='服务重启，未发送' "
        "WHERE approval_status IN ('agent_queued','agent_reviewing') AND id IN (SELECT lead_id FROM boss_handpicks)"
    ))
    # Old running flags are not consent. Only a saved grant can survive restart.
    await conn.execute(text(
        "UPDATE job_leads SET approval_status='discovered', skip_reason='服务重启，单岗任务已取消，未开聊。' "
        "WHERE channel='boss' AND approval_status IN ('agent_queued','agent_reviewing')"
    ))
    await conn.execute(text(
        "UPDATE apply_campaigns SET status='paused', revision=revision+1 "
        "WHERE status='running' AND authorization_status!='active'"
    ))
    await conn.execute(text(
        "UPDATE apply_campaigns SET status='paused', authorization_status='paused', "
        "summary_log='上次发送时中断，请到 BOSS 核对回执。已暂停新增，不会自动补发。', revision=revision+1 "
        "WHERE authorization_status='active' AND id IN ("
        "SELECT campaign_id FROM job_leads WHERE channel='boss' AND approval_status='applying' AND dry_run=0 "
        "AND id NOT IN (SELECT lead_id FROM boss_dispatches WHERE kind='greeting'))"
    ))
    await conn.execute(text(
        "UPDATE job_leads SET delivery_stage='uncertain', approval_status='failed', "
        "skip_reason='上次运行中断，发送结果待人工核实，禁止自动重试' "
        "WHERE channel='boss' AND approval_status='applying' AND dry_run=0"
    ))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS one_boss_owner ON apply_campaigns ((1)) "
        "WHERE authorization_status IN ('active','paused') OR status='running'"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS boss_quota_lookup ON applications (account_key,channel,applied_at)"
    ))
    # Neither a legacy auto toggle nor a pre-upgrade task can grant inbox access.
    await conn.execute(text(
        "UPDATE app_settings SET value_json = CASE WHEN key='boss_reply_mode' THEN '\"draft_only\"' ELSE 'false' END "
        "WHERE key IN ('boss_auto_sync_enabled','boss_reply_mode','boss_auto_send_resume',"
        "'boss_auto_exchange_wechat','boss_auto_schedule_interview') AND NOT EXISTS "
        "(SELECT 1 FROM apply_campaigns WHERE authorization_status IN ('active','paused') AND grant_json!='')"
    ))

    # Safe idempotent metadata hygiene for legacy BossConversation rows (preserves all user content)
    bc_cols = {
        row[1]
        for row in (await conn.execute(text("PRAGMA table_info(boss_conversations)"))).fetchall()
    }
    if {"status_enum", "goal_status", "last_message_sender", "last_message_preview", "needs_attention", "resume_sent"}.issubset(bc_cols):
        await conn.execute(
            text(
                "UPDATE boss_conversations SET goal_status = 'closed_rejected', needs_attention = 0 "
                "WHERE account_key = '' AND status_enum = 'rejected' AND goal_status = 'active'"
            )
        )
        await conn.execute(
            text(
                "UPDATE boss_conversations "
                "SET last_message_sender = 'me', "
                "    status_enum = CASE WHEN last_message_preview LIKE '[已读]%' THEN 'read' ELSE 'sent' END, "
                "    needs_attention = 0, "
                "    suggested_reply = CASE WHEN status_enum NOT IN ('read', 'sent') THEN '' ELSE suggested_reply END "
                "WHERE account_key = '' AND last_message_sender IN ('unknown', 'me') "
                "  AND (last_message_preview LIKE '[已读]%' OR last_message_preview LIKE '[送达]%' "
                "       OR last_message_preview LIKE '[我]%' OR last_message_preview LIKE '[AI已回]%') "
                "  AND (last_message_sender = 'unknown' OR status_enum NOT IN ('read', 'sent') OR needs_attention = 1) "
                "  AND goal_status NOT IN ('wechat_exchanged', 'interview_scheduled', 'needs_human')"
            )
        )


async def _inbox_constraints(conn):
    # SQLite cannot remove a single-column UNIQUE constraint or NOT NULL in place.
    from sqlalchemy.schema import CreateTable
    from app.db.models import BossConversation, BossDispatch
    for table in (BossConversation.__table__, BossDispatch.__table__):
        name = table.name
        info = (await conn.exec_driver_sql(f"PRAGMA table_info({name})")).all()
        columns = {r[1]: r for r in info}
        if not set(table.c.keys()).issubset(columns):
            continue  # older, partial installations
        if name == "boss_dispatches":
            if not columns["lead_id"][3]:
                continue
        else:
            indexes = (await conn.exec_driver_sql("PRAGMA index_list(boss_conversations)")).all()
            unique = [r[1] for r in indexes if r[2]]
            if not any([r[2] for r in rows] == ["external_chat_id"] for rows in
                       [(await conn.exec_driver_sql(f'PRAGMA index_info("{i}")')).all() for i in unique]):
                continue
        if columns.keys() - set(table.c.keys()):
            raise RuntimeError(f"Unrecognized columns on {name}; migration stopped")
        ddl = str(CreateTable(table).compile(dialect=conn.dialect))
        await conn.exec_driver_sql(ddl.replace(f"CREATE TABLE {name}", f"CREATE TABLE {name}_v12", 1))
        if name == "boss_conversations":
            await conn.exec_driver_sql("UPDATE boss_conversations SET updated_at=CURRENT_TIMESTAMP WHERE updated_at IS NULL")
        cols = ",".join(table.c.keys())
        await conn.exec_driver_sql(f"INSERT INTO {name}_v12 ({cols}) SELECT {cols} FROM {name}")
        await conn.exec_driver_sql(f"DROP TABLE {name}")
        await conn.exec_driver_sql(f"ALTER TABLE {name}_v12 RENAME TO {name}")
        for index in table.indexes:
            await conn.run_sync(index.create)


async def create_tables(engine: AsyncEngine | None = None) -> None:
    """Create all ORM tables if not present and apply safe SQLite column migrations."""
    eng = engine or get_engine()
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if str(eng.url).startswith("sqlite"):
            await _apply_sqlite_column_migrations(conn)
            await _inbox_constraints(conn)


async def seed_defaults(session: AsyncSession) -> None:
    """Ensure baseline app settings and profile field templates exist."""
    cfg = get_settings()
    existing_settings = (await session.execute(select(AppSetting.key))).scalars().all()
    existing_set = set(existing_settings)
    for key, default_val in DEFAULT_APP_SETTINGS.items():
        if key not in existing_set:
            # Environment credentials remain in memory. Seed only non-secret defaults.
            val = getattr(cfg, key, default_val) if key in (
                "daily_budget_rmb", "per_task_budget_rmb", "deepseek_primary_model", "deepseek_fallback_model",
            ) else default_val
            session.add(AppSetting(key=key, value_json=json.dumps(val, ensure_ascii=False)))

    existing_profile = (await session.execute(select(CandidateProfile.key))).scalars().all()
    existing_profile_set = set(existing_profile)
    for item in DEFAULT_PROFILE_FIELDS:
        if item["key"] not in existing_profile_set:
            session.add(CandidateProfile(**item))

    await session.commit()


async def init_db(engine: AsyncEngine | None = None) -> None:
    """Create schema and seed baseline configuration."""
    await create_tables(engine)
    factory = get_session_factory()
    async with factory() as session:
        await seed_defaults(session)


async def load_all_settings(session: AsyncSession) -> dict[str, Any]:
    """Read merged application settings from DB + defaults + env fallback."""
    cfg = get_settings()
    merged = dict(DEFAULT_APP_SETTINGS)
    if cfg.deepseek_api_key:
        merged["deepseek_api_key"] = cfg.deepseek_api_key
    rows = (await session.execute(select(AppSetting))).scalars().all()
    for row in rows:
        try:
            val = json.loads(row.value_json)
        except json.JSONDecodeError:
            val = row.value_json
        if row.key == "deepseek_api_key" and not val and cfg.deepseek_api_key:
            continue
        merged[row.key] = val
    return merged


async def save_settings(session: AsyncSession, updates: dict[str, Any]) -> dict[str, Any]:
    """Upsert application setting key-values."""
    for key, value in updates.items():
        existing = await session.get(AppSetting, key)
        serialized = json.dumps(value, ensure_ascii=False)
        if existing is None:
            session.add(AppSetting(key=key, value_json=serialized))
        else:
            existing.value_json = serialized
    await session.commit()
    return await load_all_settings(session)
