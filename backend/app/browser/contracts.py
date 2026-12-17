"""Shared Pydantic v2 data contracts for the AutoResume browser engine and channel adapters.

Owned by @browser-engine. Imported by @core-backend services, scheduler, and API routes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Enumerated string literals aligned with docs/design.md
# ---------------------------------------------------------------------------

ExecutionTier = Literal["L1", "L2", "L3", "HITL"]

ActionStatus = Literal[
    "ok",
    "no_change",
    "awaiting_human",
    "awaiting_missing_field",
    "error",
    "unavailable",
]

HitlReason = Literal[
    "login",
    "captcha",
    "2fa",
    "pre_submit_confirm",
    "manual_intervention",
    "browser_prompt",
]

SpaceOwnership = Literal[
    "agent",
    "user",
    "agentDelegatedToUser",
    "unknown",
]

FieldCategory = Literal["basic", "education", "preference", "custom_qa"]

FieldInputType = Literal["text", "number", "date", "select", "textarea", "file", "checkbox", "radio"]

BossChatStatus = Literal[
    "sent",
    "read",
    "asking_resume",
    "interview_invite",
    "written_test",
    "follow_up",
    "rejected",
    "other",
]

BossReplyMode = Literal["draft_only", "semi_auto", "full_auto"]

BossGoalStatus = Literal[
    "active",
    "resume_requested",
    "screening_qa",
    "wechat_requested",
    "interview_scheduling",
    "wechat_exchanged",
    "interview_scheduled",
    "needs_human",
    "closed_rejected",
    "paused_by_user",
]

BossReplyAction = Literal[
    "none",
    "accept_resume_card",
    "send_resume",
    "accept_wechat_card",
    "request_wechat",
    "send_reply",
]

HrActiveFilter = Literal["all", "online", "today", "3days", "week", "month"]

BossGreetingMode = Literal["custom_only", "boss_default", "auto"]
BossDeliveryStage = Literal[
    "pending_review", "skipped", "opened", "greeted", "resume_sent", "uncertain", "failed"
]

StageNormalized = Literal[
    "applied",
    "viewed",
    "screening",
    "written_test",
    "interview_1",
    "interview_2",
    "hr_interview",
    "offer",
    "rejected",
]

FormFillStatus = Literal[
    "submitted",
    "ready_to_submit",
    "awaiting_human",
    "awaiting_missing_field",
    "partial",
    "error",
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# TaskSpace & Tab state models
# ---------------------------------------------------------------------------


class BrowserTabInfo(BaseModel):
    """Metadata for a single tab inside an ego-browser TaskSpace."""

    model_config = ConfigDict(extra="ignore")

    label: str | None = None
    target_id: str | None = None
    title: str = ""
    url: str = ""
    active: bool = False
    opened_by: str = "agent"


class BrowserSpaceState(BaseModel):
    """Persistent state of an ego-browser TaskSpace tracked across rounds."""

    model_config = ConfigDict(extra="ignore")

    space_id: int
    name: str
    ownership: SpaceOwnership = "agent"
    active_page_label: str = "p1"
    current_url: str = ""
    tabs: list[BrowserTabInfo] = Field(default_factory=list)
    purpose: str = ""
    is_active: bool = True
    updated_at: datetime = Field(default_factory=_utc_now)


# ---------------------------------------------------------------------------
# HITL & Missing Field contracts
# ---------------------------------------------------------------------------


class HitlRequest(BaseModel):
    """Human-in-the-loop pause descriptor emitted when task.handOff() is called."""

    model_config = ConfigDict(extra="ignore")

    reason: HitlReason
    message: str
    space_id: int | None = None
    page_label: str | None = None
    url: str = ""
    screenshot_path: str | None = None
    detected_signals: list[str] = Field(default_factory=list)
    requires_resume: bool = True


class MissingFieldPrompt(BaseModel):
    """Required form field missing from both resume and extended candidate profile."""

    model_config = ConfigDict(extra="ignore")

    field_key: str
    label: str
    category: FieldCategory = "custom_qa"
    field_type: FieldInputType = "text"
    required: bool = True
    options: list[str] = Field(default_factory=list)
    placeholder_hint: str = ""
    is_pii: bool = False
    selector: str = ""


# ---------------------------------------------------------------------------
# Low-level execution & form action models
# ---------------------------------------------------------------------------


class FormFillAction(BaseModel):
    """A single browser form/interaction step produced by L2 semantic or L3 visual planning."""

    model_config = ConfigDict(extra="ignore")

    action: Literal[
        "fill",
        "selectOption",
        "setInputFiles",
        "click",
        "press",
        "mouse_click",
        "mouse_wheel",
        "keyboard_paste",
    ]
    selector: str = ""
    value: str | list[str] | None = None
    field_label: str = ""
    # Pointer cursor label (3-6 words) — ONLY forwarded to pointer actions per ego-browser v2.2.1 rules.
    label: str | None = None
    x: float | None = None
    y: float | None = None
    delta_x: float | None = None
    delta_y: float | None = None


class BrowserActionResult(BaseModel):
    """Unified result envelope returned by EgoBrowserRunner and HybridBrowserExecutor."""

    model_config = ConfigDict(extra="ignore")

    success: bool
    status: ActionStatus = "ok"
    tier: ExecutionTier = "L1"
    space_id: int | None = None
    page_label: str | None = None
    url: str = ""
    dom_hash: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    hitl: HitlRequest | None = None
    missing_fields: list[MissingFieldPrompt] = Field(default_factory=list)
    error: str | None = None
    llm_tokens_used: int = 0
    duration_ms: int = 0
    stdout_snippet: str = ""


class FormFillOutcome(BaseModel):
    """Outcome of filling (and optionally submitting) a career portal application form."""

    model_config = ConfigDict(extra="ignore")

    status: FormFillStatus
    portal_url: str
    final_url: str = ""
    ats_vendor: str = "generic"
    tier_used: ExecutionTier = "L2"
    filled_fields: list[str] = Field(default_factory=list)
    skipped_fields: list[str] = Field(default_factory=list)
    missing_fields: list[MissingFieldPrompt] = Field(default_factory=list)
    hitl: HitlRequest | None = None
    space_id: int | None = None
    page_label: str | None = None
    rounds_executed: int = 0
    submitted: bool = False
    progress_url: str | None = None
    message: str = ""
    error: str | None = None


# ---------------------------------------------------------------------------
# Recruitment Channel Models (Boss直聘 & Career Portals)
# ---------------------------------------------------------------------------


class BossJobItem(BaseModel):
    """Normalized job lead extracted from Boss直聘 (or compatible V2 job boards)."""

    model_config = ConfigDict(extra="ignore")

    external_job_id: str = ""
    channel: str = "boss"
    company_name: str
    company_domain: str = ""
    company_size: str = ""
    industry: str = ""
    job_title: str
    city: str = ""
    salary_range: str = ""
    experience_req: str = ""
    education_req: str = ""
    hr_id: str = ""
    hr_name: str = ""
    hr_title: str = ""
    hr_active_status: str = ""
    job_url: str
    jd_text: str = ""
    tags: list[str] = Field(default_factory=list)
    already_contacted: bool = False
    match_score: float | None = None
    custom_greeting: str | None = None


class BossFilterReceipt(BaseModel):
    """Read-back of a search page; detail checks are not selected web controls."""

    model_config = ConfigDict(extra="forbid", strict=True)

    query: str
    city: str
    selected: dict[str, list[str]]
    detail_checks: list[str] = Field(default_factory=list)


class ChannelSearchResult(BaseModel):
    """Result envelope for channel job search operations (supports HITL pause)."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "awaiting_human", "error", "unavailable"] = "ok"
    channel: str = "boss"
    jobs: list[BossJobItem] = Field(default_factory=list)
    filter_receipt: BossFilterReceipt | None = None
    hitl: HitlRequest | None = None
    space_id: int | None = None
    error: str | None = None


