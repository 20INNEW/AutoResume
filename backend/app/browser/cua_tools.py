"""General-purpose Computer Use (CU) Toolkit on ego-browser (Ego Lite v2.2.1).

Exposes atomic, site-agnostic browser primitives so `deepseek-flash` (DeepSeek-V4.1-Flash-1214)
can autonomously observe, click (DOM semantic OR visual pixel coordinates), type, press keys,
scroll, switch tabs, and hand off on ANY website.

Strict ego-browser v2.2.1 compliance:
- Executes UTF-8 (no BOM) `.mjs` scripts via `EgoBrowserRunner` (`file:///` ESM import).
- Uses ONLY documented `ego-browser` APIs (`taskSpace`, `listTaskSpaces`, `claimTaskSpace`,
  `takeOverTaskSpace`, `task.pages`, `task.tabs`, `task.adopt`, `page.goto`, `page.snapshot`,
  `page.screenshot`, `page.click`, `page.fill`, `page.mouse.*`, `page.keyboard.*`,
  `page.evaluate`, `page.cdp`, `task.handOff`).
- NEVER calls Playwright-only APIs (`locator`, `getByRole`, `route`), NEVER calls
  `egoAutomated.disable`, and NEVER attempts to solve or bypass CAPTCHAs.
- Passes `label` ONLY on pointer actions (`click`, `mouse.click`, `mouse.move`, `mouse.wheel`),
  NEVER on `fill` or `keyboard.*`.
- Captures pre-handoff screenshots BEFORE invoking `task.handOff()`.
- Restores PII placeholders ONLY inside transient `.mjs` scripts (wiped in `finally`) and scrubs
  all returned snapshots/titles/URLs/tabs before handing them back to DeepSeek.
"""

from __future__ import annotations

import base64
import time
import uuid
from pathlib import Path
from typing import Any

from app.browser.contracts import PIIScrubberProtocol
from app.browser.control_state import AgentBrowserController, AgentControlStoppedError
from app.browser.ego_runner import (
    EgoBrowserRunner,
    default_runtime_dir,
    mask_sensitive_text,
)
from app.browser.hybrid_executor import IN_PAGE_HITL_DETECTOR_JS
from app.browser.space_manager import RESOLVE_SPACE_AND_PAGE_JS, TaskSpaceManager

MAX_SNAPSHOT_CHARS = 12_000
SCREENSHOT_ROUTE_PREFIX = "/api/agent/browser/screenshot"

_KEY_PART_ALIASES: dict[str, str] = {
    "ctrl": "Control",
    "control": "Control",
    "cmd": "Meta",
    "command": "Meta",
    "meta": "Meta",
    "win": "Meta",
    "opt": "Alt",
    "option": "Alt",
    "alt": "Alt",
    "shift": "Shift",
    "esc": "Escape",
    "escape": "Escape",
    "return": "Enter",
    "enter": "Enter",
    "del": "Delete",
    "delete": "Delete",
    "spacebar": "Space",
    "space": "Space",
    "pgup": "PageUp",
    "pgdn": "PageDown",
    "pagedown": "PageDown",
    "pageup": "PageUp",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
}

