"""WebSocket /ws/events real-time event stream endpoint."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter(tags=["ws"])


@router.websocket("/ws/events")
async def ws_events_endpoint(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    if origin and origin not in websocket.app.state.allowed_origins and origin != f"http://{websocket.headers.get('host')}":
        await websocket.close(code=1008)
        return
    container = websocket.app.state.container
    notifier = container.notifier
    await notifier.ws_hub.connect(websocket)
    try:
        browser_snapshot = container.browser_control.snapshot()
        await websocket.send_json(
            {
                "id": "ws-welcome",
                "type": "system.connected",
                "event_type": "system.connected",
                "level": "info",
                "title": "实时事件通道已连接",
                "message": "AutoResume WebSocket 实时推送已就绪。",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "payload": {
                    "active_clients": notifier.ws_hub.active_count,
                    "browser_control": browser_snapshot,
                },
            }
        )
        while True:
            raw_text = await websocket.receive_text()
            if raw_text.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            try:
                data = json.loads(raw_text)
                if isinstance(data, dict) and data.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        await notifier.ws_hub.disconnect(websocket)
    except Exception:
        await notifier.ws_hub.disconnect(websocket)