class BossDeliveryEvidence(BaseModel):
    """Receipt data, independent of the compatibility status and the intended action."""

    delivery_stage: BossDeliveryStage | None = None
    match_reason: str = ""
    cost_rmb: float = 0.0
    external_chat_id: str = ""
    attachment_note: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


class BossApplyResult(BossDeliveryEvidence):
    """Result of applying / sending greeting to a single Boss直聘 job."""

    model_config = ConfigDict(extra="ignore")

    job_url: str
    company_name: str = ""
    company_size: str = ""
    job_title: str = ""
    status: Literal["applied", "already_applied", "skipped", "skipped_daily_cap", "awaiting_human", "error"]
    greeting_sent: str = ""
    # Internal generation diagnostics, not browser evidence or an outgoing message.
    opening_audit: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)
    jd_match_score: float | None = None
    skip_reason: str = ""
    jd_snippet: str = ""
    hitl: HitlRequest | None = None
    space_id: int | None = None
    # Transient binding of the freshly opened chat, not a persisted receipt.
    page_label: str | None = Field(default=None, exclude=True, repr=False)
    error: str | None = None


class CampaignStrategy(BaseModel):
    """User-agreed autonomous mass-apply strategy shared between chat copilot and channel engines."""

    model_config = ConfigDict(extra="ignore")

    target_roles: list[str] = Field(default_factory=list)
    target_cities: list[str] = Field(default_factory=list)
    excluded_cities: list[str] = Field(default_factory=list)
    target_industries: list[str] = Field(default_factory=list)
    recruitment_types: list[str] = Field(default_factory=list)
    experience_levels: list[str] = Field(default_factory=list)
    degree_requirements: list[str] = Field(default_factory=list)
    salary_min_k: int | None = None
    salary_min_daily: int | None = None
    min_match_score: int = Field(default=60, ge=0, le=100)
    allow_negotiable_salary: bool = True
    company_sizes: list[str] = Field(default_factory=lambda: ["big", "mid", "small", "startup"])
    prefer_small_mid_first: bool = True
    excluded_keywords: list[str] = Field(default_factory=list)
    priority_companies: list[str] = Field(default_factory=list)
    hr_active_filter: HrActiveFilter = "all"
    boss_greeting_mode: BossGreetingMode = "custom_only"
    channels: list[str] = Field(default_factory=lambda: ["boss", "portal"])
    daily_limit: int = Field(default=30, ge=1, le=200)
    auto_submit_portal: bool = True
    fill_quota: bool = False
    repeat_daily: bool = False
    auto_reply: bool = False
    auto_send_resume: bool = False
    send_resume_on_match: bool = Field(default=False, strict=True)
    preferences_reviewed: bool = False