# Reusable in-script helpers for screenshot capture, viewport sizing, tab serialization,
# automatic popup/new-tab detection+adoption, and HITL pre-handoff screenshot handling.
_CUA_COMMON_HELPERS_JS = """
async function captureShotSafe(page, shotPath) {
  if (!shotPath) return null;
  try {
    return (await page.screenshot({ path: shotPath })) || shotPath;
  } catch (_err) {
    try {
      return (await page.screenshot({ path: shotPath })) || shotPath;
    } catch (_retryErr) {
      return null;
    }
  }
}

async function captureSnapshotSafe(page, scope, subtreeRef) {
  try {
    if (scope === "subtree" && subtreeRef) {
      return String(await page.snapshot({ scope: "subtree", root: subtreeRef }));
    }
    if (scope === "full_page") {
      return String(await page.snapshot({ scope: "full_page" }));
    }
    return String(await page.snapshot());
  } catch (_err) {
    try {
      return String(await page.snapshot());
    } catch (_fallbackErr) {
      return "";
    }
  }
}

async function captureViewportSafe(page) {
  try {
    const vp = await page.evaluate(() => ({
      width: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0),
      height: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0),
    }));
    if (vp && typeof vp.width === "number" && typeof vp.height === "number") {
      return vp;
    }
  } catch (_err) {}
  return { width: 0, height: 0 };
}

async function serializeTabsSafe(task, activeLabel) {
  try {
    const tabs = await task.tabs();
    return tabs.map((t) => ({
      label: t.label ?? null,
      title: String(t.title ?? ""),
      url: String(t.url ?? ""),
      active: activeLabel ? t.label === activeLabel : Boolean(t.active),
    }));
  } catch (_err) {
    return [];
  }
}

async function snapshotTabKeys(task) {
  try {
    const tabs = await task.tabs();
    return new Set(tabs.map((t) => t.targetId || t.label || t.url || ""));
  } catch (_err) {
    return new Set();
  }
}

async function detectAndSwitchNewTab(task, currentPage, beforeKeys, receipt) {
  const popups = [];
  let page = currentPage;

  if (receipt && Array.isArray(receipt.popups) && receipt.popups.length > 0) {
    for (const p of receipt.popups) {
      popups.push({ label: p.label ?? null, targetId: p.targetId ?? null });
    }
    const firstPopup = receipt.popups[0];
    if (firstPopup && firstPopup.label) {
      page = task.page(firstPopup.label);
      await page.waitForLoadState("domcontentloaded").catch(() => {});
      await page.cdp("Page.bringToFront").catch(() => {});
      return { page, popups, switchedToNewTab: true };
    }
  }

  try {
    const afterTabs = await task.tabs();
    const newlyOpened = afterTabs.filter((t) => {
      const key = t.targetId || t.label || t.url || "";
      return key && !beforeKeys.has(key);
    });
    if (newlyOpened.length > 0) {
      const newest = newlyOpened.find((t) => t.active) || newlyOpened[newlyOpened.length - 1];
      if (newest) {
        if (newest.label) {
          page = task.page(newest.label);
        } else if (newest.page) {
          page = await task.adopt(newest.page);
        }
        popups.push({
          label: page.label ?? newest.label ?? null,
          targetId: newest.targetId ?? null,
        });
        await page.waitForLoadState("domcontentloaded").catch(() => {});
        await page.cdp("Page.bringToFront").catch(() => {});
        return { page, popups, switchedToNewTab: true };
      }
    }
  } catch (_err) {}

  return { page, popups, switchedToNewTab: false };
}

async function checkAndHandleHitl(task, page, shotPath) {
  const hitlGate = await detectHitlGateInPage(page);
  if (!hitlGate) return null;
  const savedShot = await captureShotSafe(page, shotPath);
  const title = await page.title().catch(() => "");
  const viewport = await captureViewportSafe(page);
  const spaceId = task.spaceId;
  const pageLabel = page.label;
  const tabs = await serializeTabsSafe(task, pageLabel);
  await task.handOff();
  return {
    spaceId,
    pageLabel,
    url: hitlGate.url || (await page.url().catch(() => "")),
    title,
    viewport,
    tabs,
    hitlGate,
    screenshotPath: savedShot,
  };
}
"""


def normalize_key_chord(key: str) -> str:
    """Normalize keyboard shortcut aliases into ego-browser/Playwright canonical names.

    Example: `"Ctrl+Tab"` -> `"Control+Tab"`, `"Esc"` -> `"Escape"`, `"Cmd+a"` -> `"Meta+a"`.
    """
    raw = (key or "").strip()
    if not raw:
        return ""
    if raw == " ":
        return "Space"
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        return raw
    normalized: list[str] = []
    for part in parts:
        alias = _KEY_PART_ALIASES.get(part.lower())
        normalized.append(alias if alias is not None else part)
    return "+".join(normalized)


def _clip_snapshot(text: str, max_chars: int = MAX_SNAPSHOT_CHARS) -> str:
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    suffix = "\n...[snapshot truncated]"
    return text[: max_chars - len(suffix)] + suffix


def _scrub_for_llm(text: str, pii_scrubber: Any | None) -> str:
    if not text:
        return ""
    scrubbed = text
    if pii_scrubber is not None:
        if hasattr(pii_scrubber, "scrub_text"):
            try:
                scrubbed = str(pii_scrubber.scrub_text(scrubbed))
            except Exception:
                pass
        elif hasattr(pii_scrubber, "mask_text"):
            try:
                scrubbed = str(pii_scrubber.mask_text(scrubbed))
            except Exception:
                pass
    return mask_sensitive_text(scrubbed, None)


