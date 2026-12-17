"""Shared FastAPI application container, dependencies, and PII-safe task helpers."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser import (
    AgentBrowserController,
    CUAToolkit,
    EgoBrowserRunner,
    HybridBrowserExecutor,
    TaskSpaceManager,
)
from app.channels import BossAdapter, ChannelRegistry, UniversalPortalAdapter
from app.config import get_settings
from app.db.models import AgentTask, CandidateProfile, TaskEvent
from app.llm.deepseek_gateway import DeepSeekGateway
from app.llm.pii_scrubber import PIIScrubber
from app.scheduler.jobs import SchedulerManager
from app.services.boss_sync_service import BossSyncManager
from app.services.campaign_service import CampaignOrchestrator
from app.services.cu_agent_service import CUAgentService
from app.services.notifier import NotificationCenter, NotificationEvent

logger = logging.getLogger(__name__)


@dataclass
class AppContainer:
    """Singleton service container wired into FastAPI app.state."""

    gateway: DeepSeekGateway
    notifier: NotificationCenter
    browser_control: AgentBrowserController
    ego_runner: EgoBrowserRunner
    space_manager: TaskSpaceManager
    hybrid_executor: HybridBrowserExecutor
    cua_toolkit: CUAToolkit
    boss_adapter: BossAdapter
    portal_adapter: UniversalPortalAdapter
    channel_registry: ChannelRegistry
    scheduler: SchedulerManager
    campaign_orchestrator: CampaignOrchestrator = field(default_factory=CampaignOrchestrator)
    boss_sync: BossSyncManager = field(default_factory=BossSyncManager)
    cu_agent: CUAgentService = field(default_factory=CUAgentService)
    _ego_available_cache: tuple[bool, str] | None = field(default=None, init=False)
    _ego_available_checked_at: float | None = field(default=None, init=False)

    async def check_ego_available(self, *, refresh: bool = False) -> tuple[bool, str]:
        should_probe = refresh or self._ego_available_cache is None
        if (
            not should_probe
            and self._ego_available_cache is not None
            and not self._ego_available_cache[0]
            and self._ego_available_checked_at is not None
            and (time.monotonic() - self._ego_available_checked_at) >= 5.0
        ):
            # Never permanently stick on a stale negative probe if Ego Lite was started later
            should_probe = True

        if should_probe:
            try:
                self._ego_available_cache = await self.ego_runner.is_available()
            except Exception as exc:
                self._ego_available_cache = (False, str(exc))
            self._ego_available_checked_at = time.monotonic()
        assert self._ego_available_cache is not None
        return self._ego_available_cache


def build_container(
    *,
    gateway: DeepSeekGateway | None = None,
    notifier: NotificationCenter | None = None,
    scheduler: SchedulerManager | None = None,
) -> AppContainer:
    """Construct the wired dependency container combining core services and browser adapters."""
    cfg = get_settings()
    gw = gateway or DeepSeekGateway()
    notif = notifier or NotificationCenter()
    screenshots_dir = cfg.resolved_runtime_dir / "screenshots"

    async def _broadcast_browser_state(snapshot: dict[str, Any]) -> None:
        status = str(snapshot.get("status") or "idle")
        watch = container.boss_sync.watch
        if status in ("paused", "handed_off", "stopping") and watch.target:
            await watch.stop(container, "blocked")
        elif status == "idle":
            watch.kick(container)
        site = str(snapshot.get("current_site") or "Ego Lite")
        action = str(snapshot.get("current_action") or "")
        level = "warning" if status in ("paused", "handed_off") else "info"
        event = NotificationEvent(
            event_type="agent.browser_state",
            level=level,
            title=f"Ego Lite · {site}" if status != "idle" else "Ego Lite 已结束控制",
            message=action,
            payload=snapshot,
            requires_desktop_alert=False,
        )
        await notif.ws_hub.broadcast(event)

    browser_ctrl = AgentBrowserController(
        screenshots_dir=screenshots_dir,
        on_state_change=_broadcast_browser_state,
    )
    runner = EgoBrowserRunner(scripts_dir=cfg.ego_scripts_dir, control_state=browser_ctrl)
    space_mgr = TaskSpaceManager(runner)
    executor = HybridBrowserExecutor(
        runner=runner,
        space_manager=space_mgr,
        llm_gateway=gw,
        screenshots_dir=screenshots_dir,
        control_state=browser_ctrl,
    )
    cua_toolkit = CUAToolkit(
        runner=runner,
        space_manager=space_mgr,
        control_state=browser_ctrl,
        screenshots_dir=screenshots_dir,
    )
    boss = BossAdapter(executor=executor, llm_gateway=gw)
    portal = UniversalPortalAdapter(executor=executor, llm_gateway=gw)

    registry = ChannelRegistry()
    registry.register(boss)
    registry.register(portal)

    sched = scheduler or SchedulerManager()

    container = AppContainer(
        gateway=gw,
        notifier=notif,
        browser_control=browser_ctrl,
        ego_runner=runner,
        space_manager=space_mgr,
        hybrid_executor=executor,
        cua_toolkit=cua_toolkit,
        boss_adapter=boss,
        portal_adapter=portal,
        channel_registry=registry,
        scheduler=sched,
        campaign_orchestrator=CampaignOrchestrator(),
        boss_sync=BossSyncManager(),
        cu_agent=CUAgentService(),
    )
    return container


def unavailable_in_boss_mode() -> None:
    """Keep legacy integrations installed, but never reachable in the BOSS-only workbench."""
    from fastapi import HTTPException
    raise HTTPException(403, "本期仅支持已核对方案的 BOSS 工作流，此旧入口已停用。")


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_gateway(request: Request) -> DeepSeekGateway:
    return request.app.state.container.gateway


def get_notifier(request: Request) -> NotificationCenter:
    return request.app.state.container.notifier


async def get_profile_scrubber_and_dict(
    session: AsyncSession,
) -> tuple[PIIScrubber, dict[str, Any]]:
    """Build a fresh PIIScrubber and scrubbed/raw profile dict for local browser automation."""
    rows = (await session.execute(select(CandidateProfile))).scalars().all()
    scrubber = PIIScrubber.from_profile_rows(rows, auto_detect_regex=True)
    profile_map: dict[str, Any] = {}
    for row in rows:
        if row.value and row.value.strip():
            # Pass placeholder for PII keys so HybridBrowserExecutor never sends raw PII to LLM,
            # while EgoBrowserRunner restores placeholders locally via `scrubber`.
            profile_map[row.key] = (
                row.pii_placeholder if (row.is_pii and row.pii_placeholder) else row.value
            )
    return scrubber, profile_map


async def create_agent_task(
    session: AsyncSession,
    *,
    task_type: str,
    title: str,
    status: str = "running",
    stage: str = "init",
    ego_space_id: str | int | None = None,
    related_entity_id: str | None = None,
    hitl_reason: str | None = None,
    hitl_type: str | None = None,
    missing_fields: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    pii_scrubber: PIIScrubber | None = None,
) -> AgentTask:
    """Persist an AgentTask ensuring all text fields are PII-masked."""
    scrubber = pii_scrubber or PIIScrubber(auto_detect_regex=True)
    task = AgentTask(
        task_type=task_type,
        title=scrubber.mask_text(title),
        status=status,
        stage=stage,
        ego_space_id=str(ego_space_id) if ego_space_id is not None else None,
        related_entity_id=related_entity_id,
        hitl_reason=scrubber.mask_text(hitl_reason) if hitl_reason else None,
        hitl_type=hitl_type,
        missing_fields_json=(
            json.dumps(scrubber.mask_data(missing_fields), ensure_ascii=False)
            if missing_fields
            else None
        ),
        metadata_json=(
            json.dumps(scrubber.mask_data(metadata), ensure_ascii=False) if metadata else None
        ),
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task


async def append_task_event(
    session: AsyncSession,
    *,
    task_id: str,
    message: str,
    level: str = "info",
    event_type: str = "log",
    payload: dict[str, Any] | None = None,
    pii_scrubber: PIIScrubber | None = None,
) -> TaskEvent:
    """Append a strictly PII-masked event to SQLite task_events."""
    scrubber = pii_scrubber or PIIScrubber(auto_detect_regex=True)
    evt = TaskEvent(
        task_id=task_id,
        level=level,
        event_type=event_type,
        message=scrubber.mask_text(message),
        payload_json=json.dumps(scrubber.mask_data(payload), ensure_ascii=False) if payload else None,
    )
    session.add(evt)
    await session.commit()
    await session.refresh(evt)
    return evt
