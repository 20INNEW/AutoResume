"""One short, passive wait on a previously verified BOSS tab. A hint is never a message."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select

from app.db.models import AppSetting, Application, BossConversation
from app.db.session import get_session_factory
from app.services.boss_policy import current_grant, grant_matches
from app.services.boss_reply_service import TERMINAL_GOAL_STATUSES, authorized_applications
from app.services.notifier import NotificationEvent

logger = logging.getLogger(__name__)

_MESSAGES = {
    "off": "未开启会话监听。",
    "waiting": "等待巡检核实已授权的聊天页和可跟进会话。",
    "watching": "正在监听已核实聊天页中的可见会话，定时巡检补漏。",
    "pending": "已发现列表变化，将在安全间隙核对新消息。",
    "fallback": "当前页面或浏览器不支持监听，暂用定时巡检。",
    "blocked": "账号、窗口或授权无法核实，监听已停止。请检查后等待巡检。",
}

EXCLUDED_GOALS = TERMINAL_GOAL_STATUSES | {"paused_by_user", "needs_human"}


@dataclass(frozen=True, repr=False)
class WatchTarget:
    campaign_id: str
    grant: str
    account: str
    space: int
    page: str
    bindings: tuple[tuple[str, str], ...]  # (stable conversation ID, application ID)

    def accepts_control(self, container: Any) -> bool:
        ctrl = getattr(container, "browser_control", None)
        return not ctrl or ctrl.status == "idle" or (
            ctrl.status == "controlling" and (ctrl.campaign_id == self.campaign_id
                                              or not ctrl.campaign_id and container.boss_sync.is_syncing)
        )


async def still_authorized(target: WatchTarget) -> bool:
    """Never keep a transaction across a DOM wait. Only inspect the sync switch and bindings."""
    async with get_session_factory()() as session:
        campaign = await current_grant(session)
        if (not campaign or not grant_matches(campaign)
                or (campaign.id, campaign.grant_json) != (target.campaign_id, target.grant)):
            return False
        switch = select(AppSetting.value_json).where(AppSetting.key == "boss_auto_sync_enabled")
        if await session.scalar(switch) != "true":
            return False
        if target.bindings and target.bindings[0][0] == "@inbox":
            from app.services.full_inbox import cursor
            state = await cursor(session,campaign)
            return bool(state and target.account == state.account and target.bindings == (("@inbox",state.approval),))
        rows = authorized_applications(campaign).with_only_columns(
            Application.external_chat_id, Application.id, BossConversation.application_id,
            BossConversation.account_key, BossConversation.goal_status,
        ).outerjoin(
            BossConversation, (BossConversation.external_chat_id == Application.external_chat_id) & (BossConversation.account_key == Application.account_key),
        ).where(
            Application.resume_id == campaign.resume_id,
            Application.external_chat_id.in_(dict(target.bindings)),
        )
        found = []
        for chat, app, bound, account, goal in (await session.execute(rows)).all():
            if goal in EXCLUDED_GOALS or (goal is not None and (app != bound or account != target.account)):
                return False
            found.append((chat, app))
        return tuple(sorted(found)) == target.bindings


class BossInboxWatch:
    """Debounce into one pending sync; the campaign yields only at its safe boundaries."""

    def __init__(self) -> None:
        self.enabled = False
        self.status = "off"
        self.target: WatchTarget | None = None
        self.pending = False
        self._reader: asyncio.Task | None = None
        self._readback: asyncio.Task | None = None
        self._dispatch: asyncio.Task | None = None
        self._quiet_signals = 0

    def snapshot(self, auto_enabled: bool) -> dict[str, str]:
        status = self.status
        if not self.enabled or not auto_enabled:
            status = "off"
        elif status == "off":
            status = "waiting"
        return {"watch_status": status, "watch_message": _MESSAGES[status]}

    async def _state(self, container: Any, status: str) -> None:
        if self.status == status:
            return
        self.status = status
        await container.notifier.ws_hub.broadcast(NotificationEvent(
            event_type="boss.watch_updated", title="BOSS 会话监听", message=_MESSAGES[status],
            payload={"watch_status": status, "watch_message": _MESSAGES[status]},
        ))

    def _clear(self) -> asyncio.Task | None:
        self.target = None
        self.pending = False
        if self._readback and not self._readback.done():
            self._readback.cancel()
        reader, self._reader = self._reader, None
        if reader and not reader.done() and reader is not asyncio.current_task():
            reader.cancel()
            return reader
        return None

    async def stop(self, container: Any, status: str = "off") -> None:
        reader = self._clear()
        self._quiet_signals = 0
        if self.enabled:
            await self._state(container, status)
        if reader:
            await asyncio.gather(reader, return_exceptions=True)

    async def shutdown(self) -> None:
        self.enabled = False
        self.status = "off"
        tasks = [task for task in (self._clear(), self._dispatch) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def exclude(self, container: Any, chat_id: str) -> None:
        target = self.target
        if not target or chat_id not in dict(target.bindings):
            return
        remaining = tuple(pair for pair in target.bindings if pair[0] != chat_id)
        if not remaining:
            await self.stop(container, "waiting")
            return
        pending = self.pending
        await self.bind(container, replace(target, bindings=remaining), pending=pending)

    def reading(self):
        return bool(self._reader and not self._reader.done())

    async def bind(self, container: Any, target: WatchTarget, *, pending: bool = False) -> None:
        if not self.enabled:
            return
        if not target.bindings:
            await self.stop(container, "waiting")
            return
        if not target.accepts_control(container):
            await self.stop(container, "blocked")
            return
        if (not target.space or not target.page or not re.fullmatch(r"boss:[0-9a-f]{64}", target.account)
                or not callable(getattr(container.boss_adapter, "wait_for_inbox_change", None))):
            await self.stop(container, "fallback")
            return
        reading = self._reader and not self._reader.done() and self.status != "pending"
        if self.target == target and (self.pending or reading):
            return
        old = self._clear()
        self.target = target
        self.pending = pending
        if old:
            await asyncio.gather(old, return_exceptions=True)
        if self.target is not target:
            return
        if pending:
            self.kick(container)
            return
        self._reader = asyncio.create_task(self._read(container, target))
        await self._state(container, "waiting")

    async def _read(self, container: Any, target: WatchTarget) -> None:
        try:
            timeout_ms = 1500  # confirm support promptly, then amortize CLI startup
            loop = asyncio.get_running_loop()
            while self.target is target:
                allowed = await still_authorized(target)
                if self.target is not target:
                    return
                if not allowed or not target.accepts_control(container):
                    await self.stop(container, "blocked")
                    return
                start = loop.time()
                signal = await container.boss_adapter.wait_for_inbox_change(
                    space_id=target.space, page_label=target.page, account_key=target.account,
                    chat_ids=list(dict(target.bindings)), timeout_ms=timeout_ms,
                )
                if self.target is not target:
                    return
                if signal == "idle":
                    await self._state(container, "watching")
                    # Even a broken adapter returning immediately must not create a hot loop.
                    await asyncio.sleep(max(0.0, timeout_ms / 1000 - (loop.time() - start)))
                    timeout_ms = 20000
                    continue
                if signal != "changed":
                    await self.stop(container, "blocked" if signal == "blocked" else "fallback")
                    return
                # Coalesce DOM churn. If repeated hints turn out to be redraws,
                # progressively space out rereads without polling or calling AI.
                await asyncio.sleep(0.25 * 2 ** min(4, self._quiet_signals))
                if self.target is target:
                    self.pending = True
                    await self._state(container, "pending")
                    self.kick(container)
                return
        except Exception as exc:
            logger.warning("BOSS passive wait unavailable (%s)", type(exc).__name__)
            if self.target is target:
                await self.stop(container, "fallback")

    async def readback(self, container: Any, target: WatchTarget, **kwargs: Any) -> Any:
        """Cancel only read-only CLI work on takeover, never an in-flight send/receipt."""
        if self.target is not target or not target.accepts_control(container):
            return None
        self._readback = asyncio.create_task(container.boss_adapter.scan_conversations(**kwargs))
        try:
            return await self._readback
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or self.target is target:
                raise
            return None
        finally:
            self._readback = None

    def kick(self, container: Any) -> None:
        if (not self.pending or container.boss_sync.is_syncing
                or (self._dispatch and not self._dispatch.done())
                or container.campaign_orchestrator.running_campaign_ids()
                or container.browser_control.status != "idle"):
            return
        self._dispatch = asyncio.create_task(self.consume(container))
        # A second change may have arrived while the first turn was waiting
        # on an AI reply/receipt. Its dispatch cannot start until teardown ends.
        self._dispatch.add_done_callback(lambda _: self.kick(container))

    async def consume(self, container: Any, *, during_campaign: bool = False) -> dict | None:
        target = self.target
        if not self.pending or not target or container.boss_sync.is_syncing:
            return None
        if not during_campaign and (container.campaign_orchestrator.running_campaign_ids()
                                    or container.browser_control.status != "idle"):
            return None
        self.pending = False
        try:
            async with get_session_factory()() as session:
                result = await container.boss_sync.run_sync(
                    session, container, source="campaign" if during_campaign else "watch", watch_target=target,
                )
            if result["status"] == "busy" and self.target is target:
                self.pending = True
            elif result["status"] == "no_change":
                self._quiet_signals = min(4, self._quiet_signals + 1)
            else:
                self._quiet_signals = 0
            return result
        except Exception as exc:
            logger.warning("BOSS hint sync failed (%s)", type(exc).__name__)
            if self.target is target:
                await self.stop(container, "fallback")
            return None

