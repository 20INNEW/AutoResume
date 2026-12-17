"""SQLAlchemy 2.0 ORM models for AutoResume (SQLite WAL)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer, UniqueConstraint,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    """Base declarative class for all AutoResume tables."""


class Resume(Base):
    """Multi-version candidate resumes (PDF/DOCX), never mutating original files."""

    __tablename__ = "resumes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    target_role: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    file_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    file_type: Mapped[str] = mapped_column(String(32), nullable=False, default="pdf")
    raw_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    structured_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class CandidateProfile(Base):
    """Extended candidate profile KV store including PII metadata & learned custom Q&A."""

    __tablename__ = "candidate_profile"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, default="basic"
    )  # basic|education|preference|custom_qa
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_pii: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pii_placeholder: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class MarketInsight(Base):
    """DeepSeek web-grounded recruitment market diagnosis & resume suggestions."""

    __tablename__ = "market_insights"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    resume_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_role: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    city: Mapped[str] = mapped_column(String(128), nullable=False, default="全国")
    trend_summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    resume_suggestions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    sources_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Handpick(Base):
    """One decision per lead. Durable progress is independent of inbox updates."""
    __tablename__ = "boss_handpicks"
    lead_id: Mapped[str] = mapped_column(ForeignKey("job_leads.id", ondelete="CASCADE"), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    state: Mapped[str] = mapped_column(String(24), default="queued")
    version: Mapped[int] = mapped_column(default=1)
    seen: Mapped[int] = mapped_column(default=0)
    notice: Mapped[int] = mapped_column(default=0)
    reason: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")


class BossDispatch(Base):
    """Journal the exact send boundary, not a search, application click or model call."""
    __tablename__ = "boss_dispatches"
    seq: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[str | None] = mapped_column(ForeignKey("job_leads.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str] = mapped_column(String(36), default="")
    account: Mapped[str] = mapped_column(String(128), index=True)
    day: Mapped[str] = mapped_column(String(10))
    job: Mapped[str] = mapped_column(String(128))
    chat: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    baseline: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    checks: Mapped[int] = mapped_column(default=0)
    retried: Mapped[bool] = mapped_column(default=False)
    receipt: Mapped[str] = mapped_column(Text, default="")


class JobLead(Base):
    """Discovered job opportunities from Boss, auto-discovered portals, or manual URL."""

    __tablename__ = "job_leads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, default="boss", index=True
    )  # boss|portal|liepin|zhilian
    company_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    company_domain: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    industry: Mapped[str] = mapped_column(String(128), nullable=False, default="互联网")
    job_title: Mapped[str] = mapped_column(String(255), nullable=False)
    city: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    salary_range: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    job_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    jd_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    match_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    match_reasons_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    custom_greeting: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recommended_resume_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True
    )
    campaign_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    account_key: Mapped[str] = mapped_column(String(128), default="", server_default="")
    delivery_stage: Mapped[str] = mapped_column(String(32), default="pending_review", server_default="pending_review")
    evidence_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    match_reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    attachment_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    cost_rmb: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    external_chat_id: Mapped[str] = mapped_column(String(255), default="", server_default="")
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    attempt_day: Mapped[str] = mapped_column(String(10), default="", server_default="")
    company_size: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    skip_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    approval_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="discovered", index=True
    )  # discovered|agent_queued|agent_reviewing|approved|rejected|applying|applied|skipped|failed
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Application(Base):
    """Submitted or in-progress job applications with progress tracking & DOM hash."""

    __tablename__ = "applications"

    account_key: Mapped[str] = mapped_column(String(128), default="", server_default="")
    external_chat_id: Mapped[str] = mapped_column(String(255), default="", server_default="")
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_lead_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("job_leads.id", ondelete="SET NULL"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="portal", index=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    company_domain: Mapped[str] = mapped_column(String(255), nullable=False, default="", index=True)
    industry: Mapped[str] = mapped_column(String(128), nullable=False, default="互联网", index=True)
    job_title: Mapped[str] = mapped_column(String(255), nullable=False)
    city: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    salary_range: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    portal_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    progress_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    resume_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True
    )
    stage_normalized: Mapped[str] = mapped_column(
        String(32), nullable=False, default="applied", index=True
    )  # applied|viewed|screening|written_test|interview_1|interview_2|hr_interview|offer|rejected
    stage_raw_label: Mapped[str] = mapped_column(String(255), nullable=False, default="已投递")
    progress_data_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    last_dom_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    needs_submit_confirm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ProgressTemplate(Base):
    """Per-company cached dynamic progress rendering templates (schema vs sandbox_html)."""

    __tablename__ = "progress_templates"

    company_domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    render_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="schema"
    )  # schema|sandbox_html
    widget_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_schema_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class BossConversation(Base):
    """Boss直聘 HR conversations with incremental hash, classification, multi-turn history & long-horizon state."""

    __tablename__ = "boss_conversations"

    account_key: Mapped[str] = mapped_column(String(128), default="", server_default="")
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    __table_args__ = (UniqueConstraint("account_key", "external_chat_id"),)
    external_chat_id: Mapped[str] = mapped_column(String(255), nullable=False)
    application_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    hr_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    job_title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status_enum: Mapped[str] = mapped_column(
        String(32), nullable=False, default="sent", index=True
    )  # sent|read|asking_resume|interview_invite|written_test|follow_up|rejected|other
    last_message_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_message_sender: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    last_msg_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    suggested_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    needs_attention: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resume_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    goal_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", index=True
    )  # active|resume_requested|screening_qa|wechat_requested|interview_scheduling|wechat_exchanged|interview_scheduled|needs_human|closed_rejected|paused_by_user
    autopilot_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    auto_reply_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thread_messages_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    conversation_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    next_action: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    handoff_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    hr_wechat: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    interview_details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    wechat_exchanged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    interview_scheduled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_auto_reply_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_replied_msg_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AgentTask(Base):
    """Stateful automation task with HITL pause/resume and missing-field support."""

    __tablename__ = "agent_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )  # pending|running|awaiting_human|awaiting_missing_field|completed|failed|cancelled
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="init")
    ego_space_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    related_entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    hitl_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    hitl_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    missing_fields_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    events: Mapped[list["TaskEvent"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskEvent.id"
    )


class TaskEvent(Base):
    """Structured audit/execution log entries for agent tasks (PII-scrubbed only)."""

    __tablename__ = "task_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="info")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, default="log")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    task: Mapped[AgentTask] = relationship(back_populates="events")


class LlmUsageLedger(Base):
    """Token accounting & RMB cost ledger per DeepSeek API call."""

    __tablename__ = "llm_usage_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False, default="general")
    reasoning_effort: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    input_cache_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_cache_miss: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_off_peak: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_rmb: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AppSetting(Base):
    """Persistent application configuration key-value store."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False, default="null")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class BrowserSpace(Base):
    """Persistent ego-browser TaskSpace registry across channels and tasks."""

    __tablename__ = "browser_spaces"

    space_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    space_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="portal")
    ownership: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    last_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idle")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ChatMessage(Base):
    """Persistent conversational copilot message stream with optional inline interactive cards."""

    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="assistant"
    )  # user|assistant|system
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    card_type: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )  # None|resume_analysis|campaign_plan|hitl_request|campaign_status
    card_payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ApplyCampaign(Base):
    """Autonomous mass-apply campaign strategy, execution status, and real-time counters."""

    __tablename__ = "apply_campaigns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    resume_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft", index=True
    )  # draft|running|paused|completed|failed
    strategy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    authorization_status: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    account_key: Mapped[str] = mapped_column(String(128), default="", server_default="")
    authorized_day: Mapped[str] = mapped_column(String(10), default="", server_default="")
    grant_json: Mapped[str] = mapped_column(Text, default="", server_default="")
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    last_run_day: Mapped[str] = mapped_column(String(10), default="", server_default="")
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": revision}
    discovered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    applied_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_log: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class BossQuotaDay(Base):
    """A platform refusal is final for the account's Shanghai day, even across restarts."""

    __tablename__ = "boss_quota_days"
    account_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    limited: Mapped[bool] = mapped_column(Boolean, default=False)


