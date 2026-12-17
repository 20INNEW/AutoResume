"""Real-time Ego Lite browser control state, live action stream, screenshot tracking, and HITL controls.

Tracks active Agent control over ego-browser (Ego Lite v2.2.1), broadcasts state transitions
over WebSocket (`agent.browser_state`), manages Pause / Resume / Take Over (`handOff`) / Stop
controls, and validates/prunes live screenshots inside `.runtime/screenshots`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from app.browser.ego_runner import default_runtime_dir, mask_sensitive_text

logger = logging.getLogger(__name__)

BrowserControlStatus = Literal["idle", "controlling", "paused", "handed_off", "stopping"]
ActionItemStatus = Literal["running", "ok", "no_change", "paused", "handed_off", "error", "stopped"]

_SAFE_SCREENSHOT_RE = re.compile(r"^[A-Za-z0-9_.-]+\.png$")

_KNOWN_SITE_NAMES: tuple[tuple[str, str], ...] = (
    ("zhipin.com", "Boss直聘"),
    ("jobs.bytedance.com", "字节跳动招聘"),
    ("careers.larksuite.com", "飞书 / 字节招聘"),
    ("job.xiaohongshu.com", "小红书招聘"),
    ("zhaopin.meituan.com", "美团招聘"),
    ("careers.tencent.com", "腾讯招聘"),
    ("join.qq.com", "腾讯校招"),
    ("jobs.mihoyo.com", "米哈游招聘"),
    ("talent.alibaba.com", "阿里巴巴招聘"),
    ("careers.aliyun.com", "阿里云招聘"),
    ("mokahr.com", "Moka 招聘官网"),
    ("italent.cn", "北森招聘官网"),
    ("zhiye.com", "北森招聘官网"),
    ("feishu.cn", "飞书招聘"),
    ("nowcoder.com", "牛客网"),
    ("bilibili.com", "哔哩哔哩招聘"),
    ("career.huawei.com", "华为招聘"),
    ("campus.jd.com", "京东校招"),
)


class AgentControlStoppedError(RuntimeError):
    """Raised internally when the user clicks Stop on the Web Agent Control Bar."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def format_site_label(url: str | None = None, fallback: str = "") -> str:
    """Derive a concise, human-friendly site label from a URL or TaskSpace name."""
    raw_url = (url or "").strip()
    if raw_url:
        host = (urlparse(raw_url).hostname or "").lower().removeprefix("www.")
        if host:
            for suffix, display in _KNOWN_SITE_NAMES:
                if host == suffix or host.endswith("." + suffix):
                    return display
            return host

    fb = (fallback or "").strip()
    if fb:
        low = fb.lower()
        if "boss" in low:
            return "Boss直聘"
        if "portal" in low:
            return "企业网申官网"
        return fb
    return "Ego Lite"


