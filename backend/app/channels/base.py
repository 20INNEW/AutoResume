"""Pluggable recruitment channel abstraction (V1: Boss直聘 + Career Portals; V2: 猎聘/智联)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.browser.contracts import (
    BossApplyResult,
    BossChatScanResult,
    ChannelSearchResult,
    FormFillOutcome,
    PortalProgressSnapshot,
)


class ChannelAdapter(ABC):
    """Abstract base class for recruitment channels.

    V2 channels such as Liepin (`liepin`) and Zhilian (`zhilian`) can be added
    simply by subclassing `ChannelAdapter` and registering an instance with
    `ChannelRegistry`.
    """

    supports_job_search: bool = False
    supports_auto_apply: bool = False
    supports_chat_sync: bool = False
    supports_progress_scan: bool = False

    @property
    @abstractmethod
    def channel_name(self) -> str:
        """Stable machine identifier (e.g. 'boss', 'portal', 'liepin', 'zhilian')."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-friendly Chinese channel display label."""

    async def search_jobs(
        self,
        query: str,
        *,
        city: str = "",
        limit: int = 20,
        filters: dict[str, Any] | None = None,
        space_id: int | None = None,
    ) -> ChannelSearchResult:
        raise NotImplementedError(f"Channel '{self.channel_name}' does not support job search.")

    async def apply(
        self,
        *,
        job_url: str,
        profile: dict[str, Any],
        resume_path: str | None = None,
        greeting: str | None = None,
        require_submit_confirm: bool = True,
        space_id: int | None = None,
    ) -> FormFillOutcome | BossApplyResult:
        raise NotImplementedError(f"Channel '{self.channel_name}' does not support auto-apply.")

    async def scan_conversations(
        self,
        *,
        last_list_hash: str | None = None,
        known_msg_hashes: dict[str, str] | None = None,
        space_id: int | None = None,
    ) -> BossChatScanResult:
        raise NotImplementedError(
            f"Channel '{self.channel_name}' does not support conversation scanning."
        )

    async def scan_progress(
        self,
        *,
        target_url: str,
        last_dom_hash: str | None = None,
        company_name: str = "",
        space_id: int | None = None,
    ) -> PortalProgressSnapshot:
        raise NotImplementedError(f"Channel '{self.channel_name}' does not support progress scan.")

    @abstractmethod
    async def check_health(self) -> dict[str, Any]:
        """Return non-intrusive channel health and browser availability status."""


class ChannelRegistry:
    """In-memory registry for discovering and resolving pluggable channel adapters."""

    def __init__(self) -> None:
        self._adapters: dict[str, ChannelAdapter] = {}

    def register(self, adapter: ChannelAdapter) -> None:
        self._adapters[adapter.channel_name] = adapter

    def unregister(self, channel_name: str) -> None:
        self._adapters.pop(channel_name, None)

    def get(self, channel_name: str) -> ChannelAdapter | None:
        return self._adapters.get(channel_name)

    def require(self, channel_name: str) -> ChannelAdapter:
        adapter = self._adapters.get(channel_name)
        if adapter is None:
            raise KeyError(f"Channel adapter '{channel_name}' is not registered.")
        return adapter

    def list_channels(self) -> list[dict[str, Any]]:
        return [
            {
                "channel_name": a.channel_name,
                "display_name": a.display_name,
                "supports_job_search": a.supports_job_search,
                "supports_auto_apply": a.supports_auto_apply,
                "supports_chat_sync": a.supports_chat_sync,
                "supports_progress_scan": a.supports_progress_scan,
            }
            for a in self._adapters.values()
        ]

    def __contains__(self, channel_name: str) -> bool:
        return channel_name in self._adapters


__all__ = ["ChannelAdapter", "ChannelRegistry"]
