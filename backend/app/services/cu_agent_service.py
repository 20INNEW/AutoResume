"""Autonomous Multimodal Computer Use (CU) Agent powered by DeepSeek-V4.1-Flash + Ego Lite CUAToolkit.

Executes arbitrary browser goals requested by the user (e.g., disabling Boss直聘 default greeting,
changing portal preferences, checking custom website UI) via an observe -> think -> act -> verify
tool-calling loop with smart Vision screenshot attachment, dynamic reasoning escalation,
BudgetGuard enforcement, PIIScrubber protection, real-time AgentBrowserController integration,
and live `cu_task` chat card + WebSocket streaming.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import json
import logging
from pathlib import Path
from typing import Any, Literal
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CandidateProfile, ChatMessage
from app.db.session import get_session_factory
from app.llm.budget_guard import BudgetExceededError
from app.llm.deepseek_gateway import build_vision_user_message
from app.llm.pii_scrubber import PIIScrubber
from app.services.chat_service import append_chat_message, serialize_chat_message

logger = logging.getLogger(__name__)

CuTaskStatus = Literal["running", "completed", "handed_off", "stopped", "failed"]
CuStepStatus = Literal["running", "ok", "error", "handed_off"]

DEFAULT_CUA_MAX_STEPS = 16
MAX_TOOL_SNAPSHOT_CHARS = 7000
MAX_RETAINED_VISION_IMAGES = 2

CUA_SYSTEM_PROMPT = """你是 AutoResume 的自主 Computer Use（电脑/浏览器操控）Agent，正在本机真实 Chromium 浏览器（Ego Lite）中帮用户完成网页操作任务。