class AgentBrowserController:
    """Singleton state controller coordinating Ego Lite visibility and Pause/TakeOver/Stop controls."""

    def __init__(
        self,
        *,
        screenshots_dir: Path | str | None = None,
        on_state_change: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        max_action_items: int = 40,
        max_live_screenshots: int = 15,
    ) -> None:
        self.screenshots_dir = (
            Path(screenshots_dir)
            if screenshots_dir is not None
            else default_runtime_dir() / "screenshots"
        )
        self._on_state_change = on_state_change
        self._max_action_items = max_action_items
        self._max_live_screenshots = max_live_screenshots

        self._status: BrowserControlStatus = "idle"
        self._space_id: int | None = None
        self._space_name: str = ""
        self._page_label: str = "p1"
        self._current_site: str = ""
        self._current_url: str = ""
        self._current_action: str = ""
        self._tier: str | None = None
        self._campaign_id: str | None = None
        self._task_id: str | None = None
        self._hitl_reason: str | None = None
        self._started_at: str | None = None
        self._updated_at: str | None = None

        self._latest_screenshot_file: str | None = None
        self._latest_screenshot_at: str | None = None
        self._screenshot_seq: int = 0

        self._action_stream: list[dict[str, Any]] = []
        self._session_depth: int = 0
        self._active_step_ids: set[str] = set()
        self._active_procs: set[asyncio.subprocess.Process] = set()

        self._pause_requested: bool = False
        self._stop_requested: bool = False
        self._resume_event: asyncio.Event = asyncio.Event()
        self._resume_event.set()

    def set_emitter(
        self,
        emitter: Callable[[dict[str, Any]], Awaitable[Any]] | None,
    ) -> None:
        self._on_state_change = emitter

    @property
    def status(self) -> BrowserControlStatus:
        return self._status

    @property
    def space_id(self) -> int | None:
        return self._space_id

    @property
    def page_label(self) -> str:
        return self._page_label or "p1"

    @property
    def space_name(self) -> str:
        return self._space_name

    @property
    def current_url(self) -> str:
        return self._current_url

    @property
    def campaign_id(self) -> str | None:
        return self._campaign_id

    @property
    def is_active(self) -> bool:
        return self._status != "idle"

    @property
    def is_paused(self) -> bool:
        return self._pause_requested or self._status == "paused"

    @property
    def is_stopped(self) -> bool:
        return self._stop_requested

    @property
    def has_active_work(self) -> bool:
        return self._session_depth > 0 or bool(self._active_step_ids)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable state snapshot safe for REST and WebSocket delivery."""
        screenshot_url = (
            f"/api/agent/browser/screenshot/{self._latest_screenshot_file}?v={self._screenshot_seq}"
            if self._latest_screenshot_file
            else None
        )
        return {
            "status": self._status,
            "is_active": self._status != "idle",
            "space_id": self._space_id,
            "space_name": self._space_name,
            "page_label": self._page_label,
            "current_site": self._current_site,
            "current_url": self._current_url,
            "current_action": self._current_action,
            "tier": self._tier,
            "campaign_id": self._campaign_id,
            "task_id": self._task_id,
            "hitl_reason": self._hitl_reason,
            "started_at": self._started_at,
            "updated_at": self._updated_at,
            "latest_screenshot_url": screenshot_url,
            "latest_screenshot_at": self._latest_screenshot_at,
            "action_stream": list(self._action_stream),
            "can_pause": self._status == "controlling",
            "can_resume": self._status in ("paused", "handed_off"),
            "can_handoff": self._status in ("controlling", "paused"),
            "can_stop": self._status in ("controlling", "paused", "handed_off"),
        }

    async def _emit(self) -> dict[str, Any]:
        snap = self.snapshot()
        if self._on_state_change is not None:
            try:
                await self._on_state_change(snap)
            except Exception as exc:
                logger.debug("AgentBrowserController emitter error: %s", exc)
        return snap

    def _append_action_item(
        self,
        *,
        action: str,
        site: str = "",
        url: str = "",
        tier: str | None = None,
        status: ActionItemStatus = "running",
        detail: str = "",
        duration_ms: int | None = None,
        pii_scrubber: Any | None = None,
    ) -> str:
        item_id = uuid.uuid4().hex[:12]
        entry = {
            "id": item_id,
            "timestamp": _utc_now_iso(),
            "site": site or self._current_site or format_site_label(url, self._space_name),
            "url": mask_sensitive_text(url or self._current_url, pii_scrubber),
            "action": mask_sensitive_text(action, pii_scrubber)[:220],
            "tier": tier or self._tier,
            "status": status,
            "detail": mask_sensitive_text(detail, pii_scrubber)[:260] if detail else "",
            "duration_ms": duration_ms,
        }
        self._action_stream.insert(0, entry)
        if len(self._action_stream) > self._max_action_items:
            self._action_stream = self._action_stream[: self._max_action_items]
        return item_id

    def _update_action_item(
        self,
        item_id: str,
        *,
        status: ActionItemStatus | None = None,
        site: str | None = None,
        url: str | None = None,
        detail: str | None = None,
        duration_ms: int | None = None,
        pii_scrubber: Any | None = None,
    ) -> None:
        for item in self._action_stream:
            if item["id"] == item_id:
                if status is not None:
                    item["status"] = status
                if site:
                    item["site"] = site
                if url:
                    item["url"] = mask_sensitive_text(url, pii_scrubber)
                if detail is not None:
                    item["detail"] = mask_sensitive_text(detail, pii_scrubber)[:260]
                if duration_ms is not None:
                    item["duration_ms"] = duration_ms
                break

    def register_process(self, proc: asyncio.subprocess.Process) -> None:
        self._active_procs.add(proc)

    def unregister_process(self, proc: asyncio.subprocess.Process) -> None:
        self._active_procs.discard(proc)

    def allocate_live_screenshot_path(self, prefix: str = "live") -> Path:
        """Allocate a safe absolute PNG path inside `screenshots_dir` for live drawer capture."""
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix) or "live"
        return (self.screenshots_dir / f"{safe_prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.png").resolve()

    def resolve_screenshot_file(self, filename: str) -> Path | None:
        """Strictly resolve a screenshot filename inside `screenshots_dir` (rejects path traversal)."""
        clean = (filename or "").strip()
        if not _SAFE_SCREENSHOT_RE.match(clean):
            return None
        base_dir = self.screenshots_dir.resolve()
        candidate = (base_dir / clean).resolve()
        try:
            candidate.relative_to(base_dir)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def _prune_old_live_screenshots(self) -> None:
        try:
            base_dir = self.screenshots_dir.resolve()
            if not base_dir.is_dir():
                return
            live_files = sorted(
                (p for p in base_dir.glob("live_*.png") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for stale in live_files[self._max_live_screenshots :]:
                if stale.name == self._latest_screenshot_file:
                    continue
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception:
            pass

    async def record_screenshot(self, path: Path | str | None) -> bool:
        """Register a captured screenshot if it exists inside `screenshots_dir`."""
        if not path:
            return False
        try:
            resolved = Path(str(path)).resolve()
            base_dir = self.screenshots_dir.resolve()
            resolved.relative_to(base_dir)
            if not resolved.is_file() or not _SAFE_SCREENSHOT_RE.match(resolved.name):
                return False
        except (ValueError, OSError):
            return False

        self._latest_screenshot_file = resolved.name
        self._latest_screenshot_at = _utc_now_iso()
        self._screenshot_seq += 1
        self._updated_at = self._latest_screenshot_at
        self._prune_old_live_screenshots()
        await self._emit()
        return True

    async def wait_if_paused(self) -> None:
        """Block cleanly while paused; raise `AgentControlStoppedError` when stopped."""
        if self._stop_requested and (self._session_depth > 0 or self._status != "idle"):
            raise AgentControlStoppedError("Agent 控制已停止")
        if self._pause_requested or not self._resume_event.is_set():
            await self._resume_event.wait()
            if self._stop_requested:
                raise AgentControlStoppedError("Agent 控制已停止")

    @asynccontextmanager
    async def session(
        self,
        *,
        action: str,
        site: str = "",
        url: str = "",
        tier: str | None = None,
        space_name: str = "",
        space_id: int | None = None,
        campaign_id: str | None = None,
        task_id: str | None = None,
        pii_scrubber: Any | None = None,
    ):
        """Hold active controlling status across multi-step browser + LLM orchestration rounds."""
        is_outer = self._session_depth == 0
        self._session_depth += 1

        if is_outer and self._status == "idle":
            self._stop_requested = False
            self._pause_requested = False
            self._resume_event.set()
            self._action_stream = []
            self._latest_screenshot_file = None
            self._latest_screenshot_at = None
            self._started_at = _utc_now_iso()
            self._hitl_reason = None

        if not self._stop_requested and self._status not in ("paused", "handed_off"):
            self._status = "controlling"
        if space_id is not None:
            self._space_id = space_id
        if space_name:
            self._space_name = space_name
        if url:
            self._current_url = mask_sensitive_text(url, pii_scrubber)
        resolved_site = site or format_site_label(url or self._current_url, space_name or self._space_name)
        if resolved_site:
            self._current_site = resolved_site
        if action:
            self._current_action = mask_sensitive_text(action, pii_scrubber)[:220]
        if tier:
            self._tier = tier
        if campaign_id is not None:
            self._campaign_id = campaign_id
        if task_id is not None:
            self._task_id = task_id
        self._updated_at = _utc_now_iso()
        await self._emit()

        try:
            yield self
        finally:
            self._session_depth = max(0, self._session_depth - 1)
            if self._session_depth == 0 and not self._active_step_ids:
                # Stay visible when paused or handed off to human; hide automatically when done/stopped.
                if self._status not in ("paused", "handed_off"):
                    await self._transition_to_idle()

    async def update_activity(
        self,
        *,
        action: str,
        site: str | None = None,
        url: str | None = None,
        tier: str | None = None,
        detail: str = "",
        append_log: bool = True,
        pii_scrubber: Any | None = None,
    ) -> None:
        """Update the current visible site/action text without opening a new subprocess step."""
        if self._status == "idle":
            return
        if url:
            self._current_url = mask_sensitive_text(url, pii_scrubber)
        if site or url:
            self._current_site = site or format_site_label(self._current_url, self._space_name)
        if tier:
            self._tier = tier
        self._current_action = mask_sensitive_text(action, pii_scrubber)[:220]
        self._updated_at = _utc_now_iso()
        if append_log:
            self._append_action_item(
                action=self._current_action,
                site=self._current_site,
                url=self._current_url,
                tier=self._tier,
                status="ok",
                detail=detail,
                pii_scrubber=pii_scrubber,
            )
        await self._emit()

    async def begin_step(
        self,
        *,
        action: str,
        url: str = "",
        site: str = "",
        space_id: int | None = None,
        space_name: str = "",
        page_label: str | None = None,
        tier: str | None = None,
        pii_scrubber: Any | None = None,
    ) -> str:
        """Mark the start of a live Ego Lite browser script step."""
        if self._status == "idle":
            self._stop_requested = False
            self._pause_requested = False
            self._resume_event.set()
            self._action_stream = []
            self._latest_screenshot_file = None
            self._latest_screenshot_at = None
            self._started_at = _utc_now_iso()
            self._hitl_reason = None

        if not self._stop_requested and self._status not in ("paused", "handed_off"):
            self._status = "controlling"
        if space_id is not None:
            self._space_id = space_id
        if space_name:
            self._space_name = space_name
        if page_label:
            self._page_label = page_label
        if url:
            self._current_url = mask_sensitive_text(url, pii_scrubber)
        self._current_site = site or format_site_label(
            url or self._current_url, space_name or self._space_name
        )
        self._current_action = mask_sensitive_text(action, pii_scrubber)[:220]
        if tier:
            self._tier = tier
        self._updated_at = _utc_now_iso()

        step_id = self._append_action_item(
            action=self._current_action,
            site=self._current_site,
            url=self._current_url,
            tier=self._tier,
            status="running",
            pii_scrubber=pii_scrubber,
        )
        self._active_step_ids.add(step_id)
        await self._emit()
        return step_id

    async def finish_step(
        self,
        step_id: str,
        *,
        status: ActionItemStatus = "ok",
        space_id: int | None = None,
        page_label: str | None = None,
        url: str = "",
        detail: str = "",
        duration_ms: int | None = None,
        screenshot_path: Path | str | None = None,
        pii_scrubber: Any | None = None,
    ) -> None:
        """Mark a browser step completed and auto-hide to idle if no parent session remains."""
        self._active_step_ids.discard(step_id)
        if space_id is not None:
            self._space_id = space_id
        if page_label:
            self._page_label = page_label
        if url:
            self._current_url = mask_sensitive_text(url, pii_scrubber)
            self._current_site = format_site_label(self._current_url, self._space_name)
        self._updated_at = _utc_now_iso()

        self._update_action_item(
            step_id,
            status=status,
            site=self._current_site,
            url=self._current_url,
            detail=detail,
            duration_ms=duration_ms,
            pii_scrubber=pii_scrubber,
        )

        if screenshot_path:
            await self.record_screenshot(screenshot_path)

        if self._session_depth == 0 and not self._active_step_ids:
            if self._status not in ("paused", "handed_off"):
                await self._transition_to_idle()
                return

        await self._emit()

    async def mark_handed_off(
        self,
        *,
        reason: str = "manual_intervention",
        message: str = "已移交 Ego Lite 控制权给你，请在浏览器完成后点击「归还 Agent」。",
        space_id: int | None = None,
        page_label: str | None = None,
        url: str = "",
        screenshot_path: Path | str | None = None,
        pii_scrubber: Any | None = None,
    ) -> dict[str, Any]:
        """Transition into visible `handed_off` state after `task.handOff()`."""
        if self._started_at is None:
            self._started_at = _utc_now_iso()
        self._pause_requested = True
        self._resume_event.clear()
        self._status = "handed_off"
        self._tier = "HITL"
        self._hitl_reason = reason
        if space_id is not None:
            self._space_id = space_id
        if page_label:
            self._page_label = page_label
        if url:
            self._current_url = mask_sensitive_text(url, pii_scrubber)
            self._current_site = format_site_label(self._current_url, self._space_name)
        elif not self._current_site:
            self._current_site = format_site_label(self._current_url, self._space_name)
        self._current_action = mask_sensitive_text(message, pii_scrubber)[:220]
        self._updated_at = _utc_now_iso()

        self._append_action_item(
            action="已移交控制权 (task.handOff)",
            site=self._current_site,
            url=self._current_url,
            tier="HITL",
            status="handed_off",
            detail=self._current_action,
            pii_scrubber=pii_scrubber,
        )
        if screenshot_path:
            await self.record_screenshot(screenshot_path)
            return self.snapshot()
        return await self._emit()

    async def request_pause(self, *, message: str = "已暂停 Agent 操控，可继续、接管或停止。") -> dict[str, Any]:
        """Pause active browser automation cleanly at the next step gate."""
        if self._status == "idle":
            return self.snapshot()
        self._pause_requested = True
        self._resume_event.clear()
        self._status = "paused"
        self._current_action = message
        self._updated_at = _utc_now_iso()
        self._append_action_item(
            action="用户已暂停 Agent 控制",
            site=self._current_site,
            url=self._current_url,
            tier=self._tier,
            status="paused",
            detail=message,
        )
        return await self._emit()

    async def request_resume(
        self,
        *,
        has_pending_work: bool = False,
        message: str = "已恢复 Agent 操控 Ego Lite。",
    ) -> dict[str, Any]:
        """Release pause gate / reclaim state; returns to idle if no pending execution remains."""
        self._pause_requested = False
        self._stop_requested = False
        self._hitl_reason = None
        self._updated_at = _utc_now_iso()

        still_running = has_pending_work or self._session_depth > 0 or bool(self._active_step_ids)
        if still_running:
            self._status = "controlling"
            self._current_action = message
            self._append_action_item(
                action="恢复 Agent 自动操控",
                site=self._current_site,
                url=self._current_url,
                tier=self._tier,
                status="ok",
                detail=message,
            )
            self._resume_event.set()
            return await self._emit()

        self._resume_event.set()
        return await self._transition_to_idle()

    async def terminate_active_processes(self) -> int:
        """Kill any currently running ego-browser subprocesses tracked by this controller."""
        killed = 0
        for proc in list(self._active_procs):
            try:
                if proc.returncode is None:
                    proc.kill()
                    killed += 1
            except Exception:
                pass
        return killed

    async def request_stop(self, *, message: str = "用户已停止 Agent 操控。") -> dict[str, Any]:
        """Stop all active browser automation immediately and collapse back to idle."""
        if self._status == "idle" and not self._active_procs and not self.has_active_work:
            return self.snapshot()

        self._stop_requested = True
        self._pause_requested = False
        self._status = "stopping"
        self._current_action = message
        self._updated_at = _utc_now_iso()
        self._resume_event.set()

        await self.terminate_active_processes()
        self._append_action_item(
            action="用户已停止 Agent 控制",
            site=self._current_site,
            url=self._current_url,
            tier=self._tier,
            status="stopped",
            detail=message,
        )
        await self._emit()
        return await self._transition_to_idle(preserve_stop_flag=self.has_active_work)

    async def clear_handoff_if_idle(self) -> dict[str, Any]:
        """Clear a lingering handed_off banner when user resolves/cancels the HITL task elsewhere."""
        if self._status == "handed_off" and self._session_depth == 0 and not self._active_step_ids:
            self._pause_requested = False
            self._stop_requested = False
            self._hitl_reason = None
            self._resume_event.set()
            return await self._transition_to_idle()
        return self.snapshot()

    async def _transition_to_idle(self, *, preserve_stop_flag: bool = False) -> dict[str, Any]:
        self._status = "idle"
        self._current_action = ""
        self._tier = None
        self._hitl_reason = None
        self._campaign_id = None
        self._task_id = None
        self._started_at = None
        self._updated_at = _utc_now_iso()
        self._pause_requested = False
        if not preserve_stop_flag and self._session_depth == 0 and not self._active_step_ids:
            self._stop_requested = False
        self._resume_event.set()
        return await self._emit()


__all__ = [
    "ActionItemStatus",
    "AgentBrowserController",
    "AgentControlStoppedError",
    "BrowserControlStatus",
    "format_site_label",
]