def _read_screenshot_base64(path_str: str | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    try:
        return base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return None


class CUAToolkit:
    """Atomic, general-purpose Computer Use toolkit running on Ego Lite v2.2.1."""

    def __init__(
        self,
        runner: EgoBrowserRunner,
        space_manager: TaskSpaceManager,
        control_state: AgentBrowserController | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None,
        screenshots_dir: Path | str | None = None,
    ) -> None:
        self.runner = runner
        self.space_manager = space_manager
        self.control_state = control_state
        self.pii_scrubber = pii_scrubber
        if screenshots_dir is not None:
            self.screenshots_dir = Path(screenshots_dir)
        elif control_state is not None:
            self.screenshots_dir = Path(control_state.screenshots_dir)
        else:
            self.screenshots_dir = default_runtime_dir() / "screenshots"

        # Track last active tab label per TaskSpace so popup tabs (e.g. p2) persist across steps
        self._last_page_by_space: dict[int, str] = {}
        self._last_page_by_name: dict[str, str] = {}

    def _resolve_preferred_page_label(
        self,
        *,
        page_label: str | None,
        space_id: int | None,
        space_name: str,
    ) -> str:
        if page_label and page_label.strip():
            return page_label.strip()
        if space_id is not None and space_id in self._last_page_by_space:
            return self._last_page_by_space[space_id]
        if space_id is not None:
            cached = self.space_manager.get_cached_space(space_id=space_id)
            if cached and cached.active_page_label:
                return cached.active_page_label
        if space_name and space_name in self._last_page_by_name:
            return self._last_page_by_name[space_name]
        return "p1"

    def _remember_active_page(
        self,
        *,
        space_id: int | None,
        space_name: str,
        page_label: str | None,
    ) -> None:
        if not page_label:
            return
        if space_id is not None:
            self._last_page_by_space[space_id] = page_label
            cached = self.space_manager.get_cached_space(space_id=space_id)
            if cached is not None:
                cached.active_page_label = page_label
        if space_name:
            self._last_page_by_name[space_name] = page_label

    def _allocate_screenshot_path(self, prefix: str = "cua") -> str:
        """Allocate a safe absolute forward-slash PNG path served by `/api/agent/browser/screenshot/<name>`."""
        if self.control_state is not None:
            try:
                return self.control_state.allocate_live_screenshot_path(prefix=prefix).as_posix()
            except Exception:
                pass
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.png"
        return (self.screenshots_dir / fname).resolve().as_posix()

    def _screenshot_url_for(self, path_str: str | None) -> str | None:
        if not path_str:
            return None
        p = Path(path_str)
        if not p.name:
            return None
        return f"{SCREENSHOT_ROUTE_PREFIX}/{p.name}"

    async def _check_control_gate(self) -> str | None:
        """Honor pause/stop signals from `AgentBrowserController` before dispatching a CU step."""
        ctrl = self.control_state
        if ctrl is None:
            return None
        if ctrl.is_stopped:
            return "用户已手动停止 Agent 操控。"
        try:
            await ctrl.wait_if_paused()
        except (AgentControlStoppedError, Exception) as exc:
            return str(exc) or "Agent 控制已手动停止。"
        return None

    def _sanitize_tabs(self, raw_tabs: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_tabs, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for item in raw_tabs:
            if not isinstance(item, dict):
                continue
            cleaned.append(
                {
                    "label": item.get("label"),
                    "title": _scrub_for_llm(str(item.get("title") or ""), self.pii_scrubber),
                    "url": _scrub_for_llm(str(item.get("url") or ""), self.pii_scrubber),
                    "active": bool(item.get("active", False)),
                }
            )
        return cleaned

    @staticmethod
    def _parse_viewport(raw_viewport: Any) -> dict[str, int]:
        if isinstance(raw_viewport, dict):
            try:
                w = int(round(float(raw_viewport.get("width") or 0)))
                h = int(round(float(raw_viewport.get("height") or 0)))
                return {"width": max(0, w), "height": max(0, h)}
            except (TypeError, ValueError):
                pass
        return {"width": 0, "height": 0}

    async def _finalize_result(
        self,
        raw_res: Any,
        *,
        include_base64: bool = False,
        fallback_space_id: int | None = None,
        space_name: str = "autoresume-cua",
        fallback_page_label: str = "p1",
    ) -> dict[str, Any]:
        """Convert `BrowserActionResult` into the unified `CUAToolkit` dictionary contract."""
        data = raw_res.data if isinstance(raw_res.data, dict) else {}
        space_id = raw_res.space_id if raw_res.space_id is not None else fallback_space_id
        page_label = raw_res.page_label or fallback_page_label or "p1"
        url = _scrub_for_llm(str(raw_res.url or data.get("url") or ""), self.pii_scrubber)
        title = _scrub_for_llm(str(data.get("title") or ""), self.pii_scrubber)
        raw_snapshot = str(data.get("snapshot") or "")
        snapshot = _clip_snapshot(_scrub_for_llm(raw_snapshot, self.pii_scrubber), MAX_SNAPSHOT_CHARS)
        viewport = self._parse_viewport(data.get("viewport"))
        tabs = self._sanitize_tabs(data.get("tabs"))

        if raw_res.success:
            self._remember_active_page(
                space_id=space_id,
                space_name=space_name,
                page_label=page_label,
            )

        saved_shot_raw = data.get("screenshotPath") or data.get("screenshot_path")
        screenshot_path = str(saved_shot_raw) if saved_shot_raw else None
        screenshot_url = self._screenshot_url_for(screenshot_path)
        if screenshot_path and self.control_state is not None:
            await self.control_state.record_screenshot(screenshot_path)

        hitl_gate = data.get("hitlGate")
        hitl_dict: dict[str, Any] | None = None
        if isinstance(hitl_gate, dict):
            hitl_reason = str(hitl_gate.get("reason") or "manual_intervention")
            hitl_msg = _scrub_for_llm(
                str(hitl_gate.get("message") or "检测到登录或验证码，已移交 Ego Lite 浏览器处理。"),
                self.pii_scrubber,
            )
            hitl_url = _scrub_for_llm(str(hitl_gate.get("url") or url), self.pii_scrubber)
            hitl_dict = {
                "reason": hitl_reason,
                "message": hitl_msg,
                "space_id": space_id,
                "page_label": page_label,
                "url": hitl_url,
                "screenshot_path": screenshot_path,
                "screenshot_url": screenshot_url,
                "detected_signals": list(hitl_gate.get("signals") or []),
                "requires_resume": True,
            }
            if space_id is not None:
                cached = self.space_manager.get_cached_space(space_id=space_id)
                if cached is not None:
                    cached.ownership = "agentDelegatedToUser"

        need_b64 = bool(include_base64 or hitl_dict is not None)
        screenshot_base64 = _read_screenshot_base64(screenshot_path) if need_b64 else None

        popups = data.get("popups") if isinstance(data.get("popups"), list) else []
        dialog = data.get("dialog") if isinstance(data.get("dialog"), dict) else None
        error_msg = _scrub_for_llm(str(raw_res.error), self.pii_scrubber) if raw_res.error else None

        return {
            "ok": bool(raw_res.success),
            "space_id": space_id,
            "page_label": page_label,
            "url": url,
            "title": title,
            "viewport": viewport,
            "tabs": tabs,
            "snapshot": snapshot,
            "screenshot_path": screenshot_path,
            "screenshot_url": screenshot_url,
            "screenshot_base64": screenshot_base64,
            "hitl": hitl_dict,
            "popups": popups,
            "dialog": dialog,
            "error": error_msg,
        }

    def _stopped_response(
        self,
        error_msg: str,
        space_id: int | None = None,
        page_label: str | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "space_id": space_id,
            "page_label": page_label,
            "url": "",
            "title": "",
            "viewport": {"width": 0, "height": 0},
            "tabs": [],
            "snapshot": "",
            "screenshot_path": None,
            "screenshot_url": None,
            "screenshot_base64": None,
            "hitl": None,
            "popups": [],
            "dialog": None,
            "error": error_msg,
        }

    async def open_url(
        self,
        url: str,
        *,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Resolve/reuse TaskSpace & active tab, navigate to `url`, check HITL, and observe page."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        cleaned_url = (url or "").strip()
        if not cleaned_url:
            return self._stopped_response("Missing URL for open_url.", space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

await page.goto(INPUT.url, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForTimeout(800);

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "url": cleaned_url,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在打开页面：{cleaned_url[:90]}",
            site_url=cleaned_url,
            tier="L3" if include_screenshot else "L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def observe_page(
        self,
        *,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
        scope: str = "viewport",
        subtree_ref: str | None = None,
    ) -> dict[str, Any]:
        """Observe current page via compact `page.snapshot()` + viewport + tabs + optional screenshot."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        effective_scope = scope if scope in ("viewport", "full_page", "subtree") else "viewport"
        if effective_scope == "subtree" and not subtree_ref:
            effective_scope = "viewport"

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, INPUT.scope, INPUT.subtreeRef);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "scope": effective_scope,
                "subtreeRef": subtree_ref,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label="正在视觉+语义观察当前页面" if include_screenshot else "正在观察当前页面元素结构",
            tier="L3" if include_screenshot else "L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def switch_tab(
        self,
        tab_label: str,
        *,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Explicitly switch to another tab in the TaskSpace by its label (e.g. `p2`), targetId, or URL fragment."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, tab_label)

        cleaned_tab = (tab_label or "").strip()
        if not cleaned_tab:
            return self._stopped_response("Missing tab_label for switch_tab.", space_id)

        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.tabLabel,
);
const task = resolved.task;
let page = resolved.page;

const targetRef = String(INPUT.tabLabel || "").trim();
const managedPages = await task.pages();
const exactManaged = managedPages.find((p) => p.label === targetRef);
if (exactManaged) {
  page = task.page(exactManaged.label);
} else {
  const allTabs = await task.tabs();
  const matchedTab =
    allTabs.find((t) => t.label === targetRef) ||
    allTabs.find((t) => t.targetId === targetRef) ||
    allTabs.find((t) => t.url && t.url.includes(targetRef)) ||
    allTabs.find((t) => t.title && t.title.includes(targetRef));
  if (!matchedTab) {
    emitResult({
      ok: false,
      spaceId: task.spaceId,
      pageLabel: page.label,
      url: await page.url().catch(() => ""),
      error: `未找到标签页 "${targetRef}"，当前可用标签页：${allTabs.map((t) => t.label || t.url).join(", ")}`,
      data: {
        tabs: await serializeTabsSafe(task, page.label),
        viewport: await captureViewportSafe(page),
      },
    });
  } else {
    page = matchedTab.label ? task.page(matchedTab.label) : await task.adopt(matchedTab.page);
  }
}

if (page) {
  await page.cdp("Page.bringToFront").catch(() => {});
  await page.waitForTimeout(300);

  const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
  if (hitlResult) {
    emitResult({
      ok: true,
      spaceId: hitlResult.spaceId,
      pageLabel: hitlResult.pageLabel,
      url: hitlResult.url,
      data: {
        title: hitlResult.title,
        viewport: hitlResult.viewport,
        tabs: hitlResult.tabs,
        hitlGate: hitlResult.hitlGate,
        screenshotPath: hitlResult.screenshotPath,
      },
    });
  } else {
    const snapshot = await captureSnapshotSafe(page, "viewport", null);
    const viewport = await captureViewportSafe(page);
    const tabs = await serializeTabsSafe(task, page.label);
    const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
    const finalUrl = await page.url();
    const title = await page.title().catch(() => "");
    emitResult({
      ok: true,
      spaceId: task.spaceId,
      pageLabel: page.label,
      url: finalUrl,
      data: { title, viewport, tabs, snapshot, screenshotPath },
    });
  }
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "tabLabel": cleaned_tab,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在切换标签页：{cleaned_tab}",
            tier="L3" if include_screenshot else "L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=cleaned_tab,
        )

    async def click(
        self,
        target: str,
        *,
        label: str = "click element",
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Click an element by `@ref`, `text=...`, `loc=...`, `xpath=...`, or CSS selector.

        Automatically detects & switches to any popup or newly opened tab (`receipt.popups` or
        `task.tabs()` diff) so multi-tab workflows stay focused seamlessly.
        """
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        cleaned_target = (target or "").strip()
        if not cleaned_target:
            return self._stopped_response("Missing target selector/@ref for click.", space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        cursor_label = (label or "click element").strip()[:60]
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
let page = resolved.page;

const beforeTabKeys = await snapshotTabKeys(task);
const receipt = await page.click(INPUT.target, { label: INPUT.label });
const dialog = receipt && receipt.dialog ? receipt.dialog : null;

await page.waitForTimeout(600);
const tabOutcome = await detectAndSwitchNewTab(task, page, beforeTabKeys, receipt);
page = tabOutcome.page;
const popups = tabOutcome.popups;
if (tabOutcome.switchedToNewTab) {
  await page.waitForTimeout(500);
}

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
      popups,
      dialog,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath, popups, dialog },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "target": cleaned_target,
                "label": cursor_label,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在点击：{cursor_label}",
            tier="L3" if include_screenshot else "L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def mouse_click(
        self,
        x: int,
        y: int,
        *,
        label: str = "visual click",
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = True,
    ) -> dict[str, Any]:
        """True Visual Computer Use pixel click via `page.mouse.click(x, y, { label })`.

        Diffs `await task.tabs()` before and after the click so newly opened popup tabs (e.g.
        Boss直聘 settings opened from a popover icon) are automatically adopted and focused!
        """
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        cursor_label = (label or "visual click").strip()[:60]
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
let page = resolved.page;

const beforeTabKeys = await snapshotTabKeys(task);
const receipt = await page.mouse.click(Number(INPUT.x), Number(INPUT.y), { label: INPUT.label });
const dialog = receipt && receipt.dialog ? receipt.dialog : null;

await page.waitForTimeout(700);
const tabOutcome = await detectAndSwitchNewTab(task, page, beforeTabKeys, receipt);
page = tabOutcome.page;
const popups = tabOutcome.popups;
if (tabOutcome.switchedToNewTab) {
  await page.waitForTimeout(500);
}

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
      popups,
      dialog,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath, popups, dialog },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "x": int(round(x)),
                "y": int(round(y)),
                "label": cursor_label,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在视觉点击 ({int(round(x))}, {int(round(y))})：{cursor_label}",
            tier="L3",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def fill_text(
        self,
        target: str,
        text: str,
        *,
        press_enter: bool = False,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Fill text into an input or contenteditable control with local-only PII restoration."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        cleaned_target = (target or "").strip()
        if not cleaned_target:
            return self._stopped_response("Missing target selector/@ref for fill_text.", space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

// Per ego-browser v2.2.1: fill() MUST NOT receive a `label` option.
// Fall back cleanly to click + keyboard.paste() for contenteditable / custom editors.
try {
  await page.fill(INPUT.target, String(INPUT.text ?? ""));
} catch (_fillErr) {
  await page.click(INPUT.target, { label: "focus editable input" });
  await page.keyboard.paste(String(INPUT.text ?? ""));
}

if (INPUT.pressEnter) {
  await page.keyboard.press("Enter");
}

await page.waitForTimeout(500);

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath },
  });
}
"""
        )

        # restore_pii=True restores placeholders ONLY inside transient `.mjs` wiped in `finally`.
        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "target": cleaned_target,
                "text": text,
                "pressEnter": bool(press_enter),
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=True,
            action_label=f"正在向 {cleaned_target} 输入文本",
            tier="L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def press_key(
        self,
        key: str,
        *,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Dispatch a keyboard key or shortcut chord (normalizing aliases like `Ctrl+` -> `Control+`)."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        normalized_key = normalize_key_chord(key)
        if not normalized_key:
            return self._stopped_response("Missing key name for press_key.", space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
let page = resolved.page;

const beforeTabKeys = await snapshotTabKeys(task);
// Per ego-browser v2.2.1: keyboard.press() MUST NOT receive a `label` option
await page.keyboard.press(String(INPUT.key));
await page.waitForTimeout(450);

const tabOutcome = await detectAndSwitchNewTab(task, page, beforeTabKeys, null);
page = tabOutcome.page;
const popups = tabOutcome.popups;

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
      popups,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath, popups },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "key": normalized_key,
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在按键：{normalized_key}",
            tier="L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def scroll(
        self,
        delta_y: int = 500,
        *,
        x: int = 640,
        y: int = 400,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
        include_screenshot: bool = False,
    ) -> dict[str, Any]:
        """Scroll the page at `(x, y)` using documented `mouse.move` + `mouse.wheel`."""
        stop_err = await self._check_control_gate()
        if stop_err:
            return self._stopped_response(stop_err, space_id, page_label)

        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        want_shot = bool(include_screenshot or self.control_state is not None)
        shot_path = self._allocate_screenshot_path("cua") if want_shot else None
        hitl_shot_path = shot_path or self._allocate_screenshot_path("cua_hitl")
        direction_label = "向下滚动页面" if delta_y >= 0 else "向上滚动页面"

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

await page.mouse.move(Number(INPUT.x), Number(INPUT.y), { label: "position over scroll region" });
await page.mouse.wheel(0, Number(INPUT.deltaY), { label: INPUT.wheelLabel });
await page.waitForTimeout(500);

const hitlResult = await checkAndHandleHitl(task, page, INPUT.hitlScreenshotPath);
if (hitlResult) {
  emitResult({
    ok: true,
    spaceId: hitlResult.spaceId,
    pageLabel: hitlResult.pageLabel,
    url: hitlResult.url,
    data: {
      title: hitlResult.title,
      viewport: hitlResult.viewport,
      tabs: hitlResult.tabs,
      hitlGate: hitlResult.hitlGate,
      screenshotPath: hitlResult.screenshotPath,
    },
  });
} else {
  const snapshot = await captureSnapshotSafe(page, "viewport", null);
  const viewport = await captureViewportSafe(page);
  const tabs = await serializeTabsSafe(task, page.label);
  const screenshotPath = INPUT.captureShot ? await captureShotSafe(page, INPUT.screenshotPath) : null;
  const finalUrl = await page.url();
  const title = await page.title().catch(() => "");
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: { title, viewport, tabs, snapshot, screenshotPath },
  });
}
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "x": int(round(x)),
                "y": int(round(y)),
                "deltaY": int(round(delta_y)),
                "wheelLabel": "scroll down page" if delta_y >= 0 else "scroll up page",
                "captureShot": want_shot,
                "screenshotPath": shot_path,
                "hitlScreenshotPath": hitl_shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=f"正在{direction_label} ({int(round(delta_y))}px)",
            tier="L3" if include_screenshot else "L2",
        )
        return await self._finalize_result(
            raw,
            include_base64=include_screenshot,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )

    async def hand_off(
        self,
        reason: str,
        message: str,
        *,
        space_id: int | None = None,
        space_name: str = "autoresume-cua",
        page_label: str | None = None,
    ) -> dict[str, Any]:
        """Capture a pre-handoff screenshot BEFORE calling `task.handOff()` and update control state."""
        preferred_label = self._resolve_preferred_page_label(
            page_label=page_label,
            space_id=space_id,
            space_name=space_name,
        )
        shot_path = self._allocate_screenshot_path("cua_hitl")

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + _CUA_COMMON_HELPERS_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

const savedShot = await captureShotSafe(page, INPUT.screenshotPath);
const finalUrl = await page.url().catch(() => "");
const title = await page.title().catch(() => "");
const viewport = await captureViewportSafe(page);
const handedSpaceId = task.spaceId;
const handedPageLabel = page.label;
const tabs = await serializeTabsSafe(task, handedPageLabel);

// Per ego-browser v2.2.1: capture state BEFORE handOff(), and NEVER call finish() after handOff()
await task.handOff();

emitResult({
  ok: true,
  spaceId: handedSpaceId,
  pageLabel: handedPageLabel,
  url: finalUrl,
  data: {
    title,
    viewport,
    tabs,
    screenshotPath: savedShot,
    hitlGate: {
      reason: INPUT.reason,
      message: INPUT.message,
      url: finalUrl,
      signals: [`cua_handoff:${INPUT.reason}`],
    },
  },
});
"""
        )

        raw = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_label,
                "reason": reason,
                "message": message,
                "screenshotPath": shot_path,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            track_control=False,
            bypass_control_gate=True,
        )

        finalized = await self._finalize_result(
            raw,
            include_base64=True,
            fallback_space_id=space_id,
            space_name=space_name,
            fallback_page_label=preferred_label,
        )
        if finalized["hitl"] is None:
            finalized["hitl"] = {
                "reason": reason,
                "message": _scrub_for_llm(message, self.pii_scrubber),
                "space_id": finalized["space_id"],
                "page_label": finalized["page_label"],
                "url": finalized["url"],
                "screenshot_path": finalized["screenshot_path"],
                "screenshot_url": finalized["screenshot_url"],
                "detected_signals": [f"cua_handoff:{reason}"],
                "requires_resume": True,
            }

        if self.control_state is not None:
            await self.control_state.mark_handed_off(
                reason=reason,
                message=finalized["hitl"]["message"],
                space_id=finalized["space_id"],
                page_label=finalized["page_label"],
                url=finalized["url"],
                screenshot_path=finalized["screenshot_path"],
                pii_scrubber=self.pii_scrubber,
            )

        return finalized


__all__ = [
    "CUAToolkit",
    "MAX_SNAPSHOT_CHARS",
    "SCREENSHOT_ROUTE_PREFIX",
    "normalize_key_chord",
]
