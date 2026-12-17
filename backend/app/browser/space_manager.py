"""TaskSpace lifecycle management for ego-browser (Ego Lite v2.2.1).

Handles persistent `spaceId` resolution across ownership states:
- `user` -> `claimTaskSpace(spaceId)` + adopt kept tabs
- `agentDelegatedToUser` -> `takeOverTaskSpace(spaceId)`
- agent-owned -> `taskSpace(spaceId)`
- missing/closed -> `taskSpace(spaceName)`

Also manages HITL `handOff()`, post-HITL `takeOverTaskSpace()`, graceful tab reuse,
and clean `finish({ keep })` teardown.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.browser.contracts import (
    BrowserActionResult,
    BrowserSpaceState,
    BrowserTabInfo,
    HitlReason,
    HitlRequest,
    SpaceOwnership,
)
from app.browser.ego_runner import EgoBrowserRunner

# Reusable JS snippet injected into ego-browser scripts to resolve/resume a persistent TaskSpace
# and select/adopt an existing Page without spawning unnecessary tabs.
RESOLVE_SPACE_AND_PAGE_JS = """
async function resolveSpaceAndPage(spaceId, spaceName, preferredPageLabel) {
  const spaces = await listTaskSpaces();
  const entry =
    spaceId !== null && spaceId !== undefined
      ? spaces.find((s) => (s.id ?? s.spaceId) === spaceId)
      : spaces.find((s) => s.name && s.name === spaceName);

  const resolvedId = entry ? (entry.id ?? entry.spaceId) : spaceId;
  let task;
  if (!entry) {
    task = await taskSpace(spaceName);
  } else if (entry.ownership === "user") {
    task = await claimTaskSpace(resolvedId);
  } else if (entry.ownership === "agentDelegatedToUser") {
    task = await takeOverTaskSpace(resolvedId);
  } else {
    task = await taskSpace(resolvedId);
  }

  const managedPages = await task.pages();
  let page = null;
  if (preferredPageLabel && managedPages.some((p) => p.label === preferredPageLabel)) {
    page = task.page(preferredPageLabel);
  } else if (managedPages.length > 0) {
    page = managedPages[0];
  } else {
    const tabs = await task.tabs();
    const candidateTab = tabs.find((t) => t.active) ?? tabs[0];
    if (candidateTab) {
      page = candidateTab.label
        ? task.page(candidateTab.label)
        : await task.adopt(candidateTab.page);
    } else {
      page = await task.newPage();
    }
  }

  const tabsSnapshot = (await task.tabs()).map((t) => ({
    label: t.label ?? null,
    targetId: t.targetId ?? null,
    title: t.title ?? "",
    url: t.url ?? "",
    active: Boolean(t.active),
    openedBy: t.openedBy ?? "unknown",
  }));

  return {
    task,
    page,
    ownership: task.ownership ?? entry?.ownership ?? "agent",
    tabsSnapshot,
  };
}
"""


# An authorized scheduled scan can initialize its own named space, but must
# never reclaim a user's task or adopt a search tab to recover a lost listener.
RESOLVE_OWNED_SCAN_JS = r"""
async function resolveSpaceAndPage(spaceId, spaceName, preferredPageLabel) {
  const matches = (await listTaskSpaces()).filter(s => s.name === spaceName);
  const entry = matches[0];
  const id = entry?.id ?? entry?.spaceId;
  if (matches.length > 1 || (entry && entry.ownership !== "agent") ||
      (spaceId != null && spaceId !== id)) throw Error("未核实巡检窗口归属");
  const task = await taskSpace(entry ? id : spaceName);
  const owned = (await listTaskSpaces()).filter(s => (s.id ?? s.spaceId) === task.spaceId &&
    s.name === spaceName && s.ownership === "agent");
  if (owned.length !== 1 || (entry && task.spaceId !== id)) throw Error("巡检窗口不再由助手控制");
  const pages = await task.pages();
  if (pages.length > 1) throw Error("巡检窗口标签页不唯一");
  const page = pages[0] ? task.page(pages[0].label) : await task.newPage();
  const current = await page.url();
  // Ego reports the same untouched Chromium tab as chrome://newtab/ in
  // tabs() and chrome://new-tab-page/ in page.url(). A label alone is not
  // proof that the agent created it. Never repurpose a user's blank tab.
  const freshTab = url => url === "chrome://newtab/" || url === "chrome://new-tab-page/";
  if (freshTab(current)) {
    const tabs = await task.tabs();
    if (tabs.length !== 1 || tabs[0].label !== page.label || tabs[0].openedBy !== "agent" ||
        !freshTab(tabs[0].url) || spaceName !== "autoresume-boss-inbox" ||
        INPUT.url !== "https://www.zhipin.com/web/geek/chat")
      throw Error("未核实巡检空白页归属");
    return {task, page, initialTab: current};
  }
  if (current && current !== "about:blank") {
    const here = new URL(current), expected = new URL(INPUT.url);
    if (here.origin !== expected.origin || here.pathname.replace(/\/$/, "") !== expected.pathname)
      throw Error("巡检窗口已切换页面");
  }
  return {task, page};
}
"""


def _normalize_ownership(raw: Any) -> SpaceOwnership:
    if raw in ("agent", "user", "agentDelegatedToUser"):
        return raw
    return "unknown"


def _parse_tabs(raw_tabs: Any) -> list[BrowserTabInfo]:
    if not isinstance(raw_tabs, list):
        return []
    tabs: list[BrowserTabInfo] = []
    for item in raw_tabs:
        if not isinstance(item, dict):
            continue
        tabs.append(
            BrowserTabInfo(
                label=item.get("label"),
                target_id=item.get("targetId") or item.get("target_id"),
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                active=bool(item.get("active", False)),
                opened_by=str(item.get("openedBy") or item.get("opened_by") or "unknown"),
            )
        )
    return tabs


class TaskSpaceManager:
    """Tracks and operates ego-browser TaskSpaces with strict v2.2.1 ownership compliance."""

    def __init__(self, runner: EgoBrowserRunner) -> None:
        self.runner = runner
        self._spaces_by_purpose: dict[str, BrowserSpaceState] = {}
        self._spaces_by_id: dict[int, BrowserSpaceState] = {}

    @staticmethod
    def resolve_space_js() -> str:
        """Return the JS helper function `resolveSpaceAndPage(spaceId, spaceName, preferredPageLabel)`."""
        return RESOLVE_SPACE_AND_PAGE_JS

    def get_cached_space(
        self,
        *,
        purpose: str | None = None,
        space_id: int | None = None,
    ) -> BrowserSpaceState | None:
        if space_id is not None and space_id in self._spaces_by_id:
            return self._spaces_by_id[space_id]
        if purpose and purpose in self._spaces_by_purpose:
            return self._spaces_by_purpose[purpose]
        return None

    def remember_space(self, state: BrowserSpaceState) -> BrowserSpaceState:
        self._spaces_by_id[state.space_id] = state
        if state.purpose:
            self._spaces_by_purpose[state.purpose] = state
        return state

    async def list_spaces(self) -> list[BrowserSpaceState]:
        """List all live ego-browser TaskSpaces without creating or modifying any space."""
        script = """