MassApplyEventType = Literal[
    "discovered",
    "filtered",
    "applying",
    "applied",
    "already_applied",
    "pending_review",
    "skipped",
    "awaiting_human",
    "awaiting_missing_field",
    "error",
    "completed",
]


class MassApplyProgressEvent(BossDeliveryEvidence):
    """Streaming progress callback payload emitted during autonomous mass-apply campaigns."""

    model_config = ConfigDict(extra="ignore")

    event_type: MassApplyEventType
    filter_receipt: BossFilterReceipt | None = None
    channel: str = "boss"
    company_name: str = ""
    company_size: str = ""
    job_title: str = ""
    city: str = ""
    salary_range: str = ""
    job_url: str = ""
    greeting_sent: str = ""
    jd_match_score: float | None = None
    skip_reason: str = ""
    jd_snippet: str = ""
    discovered_count: int = 0
    applied_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    daily_limit: int = 30
    job_item: BossJobItem | None = None
    apply_result: BossApplyResult | None = None
    hitl: HitlRequest | None = None
    message: str = ""
    timestamp: datetime = Field(default_factory=_utc_now)


class PortalJdExtractResult(BaseModel):
    """Lightweight pre-check JD & salary extraction result for enterprise career portals."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "awaiting_human", "error", "unavailable"] = "ok"
    url: str = ""
    company_name: str = ""
    company_domain: str = ""
    company_size: str = ""
    ats_vendor: str = "generic"
    job_title: str = ""
    city: str = ""
    salary_range: str = ""
    daily_salary_low: int | None = None
    daily_salary_high: int | None = None
    is_negotiable_salary: bool = False
    jd_text: str = ""
    jd_snippet: str = ""
    match_score: float | None = None
    match_reason: str = ""
    hitl: HitlRequest | None = None
    space_id: int | None = None
    error: str | None = None


class BossChatSummary(BaseModel):
    """Normalized Boss直聘 HR conversation state with classification and optional reply draft."""

    model_config = ConfigDict(extra="ignore")

    external_chat_id: str
    company_name: str
    hr_name: str = ""
    hr_title: str = ""
    job_title: str = ""
    status_enum: BossChatStatus = "other"
    last_message_preview: str = ""
    last_message_sender: Literal["hr", "me", "system", "unknown"] = "unknown"
    last_message_time: str = ""
    last_msg_hash: str = ""
    unread_count: int = 0
    messages: list[dict[str, str]] = Field(default_factory=list)
    suggested_reply: str | None = None
    needs_attention: bool = False
    changed: bool = True


class BossChatScanResult(BaseModel):
    """Result of an incremental Boss直聘 chat scan (0 LLM tokens when list hash unchanged)."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "no_change", "awaiting_human", "error", "unavailable", "blocked"] = "ok"
    next_offset: int = 0
    reached_end: bool = False
    positions: dict[str, int] = Field(default_factory=dict)
    list_dom_hash: str = ""
    conversations: list[BossChatSummary] = Field(default_factory=list)
    changed_count: int = 0
    hitl: HitlRequest | None = None
    space_id: int | None = None
    page_label: str | None = None
    llm_tokens_used: int = 0
    error: str | None = None