class InboxCursor(Base):
    """Read scope and separate day-limited write scope. Never inherit from a different approval."""
    __tablename__ = "boss_inbox_cursors"
    account: Mapped[str] = mapped_column(primary_key=True)
    attachment: Mapped[str] = mapped_column(default="")
    approval: Mapped[str] = mapped_column(default="")
    mode: Mapped[str] = mapped_column(default="preview")
    day: Mapped[str] = mapped_column(default="")
    offset_px: Mapped[int] = mapped_column(default=0)
    epoch: Mapped[int] = mapped_column(default=1)
    reached_end: Mapped[bool] = mapped_column(default=False)
    last_ok: Mapped[float] = mapped_column(Float, default=0)
    deep: Mapped[float] = mapped_column(Float, default=0)
    started: Mapped[float] = mapped_column(Float, default=0)
    fallback_seconds: Mapped[int] = mapped_column(default=15)
    deep_minutes: Mapped[int] = mapped_column(default=15)


class InboxTask(Base):
    __tablename__ = "boss_inbox_tasks"
    cid: Mapped[str] = mapped_column(primary_key=True)
    account: Mapped[str] = mapped_column(index=True)
    source: Mapped[str] = mapped_column(default="unknown")
    epoch: Mapped[int] = mapped_column(default=0)
    position: Mapped[int] = mapped_column(default=0)
    unread: Mapped[int] = mapped_column(default=0)
    sidebar: Mapped[str] = mapped_column(default="")
    latest: Mapped[str] = mapped_column(default="")
    handled: Mapped[str] = mapped_column(default="")
    stage: Mapped[str] = mapped_column(default="read")
    due: Mapped[float] = mapped_column(Float, default=0)
    synced: Mapped[float] = mapped_column(Float, default=0)
    stamp: Mapped[float] = mapped_column(Float, default=0)
    detail: Mapped[str] = mapped_column(default="")
    job: Mapped[str] = mapped_column(default="")
    city: Mapped[str] = mapped_column(default="")
    salary: Mapped[str] = mapped_column(default="")
    depth: Mapped[int] = mapped_column(default=40)
    complete: Mapped[bool] = mapped_column(default=False)


class InboxMessage(Base):
    __tablename__ = "boss_inbox_messages"
    cid: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    ordinal: Mapped[int] = mapped_column()
    body: Mapped[str] = mapped_column(Text)