const spaces = await listTaskSpaces();
emitResult({
  ok: true,
  data: {
    spaces: spaces.map((s) => ({
      spaceId: s.id ?? s.spaceId,
      name: s.name ?? "",
      ownership: s.ownership ?? "unknown",
    })),
  },
});
"""
        result = await self.runner.run_script(
            script,
            run_id="list-spaces",
            track_control=False,
            bypass_control_gate=True,
        )
        if not result.success:
            return []

        raw_spaces = result.data.get("spaces", [])
        states: list[BrowserSpaceState] = []
        for item in raw_spaces:
            if not isinstance(item, dict) or item.get("spaceId") is None:
                continue
            sid = int(item["spaceId"])
            existing = self._spaces_by_id.get(sid)
            state = BrowserSpaceState(
                space_id=sid,
                name=str(item.get("name") or (existing.name if existing else "")),
                ownership=_normalize_ownership(item.get("ownership")),
                active_page_label=existing.active_page_label if existing else "p1",
                current_url=existing.current_url if existing else "",
                purpose=existing.purpose if existing else "",
                is_active=True,
                updated_at=datetime.now(timezone.utc),
            )
            self.remember_space(state)
            states.append(state)
        return states

    async def ensure_space(
        self,
        *,
        space_name: str,
        space_id: int | None = None,
        purpose: str = "",
        preferred_page_label: str = "p1",
    ) -> BrowserSpaceState:
        """Resolve an existing TaskSpace across ownership states or create a new one cleanly."""
        effective_space_id = space_id
        if effective_space_id is None and purpose:
            cached = self._spaces_by_purpose.get(purpose)
            if cached and cached.is_active:
                effective_space_id = cached.space_id

        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const currentUrl = await resolved.page.url();
emitResult({
  ok: true,
  spaceId: resolved.task.spaceId,
  pageLabel: resolved.page.label,
  url: currentUrl,
  data: {
    name: resolved.task.name ?? INPUT.spaceName,
    ownership: resolved.ownership,
    tabs: resolved.tabsSnapshot,
  },
});
"""
        )
        result = await self.runner.run_script(
            script,
            payload={
                "spaceId": effective_space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_page_label,
            },
        )
        if not result.success or result.space_id is None:
            raise RuntimeError(result.error or f"Failed to ensure TaskSpace '{space_name}'")

        state = BrowserSpaceState(
            space_id=result.space_id,
            name=str(result.data.get("name") or space_name),
            ownership=_normalize_ownership(result.data.get("ownership", "agent")),
            active_page_label=result.page_label or preferred_page_label,
            current_url=result.url,
            tabs=_parse_tabs(result.data.get("tabs")),
            purpose=purpose,
            is_active=True,
            updated_at=datetime.now(timezone.utc),
        )
        return self.remember_space(state)

    async def hand_off(
        self,
        *,
        space_id: int,
        reason: HitlReason,
        message: str,
        page_label: str | None = None,
        url: str = "",
        detected_signals: list[str] | None = None,
        screenshot_path: str | None = None,
    ) -> HitlRequest:
        """Call `await task.handOff()` so the human user can complete login/CAPTCHA/2FA/confirm.

        Per ego-browser v2.2.1 rules: NEVER call `finish()` when stopping for user control.
        """
        script = """
const spaces = await listTaskSpaces();
const entry = spaces.find((s) => (s.id ?? s.spaceId) === INPUT.spaceId);
if (!entry) {
  emitResult({ ok: false, error: `TaskSpace ${INPUT.spaceId} does not exist` });
} else {
  const task =
    entry.ownership === "user"
      ? await claimTaskSpace(INPUT.spaceId)
      : entry.ownership === "agentDelegatedToUser"
        ? await takeOverTaskSpace(INPUT.spaceId)
        : await taskSpace(INPUT.spaceId);
  await task.handOff();
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    data: { ownership: "agentDelegatedToUser" },
  });
}
"""
        result = await self.runner.run_script(
            script,
            payload={"spaceId": space_id},
            track_control=False,
            bypass_control_gate=True,
        )
        cached = self._spaces_by_id.get(space_id)
        if cached is not None:
            cached.ownership = "agentDelegatedToUser"
            cached.updated_at = datetime.now(timezone.utc)

        signals = list(detected_signals or [])
        if not result.success and result.error:
            signals.append(f"handoff_warning:{result.error}")

        return HitlRequest(
            reason=reason,
            message=message,
            space_id=space_id,
            page_label=page_label or (cached.active_page_label if cached else "p1"),
            url=url or (cached.current_url if cached else ""),
            screenshot_path=screenshot_path,
            detected_signals=signals,
            requires_resume=True,
        )

    async def take_over(self, *, space_id: int) -> BrowserSpaceState:
        """Resume agent control via `takeOverTaskSpace(spaceId)` after human HITL completion."""
        script = """
const spaces = await listTaskSpaces();
const entry = spaces.find((s) => (s.id ?? s.spaceId) === INPUT.spaceId);
if (!entry) {
  emitResult({ ok: false, error: `TaskSpace ${INPUT.spaceId} was closed or not found` });
} else {
  const task =
    entry.ownership === "agentDelegatedToUser"
      ? await takeOverTaskSpace(INPUT.spaceId)
      : entry.ownership === "user"
        ? await claimTaskSpace(INPUT.spaceId)
        : await taskSpace(INPUT.spaceId);

  let page = null;
  const userPage = typeof task.userPage === "function" ? task.userPage() : null;
  const tabs = await task.tabs();
  if (userPage) {
    const matchedTab = tabs.find((t) => t.active) ?? tabs[0];
    if (matchedTab && !matchedTab.label) {
      page = await task.adopt(userPage);
    } else if (matchedTab && matchedTab.label) {
      page = task.page(matchedTab.label);
    }
  }
  if (!page) {
    const managed = await task.pages();
    if (managed.length > 0) {
      page = managed[0];
    } else if (tabs.length > 0) {
      const targetTab = tabs.find((t) => t.active) ?? tabs[0];
      page = targetTab.label ? task.page(targetTab.label) : await task.adopt(targetTab.page);
    } else {
      page = await task.newPage();
    }
  }

  const currentUrl = await page.url();
  const tabsSnapshot = (await task.tabs()).map((t) => ({
    label: t.label ?? null,
    targetId: t.targetId ?? null,
    title: t.title ?? "",
    url: t.url ?? "",
    active: Boolean(t.active),
    openedBy: t.openedBy ?? "unknown",
  }));

  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: currentUrl,
    data: {
      name: task.name ?? entry.name ?? "",
      ownership: task.ownership ?? "agent",
      tabs: tabsSnapshot,
    },
  });
}
"""
        result = await self.runner.run_script(
            script,
            payload={"spaceId": space_id},
            track_control=False,
            bypass_control_gate=True,
        )
        if not result.success or result.space_id is None:
            raise RuntimeError(result.error or f"Failed to take over TaskSpace {space_id}")

        existing = self._spaces_by_id.get(space_id)
        state = BrowserSpaceState(
            space_id=result.space_id,
            name=str(result.data.get("name") or (existing.name if existing else "")),
            ownership=_normalize_ownership(result.data.get("ownership", "agent")),
            active_page_label=result.page_label or "p1",
            current_url=result.url,
            tabs=_parse_tabs(result.data.get("tabs")),
            purpose=existing.purpose if existing else "",
            is_active=True,
            updated_at=datetime.now(timezone.utc),
        )
        return self.remember_space(state)

    async def finish_space(
        self,
        *,
        space_id: int,
        keep_pages: list[str] | None = None,
    ) -> BrowserActionResult:
        """Finish a TaskSpace cleanly in its own dedicated script (never operate Pages afterward)."""
        keep = list(keep_pages or [])
        script = """
const spaces = await listTaskSpaces();
const entry = spaces.find((s) => (s.id ?? s.spaceId) === INPUT.spaceId);
if (!entry) {
  emitResult({ ok: true, spaceId: INPUT.spaceId, data: { alreadyClosed: true } });
} else {
  const task =
    entry.ownership === "user"
      ? await claimTaskSpace(INPUT.spaceId)
      : entry.ownership === "agentDelegatedToUser"
        ? await takeOverTaskSpace(INPUT.spaceId)
        : await taskSpace(INPUT.spaceId);
  await task.finish({ keep: INPUT.keepPages });
  emitResult({
    ok: true,
    spaceId: INPUT.spaceId,
    data: { finished: true, keepPages: INPUT.keepPages },
  });
}
"""
        result = await self.runner.run_script(
            script,
            payload={"spaceId": space_id, "keepPages": keep},
            track_control=False,
            bypass_control_gate=True,
        )
        if result.success:
            cached = self._spaces_by_id.get(space_id)
            if cached is not None:
                if keep:
                    cached.ownership = "user"
                else:
                    cached.is_active = False
                cached.updated_at = datetime.now(timezone.utc)
        return result


__all__ = ["RESOLVE_SPACE_AND_PAGE_JS", "TaskSpaceManager"]