class BossThreadMessage(BaseModel):
    """Single message or structured card inside an opened Boss直聘 HR conversation thread."""

    model_config = ConfigDict(extra="ignore")

    sender: Literal["hr", "me", "system"] = "hr"
    text: str = ""
    time: str = ""
    msg_type: Literal[
        "text",
        "greeting",
        "resume_sent",
        "resume_request",
        "wechat_request",
        "wechat_exchanged",
        "interview_card",
        "system_card",
    ] = "text"
    mid: str = ""
    status: str = Field(default="", exclude=True)
    card_buttons: list[str] = Field(default_factory=list)


class BossThreadSnapshot(BaseModel):
    """Full multi-turn thread snapshot & toolbar capabilities read from a live Boss conversation."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "awaiting_human", "error", "unavailable"] = "ok"
    external_chat_id: str
    company_name: str = ""
    hr_name: str = ""
    hr_title: str = ""
    job_title: str = ""
    salary_range: str = ""
    city: str = ""
    external_job_id: str = Field(default="", exclude=True)
    messages: list[BossThreadMessage] = Field(default_factory=list)
    thread_hash: str = ""
    history_complete: bool = False
    pending_resume_request: bool = False
    pending_wechat_request: bool = False
    wechat_exchanged_in_card: bool = False
    hr_wechat_in_card: str = ""
    interview_card_text: str = ""
    resume_already_sent: bool = False
    wechat_request_already_sent: bool = False
    can_send_resume: bool = False
    can_exchange_wechat: bool = False
    hitl: HitlRequest | None = None
    space_id: int | None = None
    error: str | None = None


class BossReplyPlan(BaseModel):
    """Structured long-horizon reply decision produced by DeepSeek / policy planner."""

    model_config = ConfigDict(extra="ignore")

    status_enum: BossChatStatus = "follow_up"
    goal_status: BossGoalStatus = "screening_qa"
    reply_text: str = ""
    actions: list[BossReplyAction] = Field(default_factory=list)
    safe_to_auto_send: bool = False
    needs_human: bool = False
    handoff_reason: str = ""
    conversation_summary: str = ""
    extracted_hr_wechat: str = ""
    interview_details: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    llm_tokens_used: int = 0


class PortalProgressSnapshot(BaseModel):
    """Extracted progress page snapshot for a company career portal application."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "no_change", "awaiting_human", "error", "unavailable"] = "ok"
    portal_url: str
    progress_url: str
    company_name: str = ""
    company_domain: str = ""
    ats_vendor: str = "generic"
    dom_hash: str = ""
    changed: bool = True
    raw_text: str = ""
    structured_items: list[dict[str, Any]] = Field(default_factory=list)
    stage_raw_label: str = ""
    stage_normalized: StageNormalized | None = None
    is_complex_layout: bool = False
    layout_signals: list[str] = Field(default_factory=list)
    screenshot_path: str | None = None
    hitl: HitlRequest | None = None
    space_id: int | None = None
    scanned_at: datetime = Field(default_factory=_utc_now)
    error: str | None = None


# ---------------------------------------------------------------------------
# Duck-typed integration protocols for @core-backend LLM & PII components
# ---------------------------------------------------------------------------


@runtime_checkable
class PIIScrubberProtocol(Protocol):
    """Protocol for bidirectional local PII scrubbing/restoration."""

    def scrub_text(self, text: str) -> str: ...
    def restore_text(self, text: str) -> str: ...


@runtime_checkable
class LLMGatewayProtocol(Protocol):
    """Minimal async protocol accepted by HybridBrowserExecutor and channel adapters."""

    async def chat(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> Any: ...


__all__ = [
    "ActionStatus",
    "BossApplyResult",
    "BossDeliveryStage",
    "BossChatScanResult",
    "BossChatStatus",
    "BossChatSummary",
    "BossGoalStatus",
    "BossGreetingMode",
    "BossFilterReceipt",
    "BossJobItem",
    "BossReplyAction",
    "BossReplyMode",
    "BossReplyPlan",
    "BossThreadMessage",
    "BossThreadSnapshot",
    "BrowserActionResult",
    "BrowserSpaceState",
    "BrowserTabInfo",
    "CampaignStrategy",
    "ChannelSearchResult",
    "ExecutionTier",
    "FieldCategory",
    "FieldInputType",
    "FormFillAction",
    "FormFillOutcome",
    "FormFillStatus",
    "HitlReason",
    "HitlRequest",
    "HrActiveFilter",
    "LLMGatewayProtocol",
    "MassApplyEventType",
    "MassApplyProgressEvent",
    "MissingFieldPrompt",
    "PIIScrubberProtocol",
    "PortalJdExtractResult",
    "PortalProgressSnapshot",
    "SpaceOwnership",
    "StageNormalized",
]
