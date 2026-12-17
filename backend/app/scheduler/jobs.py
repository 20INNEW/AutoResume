"""Shanghai-time BOSS inbox and durable campaign ticks. No automatic portal jobs."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.llm.budget_guard import SHANGHAI_TZ, is_off_peak_time

logger = logging.getLogger(__name__)


class SchedulerManager:
    """Manages AutoResume periodic automation jobs with off-peak awareness."""

    def __init__(
        self,
        *,
        on_boss_tick: Callable[[], Awaitable[Any]] | None = None,
        on_boss_scan: Callable[[], Awaitable[Any]] | None = None,
        on_portal_scan: Callable[[], Awaitable[Any]] | None = None,
        on_portal_discovery: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._scheduler = AsyncIOScheduler(timezone=SHANGHAI_TZ)
        self._on_boss_tick = on_boss_tick
        self._on_boss_scan = on_boss_scan
        self._on_portal_scan = on_portal_scan
        self._on_portal_discovery = on_portal_discovery
        self._portal_off_peak_only = True
        self._auto_discovery_enabled = False
        self._boss_auto_sync_enabled = False
        self._started = False

    async def _run_boss_job(self) -> None:
        if self._on_boss_scan is None or not self._boss_auto_sync_enabled:
            return
        try:
            await self._on_boss_scan()
        except Exception as exc:
            logger.warning("Scheduled boss_incremental_scan error: %s", exc)

    async def _run_portal_scan_job(self) -> None:
        if self._on_portal_scan is None:
            return
        if self._portal_off_peak_only and not is_off_peak_time():
            logger.info("Skipping scheduled portal scan during peak billing hours (off-peak priority enabled).")
            return
        try:
            await self._on_portal_scan()
        except Exception as exc:
            logger.warning("Scheduled portal_off_peak_scan error: %s", exc)

    async def _run_discovery_job(self) -> None:
        if self._on_portal_discovery is None or not self._auto_discovery_enabled:
            return
        try:
            await self._on_portal_discovery()
        except Exception as exc:
            logger.warning("Scheduled auto_portal_discovery error: %s", exc)

    def configure_jobs(self, settings_map: dict[str, Any]) -> None:
        """Register or update periodic schedules from app_settings."""
        boss_minutes = max(1, min(240, int(settings_map.get("boss_scan_interval_minutes", 1))))
        self._boss_auto_sync_enabled = settings_map.get("boss_auto_sync_enabled") is True
        if self._scheduler.get_job("boss_campaign_tick") is None:
            self._scheduler.add_job(
                self._tick, trigger=IntervalTrigger(minutes=1, timezone=SHANGHAI_TZ),
                id="boss_campaign_tick", name="检查已授权 BOSS 任务", replace_existing=True,
                max_instances=1, coalesce=True,
            )
        if self._boss_auto_sync_enabled:
            self._scheduler.add_job(
                self._run_boss_job,
                trigger=IntervalTrigger(minutes=boss_minutes, timezone=SHANGHAI_TZ),
                id="boss_incremental_scan",
                name="Boss直聘增量会话巡检",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        else:
            existing_boss = self._scheduler.get_job("boss_incremental_scan")
            if existing_boss is not None:
                self._scheduler.remove_job("boss_incremental_scan")

    async def _tick(self) -> None:
        if self._on_boss_tick:
            await self._on_boss_tick()

    def start(self, settings_map: dict[str, Any] | None = None) -> None:
        self.configure_jobs(settings_map or {})
        if not self._started:
            self._scheduler.start()
            self._started = True

    def shutdown(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False

    def get_next_run_time(self, job_id: str) -> str | None:
        if not self._started:
            return None
        job = self._scheduler.get_job(job_id)
        if job is None or job.next_run_time is None:
            return None
        return job.next_run_time.isoformat()

    def get_jobs_status(self) -> list[dict[str, Any]]:
        if not self._started:
            return []
        result: list[dict[str, Any]] = []
        for job in self._scheduler.get_jobs():
            result.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
                }
            )
        return result
