"""Event bus, WebSocket hub, Windows native Toast notifier, and pluggable Notifier base class."""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket
from pydantic import BaseModel, Field

from app.llm.pii_scrubber import PIIScrubber

logger = logging.getLogger(__name__)


class NotificationEvent(BaseModel):
    """Real-time event pushed to WebSocket subscribers and desktop/external notifiers."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: str
    level: str = "info"  # info | success | warning | error | hitl
    title: str
    message: str
    payload: dict[str, Any] = Field(default_factory=dict)
    requires_desktop_alert: bool = False
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class Notifier(ABC):
    """Pluggable external notification channel interface (Windows Toast, Feishu, WeChat, Email)."""

    name: str = "base"
    display_name: str = "Base Notifier"
    configured: bool = False
    coming_soon: bool = False

    def __init__(self, *, enabled: bool = False) -> None:
        self.enabled = enabled

    @abstractmethod
    async def send(self, event: NotificationEvent) -> bool:
        """Deliver a notification event. Returns True if dispatched."""

    def descriptor(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "configured": self.configured,
            "coming_soon": self.coming_soon,
        }


class WindowsToastNotifier(Notifier):
    """Windows native toast notifications via winotify (non-blocking)."""

    name = "windows_toast"
    display_name = "Windows 桌面通知"
    configured = sys.platform == "win32"
    coming_soon = False

    def __init__(self, *, enabled: bool = True, app_id: str = "AutoResume") -> None:
        super().__init__(enabled=enabled)
        self.app_id = app_id

    def _send_sync(self, title: str, message: str) -> bool:
        if sys.platform != "win32":
            return False
        try:
            from winotify import Notification  # type: ignore[import-untyped]

            toast = Notification(app_id=self.app_id, title=title[:100], msg=message[:240])
            toast.show()
            return True
        except Exception as exc:  # pragma: no cover - OS toast environment dependent
            logger.debug("Windows toast skipped: %s", exc)
            return False

    async def send(self, event: NotificationEvent) -> bool:
        if not self.enabled or not event.requires_desktop_alert:
            return False
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._send_sync, event.title, event.message),
                timeout=3.0,
            )
        except Exception:
            return False


class FeishuNotifier(Notifier):
    """Pluggable Feishu webhook notifier stub (V2)."""

    name = "feishu"
    display_name = "飞书机器人 Webhook"
    configured = False
    coming_soon = True

    async def send(self, event: NotificationEvent) -> bool:
        return False


class WeChatNotifier(Notifier):
    """Pluggable WeChat / ServerChan notifier stub (V2)."""

    name = "wechat"
    display_name = "微信推送通知"
    configured = False
    coming_soon = True

    async def send(self, event: NotificationEvent) -> bool:
        return False


class EmailNotifier(Notifier):
    """Pluggable SMTP Email notifier stub (V2)."""

    name = "email"
    display_name = "邮件摘要提醒"
    configured = False
    coming_soon = True

    async def send(self, event: NotificationEvent) -> bool:
        return False


class WebSocketHub:
    """Manages active /ws/events connections and broadcasts sanitized JSON events."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._recent_events: list[dict[str, Any]] = []
        self._max_recent = 50

    @property
    def active_count(self) -> int:
        return len(self._connections)

    @property
    def recent_events(self) -> list[dict[str, Any]]:
        return list(self._recent_events)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def broadcast(self, event: NotificationEvent) -> int:
        data = event.model_dump()
        data["type"] = event.event_type
        self._recent_events.append(data)
        if len(self._recent_events) > self._max_recent:
            self._recent_events = self._recent_events[-self._max_recent :]

        async with self._lock:
            sockets = list(self._connections)

        delivered = 0
        dead: list[WebSocket] = []
        for ws in sockets:
            try:
                await ws.send_json(data)
                delivered += 1
            except Exception:
                dead.append(ws)

        if dead:
            async with self._lock:
                for ws in dead:
                    self._connections.discard(ws)
        return delivered


class NotificationCenter:
    """Unified event publisher enforcing PII masking before WebSocket & Notifier fan-out."""

    def __init__(self) -> None:
        self.ws_hub = WebSocketHub()
        self._notifiers: dict[str, Notifier] = {}
        self.register(WindowsToastNotifier(enabled=True))
        self.register(FeishuNotifier(enabled=False))
        self.register(WeChatNotifier(enabled=False))
        self.register(EmailNotifier(enabled=False))

    def register(self, notifier: Notifier) -> None:
        self._notifiers[notifier.name] = notifier

    def set_enabled(self, name: str, enabled: bool) -> None:
        if name in self._notifiers:
            self._notifiers[name].enabled = enabled

    def list_notifiers(self) -> list[dict[str, Any]]:
        return [n.descriptor() for n in self._notifiers.values()]

    async def emit(
        self,
        *,
        event_type: str,
        title: str,
        message: str,
        level: str = "info",
        payload: dict[str, Any] | None = None,
        requires_desktop_alert: bool = False,
        pii_scrubber: PIIScrubber | None = None,
    ) -> NotificationEvent:
        """Sanitize event text/payload so raw PII never reaches WS or OS notifications."""
        scrubber = pii_scrubber or PIIScrubber(auto_detect_regex=True)
        safe_title = scrubber.mask_text(title)
        safe_message = scrubber.mask_text(message)
        safe_payload = scrubber.mask_data(payload or {})

        event = NotificationEvent(
            event_type=event_type,
            level=level,
            title=safe_title,
            message=safe_message,
            payload=safe_payload,
            requires_desktop_alert=requires_desktop_alert,
        )
        await self.ws_hub.broadcast(event)
        for notifier in self._notifiers.values():
            if notifier.enabled:
                try:
                    await notifier.send(event)
                except Exception as exc:
                    logger.debug("Notifier %s error: %s", notifier.name, exc)
        return event