工作原则（严格遵守）：
1. 观察优先：每次交互先通过 `open_url` 或 `observe_page` 读取页面语义树（含 `@ref` 引用）、当前 `page_label`、`tabs` 列表与 `viewport` 尺寸；优先使用语义定位 `click_element("@ref")` 和 `fill_text("@ref", text)`，快速且精准。
2. 智能多模态视觉与精准坐标：当页面包含自定义开关（Toggle/Switch）、图标按钮、弹窗遮罩、找不到明确 `@ref`，或语义点击未生效时，立刻调用 `observe_page(include_screenshot=True)` 或 `click_element(..., include_screenshot=True)` 查看高清截图，必要时用 `mouse_click(x, y, label)` 点击坐标。注意：`mouse_click(x, y)` 严格使用工具返回的 `viewport`（`width × height`）CSS 像素坐标系，切勿盲猜 1280×720！
3. 多标签页感知：点击链接/设置按钮打开新标签页时，工具会自动切换到新标签页并在返回的 `page_label`、`url`、`tabs` 中体现；如需返回之前的标签页，请调用 `switch_tab(tab_label)`。
4. 零幻觉核验：严禁在未实际观察到网页状态变更前就宣称任务成功！在调用 `finish_task(success=true)` 前，务必通过最新快照或截图（`observe_page(include_screenshot=True)`）确认目标设置/开关/操作已真实生效。若页面不支持该操作或受阻，请诚实调用 `finish_task(success=false, summary="...")`。
5. 绝对安全红线：遇到登录墙、微信/APP 扫码、图形/滑块验证码、二次验证（2FA）或任何敏感资金/隐私授权确认时，严禁尝试点击绕过或破解，必须立即调用 `hand_off_to_user(reason, message)` 把浏览器控制权移交给用户处理。
6. 精炼可读的步骤标签：每次调用 `click_element` / `mouse_click` 时提供简洁中文 `label`（3-8 字），方便用户实时在界面看到你的每一步操作。
7. Boss直聘常见入口提示：打招呼语/通知设置页的真实地址是 `https://www.zhipin.com/web/geek/notify-set?ka=notify-set`（左侧菜单含「设置打招呼语」开关），也可从 `https://www.zhipin.com/web/geek/chat` 聊天页点击「常 / 常用语」->「设置」打开新标签页进入。"""

CUA_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "在 Ego Lite 浏览器中打开指定网页 URL，返回页面标题、语义快照（@ref）以及可选高清截图。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要打开的完整 HTTP/HTTPS 网页地址。"},
                    "include_screenshot": {
                        "type": "boolean",
                        "description": "是否同时截取当前视口高清截图用于视觉识别（默认 false）。",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "observe_page",
            "description": "读取当前页面的 URL、标题和可交互元素语义快照（@ref）；需要视觉看图确认开关/图标/弹窗时设置 include_screenshot=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_screenshot": {
                        "type": "boolean",
                        "description": "是否附带高清截图用于多模态视觉识别（确认开关状态或找坐标时设为 true）。",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["viewport", "full_page", "subtree"],
                        "description": "快照范围，默认 viewport。",
                    },
                    "subtree_ref": {
                        "type": "string",
                        "description": "当 scope='subtree' 时指定根节点 @ref。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_element",
            "description": "点击页面上的语义元素（优先使用 snapshot 返回的 @ref，也支持 CSS 选择器或可见文本）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "目标元素标识：@ref（如 @e12）、CSS 选择器或按钮可见文本。",
                    },
                    "label": {
                        "type": "string",
                        "description": "简短操作描述（3-8字），例如「点击设置图标」「关闭默认招呼语」。",
                    },
                    "include_screenshot": {
                        "type": "boolean",
                        "description": "点击后是否立即截取页面截图用于核验视觉状态变化。",
                    },
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_click",
            "description": "按视口像素坐标 (x, y) 执行真实鼠标点击，适用于视觉截图中的开关、图标或无 @ref 的自绘控件；会自动返回点击后截图。",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "视口水平像素坐标 X。"},
                    "y": {"type": "number", "description": "视口垂直像素坐标 Y。"},
                    "label": {
                        "type": "string",
                        "description": "简短操作描述（3-8字），例如「关闭打招呼开关」。",
                    },
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fill_text",
            "description": "在指定输入框（@ref 或 CSS 选择器）中填入文本，可选回车提交。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "输入框 @ref 或 CSS 选择器。"},
                    "text": {"type": "string", "description": "要输入的文本内容。"},
                    "press_enter": {"type": "boolean", "description": "输入后是否按下 Enter 键（默认 false）。"},
                },
                "required": ["target", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_key",
            "description": "发送键盘按键（如 Enter、Escape、Tab、ArrowDown、PageDown）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "按键名称，如 Enter / Escape / Tab。"},
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll_page",
            "description": "上下滚动当前页面（delta_y > 0 向下滚动，< 0 向上滚动）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "delta_y": {"type": "number", "description": "垂直滚动像素量，正数向下、负数向上，如 500 或 -400。"},
                },
                "required": ["delta_y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_tab",
            "description": "切换到当前浏览器工作区中的指定标签页（根据 tabs 列表返回的 label，如 p1、p2），并返回该标签页的 URL、标题、语义快照与可选截图。",
            "parameters": {
                "type": "object",
                "properties": {
                    "tab_label": {
                        "type": "string",
                        "description": "目标标签页标识（如 p1、p2）。",
                    },
                    "include_screenshot": {
                        "type": "boolean",
                        "description": "切换后是否附带高清截图（默认 false）。",
                    },
                },
                "required": ["tab_label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hand_off_to_user",
            "description": "遇到登录墙、扫码、验证码、二次验证或需要用户亲自确认的操作时，立即停止自动化并将 Ego Lite 浏览器移交用户接管。",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "enum": ["login", "captcha", "2fa", "manual_intervention"],
                        "description": "移交原因枚举。",
                    },
                    "message": {
                        "type": "string",
                        "description": "给用户的清晰中文提示，说明需要在 Ego Lite 里完成什么操作。",
                    },
                },
                "required": ["reason", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish_task",
            "description": "当任务已完成并经页面验证，或确认无法继续执行时，结束任务并向用户汇报结果。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "简明、真实的结果总结（仅基于实际观察到的页面状态）。",
                    },
                    "success": {
                        "type": "boolean",
                        "description": "目标是否已验证成功达成。",
                    },
                },
                "required": ["summary", "success"],
            },
        },
    },
]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _infer_space_name(goal: str, start_url: str | None) -> str:
    haystack = f"{goal} {start_url or ''}".lower()
    if any(k in haystack for k in ("zhipin.com", "boss", "打招呼", "招呼语", "直聘")):
        return "autoresume-boss"
    return "autoresume-cua"


def _infer_site_label(goal: str, start_url: str | None) -> str:
    haystack = f"{goal} {start_url or ''}".lower()
    if any(k in haystack for k in ("zhipin.com", "boss", "直聘", "打招呼", "招呼语")):
        return "Boss直聘"
    if start_url:
        try:
            from urllib.parse import urlparse

            host = urlparse(start_url).hostname or ""
            if host:
                return host.removeprefix("www.")
        except Exception:
            pass
    return "Ego Lite"


def _read_image_b64_safe(path_str: str | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    try:
        return base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return None


def _prune_old_vision_images(messages: list[dict[str, Any]], *, max_images: int = MAX_RETAINED_VISION_IMAGES) -> None:
    """Keep only the most recent `max_images` vision user messages to bound token cost."""
    vision_indices: list[int] = []
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), list):
            if any(isinstance(p, dict) and p.get("type") == "image_url" for p in msg["content"]):
                vision_indices.append(idx)
    if len(vision_indices) <= max_images:
        return
    for old_idx in vision_indices[: len(vision_indices) - max_images]:
        parts = messages[old_idx].get("content") or []
        text_parts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text"]
        merged_text = " ".join(t for t in text_parts if t).strip()
        messages[old_idx] = {
            "role": "user",
            "content": f"{merged_text} [历史截图已折叠以节省上下文]".strip(),
        }


def _default_step_label(tool_name: str, args: dict[str, Any]) -> str:
    custom = str(args.get("label") or "").strip()
    if custom:
        return custom[:40]
    if tool_name == "open_url":
        url = str(args.get("url") or "").strip()
        return f"打开页面 {url[:36]}" if url else "打开目标网页"
    if tool_name == "observe_page":
        return "视觉截图观察页面" if args.get("include_screenshot") else "读取页面元素结构"
    if tool_name == "click_element":
        return f"点击元素 {str(args.get('target') or '')[:24]}".strip()
    if tool_name == "mouse_click":
        return f"视觉坐标点击 ({args.get('x')}, {args.get('y')})"
    if tool_name == "fill_text":
        return f"填写输入框 {str(args.get('target') or '')[:20]}".strip()
    if tool_name == "press_key":
        return f"按键 {str(args.get('key') or '')[:16]}".strip()
    if tool_name == "scroll_page":
        dy = args.get("delta_y", 500)
        return "向下滚动页面" if (isinstance(dy, (int, float)) and dy >= 0) else "向上滚动页面"
    if tool_name == "switch_tab":
        tl = str(args.get("tab_label") or "").strip()
        return f"切换至标签页 {tl}".strip()
    if tool_name == "hand_off_to_user":
        return "移交人工接管"
    if tool_name == "finish_task":
        return "完成任务并汇报" if args.get("success", True) else "结束任务"
    return tool_name


def _call_toolkit_kwargs(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Filter optional kwargs (like `page_label`) gracefully for duck-typed or stub toolkits."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in sig.parameters}


def _format_completion_chat_header(record: CuTaskRecord, scrubber: PIIScrubber | None) -> str:
    """Concise 1-line status header above `CuTaskCard` so `card_payload.summary` is never duplicated."""
    goal_clean = scrubber.mask_text(record.goal) if scrubber is not None else record.goal
    if record.status == "completed":
        return f"已完成自主操作：**{goal_clean}**（共 {len(record.steps)} 步，详情与截图见下方卡片）。"
    if record.status == "handed_off":
        return f"自主操作已移交你接管：**{goal_clean}**（请在 Ego Lite 完成验证后继续）。"
    if record.status == "stopped":
        return f"已停止自主操作：**{goal_clean}**。"
    return f"自主操作未完成：**{goal_clean}**（请查看下方卡片了解进度与原因）。"


def _format_viewport_hint(viewport: Any) -> str:
    if isinstance(viewport, dict):
        w = viewport.get("width")
        h = viewport.get("height")
        if w and h:
            return f"，视口={w}×{h} CSS像素"
    return ""


@asynccontextmanager
async def _null_async_ctx():
    yield None


@dataclass
class CuStepRecord:
    """Single executed action inside a Computer Use Agent task."""

    index: int
    tool: str
    label: str
    status: CuStepStatus = "running"
    detail: str = ""
    url: str = ""
    screenshot_url: str | None = None
    timestamp: str = field(default_factory=_utc_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "tool": self.tool,
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "url": self.url,
            "screenshot_url": self.screenshot_url,
            "timestamp": self.timestamp,
        }


@dataclass
class CuTaskRecord:
    """In-memory live state of one autonomous Computer Use task (mirrored to ChatMessage)."""

    cua_task_id: str
    goal: str
    status: CuTaskStatus = "running"
    start_url: str = ""
    space_name: str = "autoresume-cua"
    space_id: int | None = None
    max_steps: int = DEFAULT_CUA_MAX_STEPS
    steps: list[CuStepRecord] = field(default_factory=list)
    summary: str = ""
    final_screenshot_url: str | None = None
    cost_rmb: float = 0.0
    hitl_reason: str | None = None
    error: str | None = None
    chat_message_id: str | None = None
    created_at: str = field(default_factory=_utc_iso)
    updated_at: str = field(default_factory=_utc_iso)

    def to_card_payload(self) -> dict[str, Any]:
        return {
            "cua_task_id": self.cua_task_id,
            "goal": self.goal,
            "status": self.status,
            "start_url": self.start_url,
            "space_name": self.space_name,
            "space_id": self.space_id,
            "step_count": len(self.steps),
            "max_steps": self.max_steps,
            "steps": [s.to_dict() for s in self.steps],
            "summary": self.summary,
            "final_screenshot_url": self.final_screenshot_url,
            "cost_rmb": round(float(self.cost_rmb), 6),
            "hitl_reason": self.hitl_reason,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class CUAgentService:
    """Manages live autonomous DeepSeek-V4.1-Flash + Ego Lite Computer Use tasks."""

    def __init__(self) -> None:
        self._records: dict[str, CuTaskRecord] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel_flags: dict[str, bool] = {}

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        rec = self._records.get(task_id)
        return rec.to_card_payload() if rec is not None else None

    def running_task_ids(self) -> list[str]:
        return [
            tid
            for tid, task in list(self._tasks.items())
            if task is not None and not task.done()
        ]

    def is_cancelled(self, task_id: str) -> bool:
        return bool(self._cancel_flags.get(task_id, False))

    async def shutdown(self) -> None:
        for tid in list(self._cancel_flags):
            self._cancel_flags[tid] = True
        pending = [t for t in list(self._tasks.values()) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    async def stop_task(
        self,
        task_id: str,
        container: Any | None = None,
        *,
        reason: str = "用户手动停止了自主浏览器操作。",
    ) -> dict[str, Any] | None:
        rec = self._records.get(task_id)
        if rec is None:
            return None

        self._cancel_flags[task_id] = True
        if rec.status == "running":
            rec.status = "stopped"
            rec.summary = reason
            rec.updated_at = _utc_iso()

        # Unblock browser_control if this CUA task owns the active session
        browser_ctrl = getattr(container, "browser_control", None) if container is not None else None
        if browser_ctrl is not None and browser_ctrl.snapshot().get("task_id") == task_id:
            try:
                await browser_ctrl.request_stop(message=reason)
            except Exception as exc:
                logger.debug("Stop browser_control for CUA task %s skipped: %s", task_id, exc)

        bg = self._tasks.get(task_id)
        if bg is not None and not bg.done():
            bg.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(bg, return_exceptions=True), timeout=2.0)
            except asyncio.TimeoutError:
                pass

        await self._sync_chat_message_and_broadcast(
            rec,
            container=container,
            event_type="cu_agent_completed",
            scrubber=None,
        )
        return rec.to_card_payload()

    async def stop_all_running(
        self,
        container: Any | None = None,
        *,
        reason: str = "用户从顶部实时控制条停止了自主浏览器操作。",
    ) -> list[str]:
        stopped_ids: list[str] = []
        for tid in list(self.running_task_ids()):
            await self.stop_task(tid, container=container, reason=reason)
            stopped_ids.append(tid)
        return stopped_ids

    async def mark_running_handed_off(
        self,
        container: Any | None = None,
        *,
        reason: str = "用户已一键接管 Ego Lite 浏览器，自主操作已暂停。",
    ) -> list[str]:
        handed_ids: list[str] = []
        for tid in list(self.running_task_ids()):
            rec = self._records.get(tid)
            self._cancel_flags[tid] = True
            if rec is not None and rec.status == "running":
                rec.status = "handed_off"
                rec.hitl_reason = reason
                rec.summary = reason
                rec.updated_at = _utc_iso()
            bg = self._tasks.get(tid)
            if bg is not None and not bg.done():
                bg.cancel()
                try:
                    await asyncio.wait_for(asyncio.gather(bg, return_exceptions=True), timeout=1.5)
                except asyncio.TimeoutError:
                    pass
            if rec is not None:
                await self._sync_chat_message_and_broadcast(
                    rec,
                    container=container,
                    event_type="cu_agent_completed",
                    scrubber=None,
                )
            handed_ids.append(tid)
        return handed_ids

    async def start_task(
        self,
        session: AsyncSession,
        *,
        goal: str,
        container: Any,
        start_url: str | None = None,
        space_name: str | None = None,
        max_steps: int = DEFAULT_CUA_MAX_STEPS,
        attach_chat_card: bool = True,
        chat_message_id: str | None = None,
        initial_reply_text: str | None = None,
        run_inline: bool = False,
    ) -> dict[str, Any]:
        """Create a live CUA task record, attach an assistant `cu_task` chat card, and launch loop."""
        profile_rows = (await session.execute(select(CandidateProfile))).scalars().all()
        scrubber = PIIScrubber.from_profile_rows(profile_rows, auto_detect_regex=True)

        clean_goal = scrubber.mask_text((goal or "").strip())
        clean_start_url = (start_url or "").strip()
        resolved_space = (space_name or "").strip() or _infer_space_name(clean_goal, clean_start_url)
        bounded_max_steps = max(1, min(24, int(max_steps or DEFAULT_CUA_MAX_STEPS)))

        task_id = str(uuid.uuid4())
        record = CuTaskRecord(
            cua_task_id=task_id,
            goal=clean_goal,
            status="running",
            start_url=clean_start_url,
            space_name=resolved_space,
            max_steps=bounded_max_steps,
            summary=f"正在启动自主浏览器操作：{clean_goal}",
            chat_message_id=chat_message_id,
        )
        self._records[task_id] = record
        self._cancel_flags[task_id] = False

        chat_msg_serialized: dict[str, Any] | None = None
        if attach_chat_card and not chat_message_id:
            content_text = (initial_reply_text or f"好的，我立刻在 Ego Lite 中为你执行：**{clean_goal}**。").strip()
            msg = await append_chat_message(
                session,
                role="assistant",
                content=content_text,
                card_type="cu_task",
                card_payload=record.to_card_payload(),
                notifier=getattr(container, "notifier", None),
                pii_scrubber=scrubber,
            )
            record.chat_message_id = msg.id
            chat_msg_serialized = serialize_chat_message(msg)
        elif chat_message_id:
            existing_msg = await session.get(ChatMessage, chat_message_id)
            if existing_msg is not None:
                existing_msg.card_type = "cu_task"
                existing_msg.card_payload_json = json.dumps(record.to_card_payload(), ensure_ascii=False)
                await session.commit()
                await session.refresh(existing_msg)
                chat_msg_serialized = serialize_chat_message(existing_msg)

        if run_inline:
            await self._run_loop(task_id, container)
            if record.chat_message_id:
                refreshed = await session.get(ChatMessage, record.chat_message_id)
                if refreshed is not None:
                    await session.refresh(refreshed)
                    chat_msg_serialized = serialize_chat_message(refreshed)
            return {
                "started": True,
                "task": record.to_card_payload(),
                "chat_message": chat_msg_serialized,
            }

        bg = asyncio.create_task(self._run_loop(task_id, container))
        self._tasks[task_id] = bg
        return {
            "started": True,
            "task": record.to_card_payload(),
            "chat_message": chat_msg_serialized,
        }

    async def _sync_chat_message_and_broadcast(
        self,
        record: CuTaskRecord,
        *,
        container: Any | None,
        event_type: Literal["cu_agent_step", "cu_agent_completed"],
        scrubber: PIIScrubber | None,
        latest_step: CuStepRecord | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        """Persist latest `cu_task` payload onto linked ChatMessage and emit WS event."""
        record.updated_at = _utc_iso()
        raw_payload = record.to_card_payload()
        safe_payload = scrubber.mask_data(raw_payload) if scrubber is not None else raw_payload

        # Update ChatMessage in SQLite (keep 1-line header distinct from `card_payload.summary` to avoid UI duplication)
        if record.chat_message_id:
            completed_header = (
                _format_completion_chat_header(record, scrubber)
                if event_type == "cu_agent_completed"
                else None
            )
            try:
                if session is not None:
                    msg = await session.get(ChatMessage, record.chat_message_id)
                    if msg is not None:
                        msg.card_type = "cu_task"
                        msg.card_payload_json = json.dumps(safe_payload, ensure_ascii=False)
                        if completed_header:
                            msg.content = completed_header
                        await session.commit()
                else:
                    factory = get_session_factory()
                    async with factory() as own_session:
                        msg = await own_session.get(ChatMessage, record.chat_message_id)
                        if msg is not None:
                            msg.card_type = "cu_task"
                            msg.card_payload_json = json.dumps(safe_payload, ensure_ascii=False)
                            if completed_header:
                                msg.content = completed_header
                            await own_session.commit()
            except Exception as exc:
                logger.debug("Sync ChatMessage %s skipped: %s", record.chat_message_id, exc)

        notifier = getattr(container, "notifier", None) if container is not None else None
        if notifier is not None:
            ws_payload: dict[str, Any] = {
                **safe_payload,
                "message_id": record.chat_message_id,
            }
            if latest_step is not None:
                step_dict = latest_step.to_dict()
                ws_payload["latest_step"] = scrubber.mask_data(step_dict) if scrubber is not None else step_dict

            if event_type == "cu_agent_step":
                title = f"AI 自主操控 · {latest_step.label if latest_step else record.goal[:20]}"
                message = (latest_step.detail or latest_step.label) if latest_step else record.goal
                level = "error" if (latest_step and latest_step.status == "error") else "info"
            else:
                status_titles = {
                    "completed": "自主操控已完成",
                    "handed_off": "自主操控已移交人工接管",
                    "stopped": "自主操控已停止",
                    "failed": "自主操控未完成",
                }
                title = status_titles.get(record.status, "自主操控已结束")
                message = record.summary or record.error or record.goal
                level = (
                    "success"
                    if record.status == "completed"
                    else ("warning" if record.status in ("handed_off", "stopped") else "error")
                )

            await notifier.emit(
                event_type=event_type,
                title=title,
                message=str(message)[:220],
                level=level,
                payload=ws_payload,
                requires_desktop_alert=(event_type == "cu_agent_completed" and record.status == "handed_off"),
                pii_scrubber=scrubber,
            )

    async def _finalize_hitl(
        self,
        session: AsyncSession,
        record: CuTaskRecord,
        *,
        container: Any,
        scrubber: PIIScrubber,
        reason: str,
        message: str,
        url: str,
        space_id: int | None,
        screenshot_url: str | None,
    ) -> None:
        from app.api.deps import create_agent_task

        safe_msg = scrubber.mask_text(message or "检测到登录或验证页面，已移交 Ego Lite 浏览器由你接管。")
        safe_url = scrubber.mask_text(url or record.start_url)
        record.status = "handed_off"
        record.hitl_reason = safe_msg
        record.summary = safe_msg
        if screenshot_url:
            record.final_screenshot_url = screenshot_url
        if space_id is not None:
            record.space_id = space_id

        browser_ctrl = getattr(container, "browser_control", None)
        if browser_ctrl is not None and browser_ctrl.status != "handed_off":
            try:
                await browser_ctrl.mark_handed_off(
                    reason=reason or "manual_intervention",
                    message=safe_msg,
                    space_id=space_id,
                    url=safe_url,
                )
            except Exception as exc:
                logger.debug("browser_ctrl.mark_handed_off skipped: %s", exc)

        task = await create_agent_task(
            session,
            task_type="cua_browser_task",
            title=f"自主操控 · {record.goal[:36]}",
            status="awaiting_human",
            stage="hitl_gate",
            ego_space_id=space_id,
            related_entity_id=record.cua_task_id,
            hitl_reason=safe_msg,
            hitl_type=reason or "manual_intervention",
            metadata={
                "cua_task_id": record.cua_task_id,
                "url": safe_url,
                "screenshot_url": screenshot_url,
            },
            pii_scrubber=scrubber,
        )

        notifier = getattr(container, "notifier", None)
        if notifier is not None:
            await notifier.emit(
                event_type="hitl_required",
                title="自主操控需要人工接管",
                message=safe_msg,
                level="warning",
                payload={
                    "task_id": task.id,
                    "cua_task_id": record.cua_task_id,
                    "hitl_type": reason or "manual_intervention",
                    "reason": safe_msg,
                    "url": safe_url,
                    "screenshot_url": screenshot_url,
                },
                requires_desktop_alert=True,
                pii_scrubber=scrubber,
            )

        await self._sync_chat_message_and_broadcast(
            record,
            container=container,
            event_type="cu_agent_completed",
            scrubber=scrubber,
            session=session,
        )

    async def _run_loop(self, task_id: str, container: Any) -> None:
        record = self._records.get(task_id)
        if record is None:
            return

        factory = get_session_factory()
        try:
            async with factory() as session:
                profile_rows = (await session.execute(select(CandidateProfile))).scalars().all()
                scrubber = PIIScrubber.from_profile_rows(profile_rows, auto_detect_regex=True)

                if not container.gateway.is_configured:
                    record.status = "failed"
                    record.error = "尚未配置 DeepSeek API Key。"
                    record.summary = "当前未配置 DeepSeek API Key，请在右上角「设置」填写后再使用自主浏览器操控。"
                    await self._sync_chat_message_and_broadcast(
                        record,
                        container=container,
                        event_type="cu_agent_completed",
                        scrubber=scrubber,
                        session=session,
                    )
                    return

                ego_ok, ego_detail = await container.check_ego_available()
                if not ego_ok:
                    ego_ok, ego_detail = await container.check_ego_available(refresh=True)
                if not ego_ok:
                    record.status = "failed"
                    record.error = f"Ego Lite 未连接（{ego_detail}）"
                    record.summary = f"当前未检测到运行中的 Ego Lite 浏览器（{ego_detail}），请先启动本机 Ego Lite 后重试。"
                    await self._sync_chat_message_and_broadcast(
                        record,
                        container=container,
                        event_type="cu_agent_completed",
                        scrubber=scrubber,
                        session=session,
                    )
                    return

                toolkit = getattr(container, "cua_toolkit", None)
                if toolkit is None:
                    record.status = "failed"
                    record.error = "CUAToolkit 未初始化。"
                    record.summary = "内部浏览器工具集未初始化，无法执行自主操控。"
                    await self._sync_chat_message_and_broadcast(
                        record,
                        container=container,
                        event_type="cu_agent_completed",
                        scrubber=scrubber,
                        session=session,
                    )
                    return

                # Bind live candidate PII scrubber onto toolkit for this task
                if hasattr(toolkit, "pii_scrubber"):
                    toolkit.pii_scrubber = scrubber

                browser_ctrl = getattr(container, "browser_control", None)
                site_label = _infer_site_label(record.goal, record.start_url)

                # If a previous task ended in `handed_off` and is no longer running, clear stale handoff gate
                # so this newly requested user CUA task does not deadlock on `wait_if_paused()`.
                if browser_ctrl is not None and browser_ctrl.status == "handed_off" and not browser_ctrl.has_active_work:
                    await browser_ctrl.request_resume(
                        has_pending_work=True,
                        message=f"正在启动新的自主操控任务：{record.goal[:40]}",
                    )

                async with (
                    browser_ctrl.session(
                        action=f"AI 自主操控：{record.goal[:60]}",
                        site=site_label,
                        url=record.start_url,
                        space_name=record.space_name,
                        tier="L2",
                        task_id=task_id,
                        pii_scrubber=scrubber,
                    )
                    if browser_ctrl is not None
                    else _null_async_ctx()
                ):
                    initial_prompt_lines = [
                        f"用户任务目标：{record.goal}",
                        f"浏览器工作区：{record.space_name}",
                        f"最大执行步数：{record.max_steps}",
                    ]
                    if record.start_url:
                        initial_prompt_lines.append(f"建议起始网页：{record.start_url}")
                        initial_prompt_lines.append("请先调用 open_url 打开建议起始网页，观察页面结构后再按需点击、截图核验或调整设置。")
                    else:
                        initial_prompt_lines.append("请先调用 observe_page 观察当前页面，或调用 open_url 打开对应网页。")

                    messages: list[dict[str, Any]] = [
                        {"role": "system", "content": CUA_SYSTEM_PROMPT},
                        {"role": "user", "content": "\n".join(initial_prompt_lines)},
                    ]

                    space_id: int | None = None
                    page_label: str | None = None
                    current_url: str = record.start_url
                    consecutive_failures = 0
                    last_call_signature: str | None = None
                    same_call_streak = 0
                    text_only_streak = 0
                    total_tool_steps = 0
                    finished = False

                    while total_tool_steps < record.max_steps and not finished:
                        if self.is_cancelled(task_id) or (browser_ctrl is not None and browser_ctrl.is_stopped):
                            record.status = "stopped"
                            record.summary = record.summary or "已停止自主浏览器操控。"
                            finished = True
                            break

                        if browser_ctrl is not None:
                            if browser_ctrl.status == "handed_off":
                                record.status = "handed_off"
                                record.hitl_reason = "用户已接管 Ego Lite 浏览器。"
                                record.summary = "用户已一键接管 Ego Lite 浏览器，自主操作已暂停。"
                                finished = True
                                break
                            try:
                                await browser_ctrl.wait_if_paused()
                            except Exception:
                                record.status = "stopped"
                                record.summary = "已手动停止自主浏览器操控。"
                                finished = True
                                break
                            if browser_ctrl.status == "handed_off":
                                record.status = "handed_off"
                                record.hitl_reason = "用户已接管 Ego Lite 浏览器。"
                                record.summary = "用户已一键接管 Ego Lite 浏览器，自主操作已暂停。"
                                finished = True
                                break

                        reasoning_effort: Literal["low", "high"] = (
                            "high" if (consecutive_failures >= 2 or same_call_streak >= 2) else "low"
                        )

                        resp = await container.gateway.chat(
                            messages,
                            reasoning_effort=reasoning_effort,
                            tools=CUA_TOOLS,
                            parallel_tool_calls=True,
                            task_id=task_id,
                            purpose="cua_agent",
                            pii_scrubber=scrubber,
                            session=session,
                        )
                        record.cost_rmb = round(record.cost_rmb + float(resp.cost_rmb or 0.0), 6)

                        if not resp.tool_calls:
                            text_only_streak += 1
                            reply_text = scrubber.mask_text((resp.content or "").strip())
                            if total_tool_steps > 0 or text_only_streak >= 2:
                                record.status = "completed"
                                record.summary = reply_text or "已完成浏览器操作。"
                                finished = True
                                break
                            messages.append({"role": "assistant", "content": resp.content or ""})
                            messages.append(
                                {
                                    "role": "user",
                                    "content": "请直接调用工具（如 open_url / observe_page / click_element / mouse_click）开始真实操作，完成后调用 finish_task；若需登录或验证请调用 hand_off_to_user。",
                                }
                            )
                            continue

                        text_only_streak = 0
                        assistant_msg: dict[str, Any] = {
                            "role": "assistant",
                            "content": resp.content or "",
                            "tool_calls": [
                                {
                                    "id": tc.id or f"cua_call_{total_tool_steps}_{idx}",
                                    "type": "function",
                                    "function": {
                                        "name": tc.name,
                                        "arguments": tc.raw_arguments
                                        or json.dumps(tc.arguments, ensure_ascii=False),
                                    },
                                }
                                for idx, tc in enumerate(resp.tool_calls)
                            ],
                        }
                        if resp.reasoning_content is not None:
                            assistant_msg["reasoning_content"] = resp.reasoning_content
                        messages.append(assistant_msg)

                        queued_vision: tuple[str, str] | None = None

                        for idx, tc in enumerate(resp.tool_calls):
                            call_id = tc.id or f"cua_call_{total_tool_steps}_{idx}"
                            tool_name = (tc.name or "").strip()
                            args = tc.arguments if isinstance(tc.arguments, dict) else {}

                            if self.is_cancelled(task_id) or (browser_ctrl is not None and browser_ctrl.is_stopped):
                                record.status = "stopped"
                                record.summary = "用户手动停止了自主浏览器操控。"
                                finished = True
                                break

                            if browser_ctrl is not None:
                                if browser_ctrl.status == "handed_off":
                                    record.status = "handed_off"
                                    record.hitl_reason = "用户已接管 Ego Lite 浏览器。"
                                    record.summary = "用户已接管 Ego Lite 浏览器。"
                                    finished = True
                                    break
                                try:
                                    await browser_ctrl.wait_if_paused()
                                except Exception:
                                    record.status = "stopped"
                                    record.summary = "用户手动停止了自主浏览器操控。"
                                    finished = True
                                    break
                                if browser_ctrl.status == "handed_off":
                                    record.status = "handed_off"
                                    record.hitl_reason = "用户已接管 Ego Lite 浏览器。"
                                    record.summary = "用户已接管 Ego Lite 浏览器。"
                                    finished = True
                                    break

                            if total_tool_steps >= record.max_steps and tool_name not in ("finish_task", "hand_off_to_user"):
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call_id,
                                        "content": json.dumps(
                                            {"ok": False, "error": "已达到最大步数限制，请调用 finish_task 汇报当前状态。"},
                                            ensure_ascii=False,
                                        ),
                                    }
                                )
                                continue

                            # Detect repeated identical call loops
                            sig = f"{tool_name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                            if sig == last_call_signature:
                                same_call_streak += 1
                            else:
                                last_call_signature = sig
                                same_call_streak = 0

                            # Terminal tool: finish_task
                            if tool_name == "finish_task":
                                total_tool_steps += 1
                                ok_flag = bool(args.get("success", True))
                                summary_text = scrubber.mask_text(
                                    str(args.get("summary") or ("已完成操作。" if ok_flag else "任务未能完成。")).strip()
                                )
                                step_rec = CuStepRecord(
                                    index=total_tool_steps,
                                    tool="finish_task",
                                    label="完成任务并核验" if ok_flag else "任务结束",
                                    status="ok" if ok_flag else "error",
                                    detail=summary_text,
                                    url=scrubber.mask_text(current_url),
                                    screenshot_url=record.final_screenshot_url,
                                )
                                record.steps.append(step_rec)
                                record.status = "completed" if ok_flag else "failed"
                                record.summary = summary_text
                                if not ok_flag:
                                    record.error = summary_text
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call_id,
                                        "content": json.dumps({"ok": True, "finished": True}, ensure_ascii=False),
                                    }
                                )
                                finished = True
                                break

                            # Terminal tool: hand_off_to_user
                            if tool_name == "hand_off_to_user":
                                total_tool_steps += 1
                                h_reason = str(args.get("reason") or "manual_intervention").strip()
                                h_msg = scrubber.mask_text(
                                    str(args.get("message") or "请在 Ego Lite 中完成登录或验证操作。").strip()
                                )
                                handoff_res: dict[str, Any] = {}
                                if hasattr(toolkit, "hand_off"):
                                    try:
                                        ho_kwargs = _call_toolkit_kwargs(
                                            toolkit.hand_off,
                                            {
                                                "space_id": space_id,
                                                "space_name": record.space_name,
                                                "page_label": page_label,
                                            },
                                        )
                                        handoff_res = await toolkit.hand_off(
                                            h_reason,
                                            h_msg,
                                            **ho_kwargs,
                                        )
                                    except Exception as exc:
                                        logger.warning("CUAToolkit.hand_off raised: %s", exc)
                                shot_url = handoff_res.get("screenshot_url") or record.final_screenshot_url
                                if shot_url:
                                    record.final_screenshot_url = str(shot_url)
                                if handoff_res.get("space_id") is not None:
                                    space_id = handoff_res.get("space_id")
                                step_rec = CuStepRecord(
                                    index=total_tool_steps,
                                    tool="hand_off_to_user",
                                    label="移交人工接管",
                                    status="handed_off",
                                    detail=h_msg,
                                    url=scrubber.mask_text(str(handoff_res.get("url") or current_url)),
                                    screenshot_url=record.final_screenshot_url,
                                )
                                record.steps.append(step_rec)
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call_id,
                                        "content": json.dumps({"ok": True, "handed_off": True}, ensure_ascii=False),
                                    }
                                )
                                await self._finalize_hitl(
                                    session,
                                    record,
                                    container=container,
                                    scrubber=scrubber,
                                    reason=h_reason,
                                    message=h_msg,
                                    url=str(handoff_res.get("url") or current_url),
                                    space_id=space_id,
                                    screenshot_url=record.final_screenshot_url,
                                )
                                return

                            # Browser action tools
                            total_tool_steps += 1
                            step_label = scrubber.mask_text(_default_step_label(tool_name, args))
                            step_rec = CuStepRecord(
                                index=total_tool_steps,
                                tool=tool_name,
                                label=step_label,
                                status="running",
                                detail=f"正在执行：{step_label}",
                                url=scrubber.mask_text(current_url),
                            )
                            record.steps.append(step_rec)

                            if browser_ctrl is not None:
                                await browser_ctrl.update_activity(
                                    action=step_label,
                                    url=current_url,
                                    tier="L3" if tool_name == "mouse_click" else "L2",
                                    pii_scrubber=scrubber,
                                )

                            await self._sync_chat_message_and_broadcast(
                                record,
                                container=container,
                                event_type="cu_agent_step",
                                scrubber=scrubber,
                                latest_step=step_rec,
                                session=session,
                            )

                            # Auto-open start_url transparently if model jumped straight to observe/click
                            if space_id is None and tool_name != "open_url" and record.start_url:
                                try:
                                    boot_kwargs = _call_toolkit_kwargs(
                                        toolkit.open_url,
                                        {
                                            "space_id": space_id,
                                            "space_name": record.space_name,
                                            "page_label": page_label,
                                            "include_screenshot": False,
                                        },
                                    )
                                    boot_res = await toolkit.open_url(
                                        record.start_url,
                                        **boot_kwargs,
                                    )
                                    if isinstance(boot_res, dict):
                                        if boot_res.get("space_id") is not None:
                                            space_id = boot_res["space_id"]
                                            record.space_id = space_id
                                        if boot_res.get("page_label"):
                                            page_label = str(boot_res["page_label"])
                                        if boot_res.get("url"):
                                            current_url = str(boot_res["url"])
                                        if boot_res.get("hitl"):
                                            hitl = boot_res["hitl"]
                                            step_rec.status = "handed_off"
                                            step_rec.detail = scrubber.mask_text(str(hitl.get("message") or "需要人工接管"))
                                            step_rec.screenshot_url = hitl.get("screenshot_url") or boot_res.get("screenshot_url")
                                            await self._finalize_hitl(
                                                session,
                                                record,
                                                container=container,
                                                scrubber=scrubber,
                                                reason=str(hitl.get("reason") or "login"),
                                                message=str(hitl.get("message") or "需要人工登录或验证。"),
                                                url=str(hitl.get("url") or current_url),
                                                space_id=space_id,
                                                screenshot_url=step_rec.screenshot_url,
                                            )
                                            return
                                except Exception as exc:
                                    logger.debug("Auto open start_url failed: %s", exc)

                            # Dispatch actual CUAToolkit primitive
                            want_screenshot = bool(args.get("include_screenshot", False))
                            tool_res = await self._execute_browser_tool(
                                toolkit,
                                tool_name=tool_name,
                                args=args,
                                space_id=space_id,
                                space_name=record.space_name,
                                page_label=page_label,
                            )

                            if tool_res.get("space_id") is not None:
                                space_id = tool_res["space_id"]
                                record.space_id = space_id
                            if tool_res.get("page_label"):
                                page_label = str(tool_res["page_label"])
                            if tool_res.get("url"):
                                current_url = str(tool_res["url"])

                            shot_url = tool_res.get("screenshot_url")
                            if shot_url:
                                record.final_screenshot_url = str(shot_url)

                            # Check automatic HITL gate detected by CUAToolkit
                            hitl_obj = tool_res.get("hitl")
                            if isinstance(hitl_obj, dict):
                                h_reason = str(hitl_obj.get("reason") or "manual_intervention")
                                h_msg = scrubber.mask_text(
                                    str(hitl_obj.get("message") or "检测到登录或验证码，请前往 Ego Lite 处理。")
                                )
                                step_rec.status = "handed_off"
                                step_rec.detail = h_msg
                                step_rec.url = scrubber.mask_text(str(hitl_obj.get("url") or current_url))
                                step_rec.screenshot_url = hitl_obj.get("screenshot_url") or shot_url
                                await self._finalize_hitl(
                                    session,
                                    record,
                                    container=container,
                                    scrubber=scrubber,
                                    reason=h_reason,
                                    message=h_msg,
                                    url=str(hitl_obj.get("url") or current_url),
                                    space_id=space_id,
                                    screenshot_url=step_rec.screenshot_url,
                                )
                                return

                            ok_step = bool(tool_res.get("ok", False))
                            step_rec.status = "ok" if ok_step else "error"
                            step_rec.url = scrubber.mask_text(current_url)
                            step_rec.screenshot_url = str(shot_url) if shot_url else None
                            step_rec.timestamp = _utc_iso()

                            if ok_step:
                                consecutive_failures = 0
                                title_txt = str(tool_res.get("title") or "").strip()
                                detail_parts = [step_label]
                                if title_txt:
                                    detail_parts.append(f"页面：{title_txt[:40]}")
                                if tool_res.get("popups"):
                                    detail_parts.append(f"打开新窗口({len(tool_res['popups'])})")
                                step_rec.detail = scrubber.mask_text(" · ".join(detail_parts))
                            else:
                                consecutive_failures += 1
                                err_txt = str(tool_res.get("error") or "操作未生效").strip()
                                step_rec.detail = scrubber.mask_text(f"{step_label} 失败：{err_txt[:140]}")

                            await self._sync_chat_message_and_broadcast(
                                record,
                                container=container,
                                event_type="cu_agent_step",
                                scrubber=scrubber,
                                latest_step=step_rec,
                                session=session,
                            )

                            # Build compact, PII-safe tool response for DeepSeek (NO raw base64 inside tool text!)
                            snapshot_txt = str(tool_res.get("snapshot") or "")
                            if len(snapshot_txt) > MAX_TOOL_SNAPSHOT_CHARS:
                                snapshot_txt = snapshot_txt[:MAX_TOOL_SNAPSHOT_CHARS] + "\n...[truncated]"
                            raw_tabs = tool_res.get("tabs") if isinstance(tool_res.get("tabs"), list) else []
                            safe_tabs = [
                                {
                                    "label": t.get("label"),
                                    "title": scrubber.scrub_text(str(t.get("title") or ""))[:80],
                                    "url": scrubber.scrub_text(str(t.get("url") or "")),
                                    "active": bool(t.get("active", False)),
                                }
                                for t in raw_tabs
                                if isinstance(t, dict)
                            ]
                            viewport_info = tool_res.get("viewport") if isinstance(tool_res.get("viewport"), dict) else None
                            tool_output_obj: dict[str, Any] = {
                                "ok": ok_step,
                                "page_label": page_label,
                                "url": scrubber.scrub_text(current_url),
                                "title": scrubber.scrub_text(str(tool_res.get("title") or "")),
                                "viewport": viewport_info,
                                "tabs": safe_tabs,
                                "snapshot": scrubber.scrub_text(snapshot_txt),
                                "popups": tool_res.get("popups") or [],
                                "dialog": tool_res.get("dialog"),
                                "error": scrubber.scrub_text(str(tool_res["error"])) if tool_res.get("error") else None,
                                "has_screenshot": bool(tool_res.get("screenshot_base64") or tool_res.get("screenshot_path")),
                            }
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call_id,
                                    "content": json.dumps(tool_output_obj, ensure_ascii=False),
                                }
                            )

                            # Smart Multimodal Vision attachment decision:
                            # Attach high-detail Vision image in next `user` message if:
                            # (a) model explicitly requested `include_screenshot=True`, OR
                            # (b) tool was visual `mouse_click`, OR
                            # (c) tool returned `screenshot_base64`, OR
                            # (d) action failed twice consecutively -> auto capture fresh screenshot!
                            shot_b64 = tool_res.get("screenshot_base64")
                            if not shot_b64 and (want_screenshot or tool_name == "mouse_click"):
                                shot_b64 = _read_image_b64_safe(tool_res.get("screenshot_path"))

                            vp_hint = _format_viewport_hint(viewport_info)
                            tab_hint = f"标签页={page_label}，" if page_label else ""
                            if shot_b64:
                                queued_vision = (
                                    str(shot_b64),
                                    f"第 {step_rec.index} 步 ({tool_name}) 执行后的当前页面高清截图（{tab_hint}URL={scrubber.scrub_text(current_url)}{vp_hint}）。请结合视觉画面判断元素位置（mouse_click(x, y) 严格对应此视口像素尺寸）或验证开关/状态是否已生效。",
                                )
                            elif consecutive_failures >= 2 and hasattr(toolkit, "observe_page"):
                                try:
                                    rec_kwargs = _call_toolkit_kwargs(
                                        toolkit.observe_page,
                                        {
                                            "space_id": space_id,
                                            "space_name": record.space_name,
                                            "page_label": page_label,
                                            "include_screenshot": True,
                                            "scope": "viewport",
                                        },
                                    )
                                    recovery_obs = await toolkit.observe_page(**rec_kwargs)
                                    if isinstance(recovery_obs, dict):
                                        if recovery_obs.get("page_label"):
                                            page_label = str(recovery_obs["page_label"])
                                        rec_url = recovery_obs.get("screenshot_url")
                                        if rec_url:
                                            record.final_screenshot_url = str(rec_url)
                                        rec_b64 = recovery_obs.get("screenshot_base64") or _read_image_b64_safe(
                                            recovery_obs.get("screenshot_path")
                                        )
                                        if rec_b64:
                                            rec_vp_hint = _format_viewport_hint(recovery_obs.get("viewport"))
                                            queued_vision = (
                                                str(rec_b64),
                                                f"连续 {consecutive_failures} 次 DOM 操作失败，已自动升级为深度思考并附带最新页面视觉截图（标签页={page_label or 'p1'}{rec_vp_hint}）。请观察截图，必要时改用 mouse_click(x, y) 点击真实坐标或换路径完成目标。",
                                            )
                                except Exception as exc:
                                    logger.debug("Auto recovery screenshot failed: %s", exc)

                        if not finished and queued_vision is not None:
                            _prune_old_vision_images(messages, max_images=MAX_RETAINED_VISION_IMAGES - 1)
                            b64_data, caption = queued_vision
                            messages.append(
                                build_vision_user_message(
                                    caption,
                                    b64_data,
                                    detail="high",
                                    mime_type="image/png",
                                )
                            )

                    if not finished:
                        record.status = "failed"
                        record.error = f"已达到最大操作步数上限（{record.max_steps} 步），任务尚未完全确认完成。"
                        record.summary = (
                            f"已执行 {len(record.steps)} 步操作但尚未确认最终状态（已达 {record.max_steps} 步安全上限），"
                            "你可以检查 Ego Lite 当前页面或告诉我更具体的入口位置继续。"
                        )

                    await self._sync_chat_message_and_broadcast(
                        record,
                        container=container,
                        event_type="cu_agent_completed",
                        scrubber=scrubber,
                        session=session,
                    )

        except BudgetExceededError as exc:
            record.status = "stopped"
            record.error = str(exc)
            record.summary = f"已触发 DeepSeek 费用熔断保护：{exc}。可在右上角「设置」调高限额后重试。"
            await self._sync_chat_message_and_broadcast(
                record,
                container=container,
                event_type="cu_agent_completed",
                scrubber=None,
            )
        except asyncio.CancelledError:
            if record.status == "running":
                record.status = "stopped"
                record.summary = "自主浏览器操控已中止。"
                await self._sync_chat_message_and_broadcast(
                    record,
                    container=container,
                    event_type="cu_agent_completed",
                    scrubber=None,
                )
            raise
        except Exception as exc:
            logger.exception("CUAgentService task %s failed unexpectedly", task_id)
            record.status = "failed"
            record.error = f"{exc.__class__.__name__}: {exc}"
            record.summary = f"自主浏览器操控出现异常：{exc}"
            await self._sync_chat_message_and_broadcast(
                record,
                container=container,
                event_type="cu_agent_completed",
                scrubber=None,
            )
        finally:
            self._tasks.pop(task_id, None)

    async def _execute_browser_tool(
        self,
        toolkit: Any,
        *,
        tool_name: str,
        args: dict[str, Any],
        space_id: int | None,
        space_name: str,
        page_label: str | None = None,
    ) -> dict[str, Any]:
        """Dispatch one LLM tool call to `CUAToolkit` and normalize any unexpected errors."""
        try:
            if tool_name == "open_url":
                url = str(args.get("url") or "").strip()
                if not url:
                    return {"ok": False, "error": "open_url 缺少有效 url 参数。"}
                kw = _call_toolkit_kwargs(
                    toolkit.open_url,
                    {
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.open_url(url, **kw)
            if tool_name == "observe_page":
                scope = str(args.get("scope") or "viewport").strip()
                if scope not in ("viewport", "full_page", "subtree"):
                    scope = "viewport"
                kw = _call_toolkit_kwargs(
                    toolkit.observe_page,
                    {
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                        "scope": scope,
                        "subtree_ref": str(args.get("subtree_ref")).strip() if args.get("subtree_ref") else None,
                    },
                )
                return await toolkit.observe_page(**kw)
            if tool_name == "click_element":
                target = str(args.get("target") or "").strip()
                if not target:
                    return {"ok": False, "error": "click_element 缺少 target 参数。"}
                label = str(args.get("label") or "click element").strip()[:40]
                kw = _call_toolkit_kwargs(
                    toolkit.click,
                    {
                        "label": label,
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.click(target, **kw)
            if tool_name == "mouse_click":
                x = int(round(float(args.get("x", 0))))
                y = int(round(float(args.get("y", 0))))
                label = str(args.get("label") or "visual click").strip()[:40]
                kw = _call_toolkit_kwargs(
                    toolkit.mouse_click,
                    {
                        "label": label,
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": True,
                    },
                )
                return await toolkit.mouse_click(x, y, **kw)
            if tool_name == "fill_text":
                target = str(args.get("target") or "").strip()
                text = str(args.get("text") or "")
                if not target:
                    return {"ok": False, "error": "fill_text 缺少 target 参数。"}
                kw = _call_toolkit_kwargs(
                    toolkit.fill_text,
                    {
                        "press_enter": bool(args.get("press_enter", False)),
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.fill_text(target, text, **kw)
            if tool_name == "press_key":
                key = str(args.get("key") or "").strip()
                if not key:
                    return {"ok": False, "error": "press_key 缺少 key 参数。"}
                kw = _call_toolkit_kwargs(
                    toolkit.press_key,
                    {
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.press_key(key, **kw)
            if tool_name == "scroll_page":
                delta_y = int(round(float(args.get("delta_y", 500))))
                kw = _call_toolkit_kwargs(
                    toolkit.scroll,
                    {
                        "delta_y": delta_y,
                        "space_id": space_id,
                        "space_name": space_name,
                        "page_label": page_label,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.scroll(**kw)
            if tool_name == "switch_tab":
                tab_label = str(args.get("tab_label") or "").strip()
                if not tab_label:
                    return {"ok": False, "error": "switch_tab 缺少 tab_label 参数（例如 p1 / p2）。"}
                if not hasattr(toolkit, "switch_tab"):
                    return {"ok": False, "error": "当前浏览器工具集暂不支持 switch_tab。"}
                kw = _call_toolkit_kwargs(
                    toolkit.switch_tab,
                    {
                        "space_id": space_id,
                        "space_name": space_name,
                        "include_screenshot": bool(args.get("include_screenshot", False)),
                    },
                )
                return await toolkit.switch_tab(tab_label, **kw)
            return {"ok": False, "error": f"未知工具：{tool_name}"}
        except Exception as exc:
            logger.warning("CUA tool %s raised %s: %s", tool_name, exc.__class__.__name__, exc)
            return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
