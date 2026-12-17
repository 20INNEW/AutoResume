"""Bounded, passive BOSS inbox signals. The observer never reads message text."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.browser.contracts import BrowserActionResult
from app.browser.ego_runner import normalize_dom_hash
from app.browser.hybrid_executor import HybridBrowserExecutor
from app.channels.boss_identity import OWN_IDENTITY_JS

# Both collectors and the observer resolve external IDs before reading any
# message fields. Keep the wait and read scripts separate: observers signal
# only that the scheduler should re-check authorization and read the list.
_ROWS_JS = r"""
  const lists = ".user-list-content, .chat-user-list, .friend-list, .user-list";
  const rows = ".user-list li[role='listitem'], .friend-list li[role='listitem'], .friend-list li, .geek-list-item, .chat-user-list .friend-content";
  const allowed = chatIds == null ? null : new Set(chatIds);
  function rowInfo(node) {
    const row = node.closest("li[role='listitem']") || node.closest("li") ||
        node.closest(".geek-list-item, .friend-content") || node;
    const inner = row.querySelector(".friend-content");
    const sources = [row.__vue__?.$props?.source, inner?.__vue__?.$props?.source];
    const vueSource = sources.find(Boolean);
    // Virtual rows may be recycled mid-render. Never read a row when its
    // structured identifiers disagree, even if one of them is in the grant.
    const ids = [...sources, row.dataset, inner?.dataset].filter(Boolean);
    const distinct = key => new Set(ids.map(o => o[key]).filter(v =>
        (typeof v === "string" && v) || Number.isSafeInteger(v)).map(String));
    const encrypted = distinct("encryptBossId"), uids = distinct("uid");
    if (encrypted.size > 1 || uids.size > 1) return null;
    const chatId = [...encrypted][0] || [...uids][0] || row.getAttribute("data-id") ||
        row.getAttribute("data-uid") || "";
    if (!chatId || /^(?:0|-1|null|undefined|boss_chat_\d+)$/i.test(chatId) ||
        (allowed && !allowed.has(chatId))) return null;
    return {row, vueSource, chatId};
  }
"""

_COLLECT_JS = r"""
  const max = Math.min(150, Math.max(1, maxItems || 30));
  const entries = new Map();
  function collect(view) {
    const seenNodes = new Set();
    for (const node of document.querySelectorAll(rows)) {
      if (entries.size >= max) break;
      const info = rowInfo(node);
      if (!info || seenNodes.has(info.row)) continue;
      const {row, vueSource, chatId} = info;
      seenNodes.add(row);
      const hrName = (
        vueSource?.name ||
        row.querySelector(".name-text, .boss-name, .name")?.textContent ||
        ""
      ).trim();
      const hrTitle = (vueSource?.title || "").trim();
      const nonNameSpans = [...row.querySelectorAll(".name-box span, .company-info span, .sub-title span")]
        .filter((n) => !n.classList.contains("name-text") && !n.classList.contains("name-box"))
        .map((n) => n.textContent?.trim())
        .filter((t) => Boolean(t) && t !== hrName);
      const companyName =
        (vueSource?.brandName || "").trim() ||
        (row.querySelector(".company-name, .boss-company")?.textContent || "").trim() ||
        nonNameSpans[0] ||
        "未知公司";
      const jobTitle =
        (vueSource?.jobName || "").trim() ||
        (row.querySelector(".job-name, .position-name")?.textContent || "").trim() ||
        "";
      const domLastMsg = (row.querySelector(".last-msg-text, .msg-text, .gray")?.textContent || "").trim();
      let readStatusText = (row.querySelector(".status-read, .read-tag")?.textContent || "")
        .trim()
        .replace(/^\[|\]$/g, "");
      if (!readStatusText && vueSource && vueSource.lastIsSelf) {
        if (vueSource.lastMsgStatus === 2) readStatusText = "已读";
        else if (vueSource.lastMsgStatus === 1) readStatusText = "送达";
      }
      let lastMsg = (vueSource?.lastText || domLastMsg || "").trim();
      if (lastMsg && readStatusText && !lastMsg.startsWith("[已读]") && !lastMsg.startsWith("[送达]")) {
        lastMsg = `[${readStatusText}] ${lastMsg}`;
      }
      const lastTime = (row.querySelector(".time, .time-text")?.textContent || "").trim();
      const unreadText = (row.querySelector(".notice-badge, .unread-num, .badge")?.textContent || "").trim();
      const unreadCount =
        typeof vueSource?.unreadCount === "number"
          ? vueSource.unreadCount
          : parseInt(unreadText, 10) || 0;

      let sender = "unknown";
      if (vueSource && typeof vueSource.lastIsSelf === "boolean") {
        sender = vueSource.lastIsSelf ? "me" : "hr";
      } else if (lastMsg.startsWith("[已读]") || lastMsg.startsWith("[送达]") || readStatusText) {
        sender = "me";
      } else if (unreadCount > 0) {
        sender = "hr";
      }

      entries.set(chatId, {
        external_chat_id: String(chatId),
        ...(view ? {offset_px: Math.max(0,Math.floor(view.top+row.getBoundingClientRect().top-view.y-80))} : {}),
        company_name: companyName,
        hr_name: hrName,
        hr_title: hrTitle,
        job_title: jobTitle,
        last_message_id: String(vueSource?.lastMid || vueSource?.lastMsgId || ""),
        last_message_preview: lastMsg,
        last_message_sender: sender,
        last_message_time: lastTime,
        unread_count: unreadCount,
        read_status_text: readStatusText,
      });
    }
  }
"""

_SUMMARIZE_JS = r"""
  const conversations = [...entries.values()];
  return {
    conversations,
    epoch: performance.timeOrigin,
    hash_payload: conversations.map((c) => ({
      id: c.external_chat_id,
      mid: c.last_message_id,
      time: c.last_message_time,
      sender: c.last_message_sender,
      msg: c.last_message_preview,
      unread: c.unread_count,
      read: c.read_status_text,
    })),
  };
"""

# Only ordinary, scheduled scans visit virtualized rows. The passive readback
# deliberately has no scrolling, navigation or page-control code.
BOSS_CHAT_LIST_EVAL_JS = r"""
async ({ maxItems, chatIds }) => {
  if (location.origin !== "https://www.zhipin.com" || !/^\/web\/geek\/chat(?:\/|$)/.test(location.pathname))
    throw new Error("不在 BOSS 聊天页");
""" + _ROWS_JS + _COLLECT_JS + r"""
  const scroll = [...document.querySelectorAll(lists)]
    .find(el => el.scrollHeight > el.clientHeight + 10);
  const oldTop = scroll?.scrollTop;
  try {
    if (!scroll) collect();
    else {
      for (let n = 0; n < 24 && entries.size < max; n++) {
        scroll.scrollTop = n * Math.max(100, scroll.clientHeight * 0.8);
        scroll.dispatchEvent(new Event("scroll"));
        await new Promise(r => setTimeout(r, 220));
        collect();
        if (scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1) break;
      }
    }
  } finally {
    if (scroll) scroll.scrollTop = oldTop;
  }
""" + _SUMMARIZE_JS + "\n}"

# Redeem only an existing, explicitly agent-owned TaskSpace by ID. Check
# ownership and the same tab again before releasing any result.
_PINNED_JS = r"""
async function pinnedInbox() {
  const owned = async () => {
    const spaces = (await listTaskSpaces()).filter(s => (s.id ?? s.spaceId) === INPUT.spaceId);
    return spaces.length === 1 && spaces[0].ownership === "agent";
  };
  const blocked = {signal: "blocked"};
  if (!await owned()) return blocked;
  const task = await taskSpace(INPUT.spaceId);
  const validTab = async () => task.spaceId === INPUT.spaceId &&
      (task.ownership === undefined || task.ownership === "agent") &&
      (await task.pages()).filter(p => p.label === INPUT.pageLabel).length === 1;
  if (!await validTab()) return blocked;
  const page = task.page(INPUT.pageLabel);
  const href = await page.url();
  if (page.label !== INPUT.pageLabel ||
      !/^https:\/\/www\.zhipin\.com\/web\/geek\/chat\/?(?:[?#].*)?$/.test(href)) return blocked;
  const result = await page.evaluate(async (req) => {
    const {maxItems} = req;
    const chatIds = req.full ? null : req.chatIds;
    const blocked = {signal: "blocked"};
    const rightPage = () => location.href === req.href &&
      location.origin === "https://www.zhipin.com" && /^\/web\/geek\/chat\/?$/.test(location.pathname) &&
      performance.timeOrigin === req.epoch &&
      !document.querySelector(".login-dialog, .login-wrap, .geetest_panel, .verify-wrap, iframe[src*='captcha']");
    if (!rightPage() || (!req.full && (!Array.isArray(chatIds) || !chatIds.length))) return blocked;
""" + OWN_IDENTITY_JS + _ROWS_JS + r"""
    const local = ownId();
    const valid = () => rightPage() && ownId() === local;
    if (!local || await accountKey(local) !== req.accountKey || !valid()) return blocked;
    const roots = [...document.querySelectorAll(lists)];
    if (!roots.length) return {signal: "unavailable"};
    __ACTION__
  }, {...INPUT, href});
  if (!await owned() || !await validTab() || page.label !== INPUT.pageLabel ||
      await page.url() !== href) return blocked;
  return result;
}
let data;
try {
  data = await pinnedInbox();
} catch {
  data = {signal: "unavailable"};
}
emitResult({ok: true, spaceId: INPUT.spaceId, pageLabel: INPUT.pageLabel, data});
"""

_READ_JS = _PINNED_JS.replace("__ACTION__", r"""
    function readVisible() {
""" + _COLLECT_JS + "\n    collect();\n" + _SUMMARIZE_JS + r"""
    }
    const extracted = readVisible();
    return valid() ? {signal: "read", extracted} : blocked;
""")

_WAIT_JS = _PINNED_JS.replace("__ACTION__", r"""
    if (typeof MutationObserver !== "function") return {signal: "unavailable"};
    const fields = ".last-msg-text, .msg-text, .gray, .notice-badge, .unread-num, .badge";
    function incoming(el) {
      const node = el.closest(rows);
      if (!node || !node.isConnected) return false;
      const info = rowInfo(node);
      return !!info && !info.vueSource?.lastIsSelf;
    }
    function relevant(record) {
      const el = record.target.nodeType === 3 ? record.target.parentElement : record.target;
      if (!el || !roots.some(root => root.contains(el))) return false;
      if (record.type === "attributes" || el.closest(fields)) return incoming(el);
      for (const added of record.addedNodes) {
        if (added.nodeType !== 1) continue;
        if (added.matches(fields) && incoming(added)) return true;
        for (const preview of added.querySelectorAll(fields)) if (incoming(preview)) return true;
      }
      return false;
    }
    return new Promise(resolve => {
      const events = ["pagehide", "beforeunload", "hashchange", "popstate"];
      const stop = () => finish("blocked");
      let timer;
      const observer = new MutationObserver(records => check(records));
      function finish(signal) {
        observer.disconnect();
        clearTimeout(timer);
        for (const event of events) window.removeEventListener(event, stop);
        resolve({signal});
      }
      function check(records) {
        try {
          if (!valid() || roots.some(root => !root.isConnected)) return stop();
          if (!records) return finish("idle");
          if (records.some(relevant)) finish("changed");
        } catch { finish("unavailable"); }
      }
      try {
        timer = setTimeout(() => check(null), req.timeoutMs);
        for (const event of events) window.addEventListener(event, stop);
        for (const root of roots) {
          observer.observe(root, {childList: true, subtree: true, characterData: true,
            attributeFilter: ["data-last-mid", "data-last-msg-id", "data-unread-count"]});
        }
        for (const root of ownRoots()) {
          observer.observe(root, {attributeFilter: ["data-uid", "data-encrypt-geek-id"], childList: true});
        }
      } catch { finish("unavailable"); }
    });
""")


@dataclass(frozen=True)
class BossInboxPage:
    """A single document observed during the adapter's last normal scan."""

    space_id: int
    label: str
    epoch: float
    scope: frozenset[str] | None = None
    full_account: str = ""
    positions: dict | None = None

    @classmethod
    def from_scan(cls, result: BrowserActionResult, chat_ids: list[str] | None) -> BossInboxPage | None:
        extracted = result.data.get("extracted")
        epoch = extracted.get("epoch") if isinstance(extracted, dict) else None
        if not (result.success and result.status in ("ok", "no_change")
                and result.space_id and result.space_id > 0 and result.page_label and result.page_label.strip()
                and isinstance(epoch, (float, int)) and epoch > 0
                and re.fullmatch(r"https://www\.zhipin\.com/web/geek/chat/?(?:[?#].*)?", result.url)):
            return None
        return cls(result.space_id, result.page_label, epoch, frozenset(chat_ids) if chat_ids is not None else None)

    async def run(
        self,
        executor: HybridBrowserExecutor,
        page: tuple[int, str, str],
        chat_ids: list[str] | None,
        *,
        timeout_ms: int | None = None,
        max_items: int = 30,
        last_hash: str | None = None,
    ) -> tuple[str, BrowserActionResult | None]:
        """Run a bounded wait, or (without a timeout) read the visible rows once."""
        if (
            not isinstance(page, tuple) or len(page) != 3 or type(page[0]) is not int
            or page[:2] != (self.space_id, self.label)
            or not isinstance(page[2], str) or not re.fullmatch(r"boss:[a-f0-9]{64}", page[2])
            or not isinstance(chat_ids, list) or not chat_ids
            or any(not isinstance(k, str) or not k.strip() or k != k.strip()
                   or re.fullmatch(r"boss_chat_\d+|0|-1|null|undefined", k, re.I) for k in chat_ids)
            or (self.scope is not None and not self.scope.issuperset(chat_ids))
        ):
            return "blocked", None
        waiting = timeout_ms is not None
        if waiting and (type(timeout_ms) is not int or not 1 <= timeout_ms <= 20_000):
            return "blocked", None
        try:
            result = await executor.runner.run_script(
                _WAIT_JS if waiting else _READ_JS,
                payload={"spaceId": self.space_id, "pageLabel": self.label, "epoch": self.epoch,
                         "accountKey": page[2], "chatIds": list(dict.fromkeys(chat_ids)),
                         "full": bool(self.full_account and self.full_account == page[2]),
                         "timeoutMs": timeout_ms, "maxItems": max_items},
                track_control=False, timeout_sec=5 + (timeout_ms or 0) / 1000,
                tier="L1", restore_pii=False,
                action_label="等待 BOSS 会话变化" if waiting else "读取 BOSS 会话变化",
            )
        except Exception:
            return "unavailable", None
        if not result.success or result.status != "ok":
            return "unavailable", None
        if (result.space_id, result.page_label) != (self.space_id, self.label):
            return "blocked", None
        signal = result.data.get("signal")
        if signal == "blocked" or (waiting and signal in ("changed", "idle")):
            return signal, None
        extracted = result.data.get("extracted")
        if (waiting or signal != "read" or not isinstance(extracted, dict)
                or not isinstance(extracted.get("conversations"), list)
                or not isinstance(extracted.get("hash_payload"), list)):
            return "unavailable", None
        result.dom_hash = normalize_dom_hash(extracted["hash_payload"])
        if last_hash and result.dom_hash == last_hash:
            result.status = "no_change"
        return "read", result

# Bounded windows with overlap. A short/empty DOM is not proof of exhaustion.
FULL_LIST_JS = r"""
async ({account, offset, maxItems}) => {
  const chatIds = null;
""" + OWN_IDENTITY_JS + _ROWS_JS + _COLLECT_JS + r"""
  const user = ownId();
  const valid = () => user && user === ownId() && location.origin === 'https://www.zhipin.com'
      && /^\/web\/geek\/chat\/?$/.test(location.pathname)
      && !document.querySelector('.login-dialog,.geetest_panel,.verify-wrap,iframe[src*="captcha"]');
  if (!valid() || await accountKey(user) !== account || !valid()) return {blocked:true};
  const roots = [...document.querySelectorAll(lists)];
  if (!roots.length) return {blocked:true};
  const el = roots.find(n => n.clientHeight && n.scrollHeight > n.clientHeight+2);
  const old = el?.scrollTop;
  let end = false, next = offset;
  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  function result() {
""" + _SUMMARIZE_JS + r"""
  }
  try {
    if (!el) {
      collect(); await sleep(450);
      if (!valid()) return {blocked:true};
      collect(); end = entries.size > 0 && !roots.some(n=>n.scrollHeight>n.clientHeight+2);
    } else {
      for(let i=0; i<10 && entries.size<110; i++){
        el.scrollTop=next;
        el.dispatchEvent(new Event('scroll'));
        await sleep(240);
        if (!valid() || !el.isConnected) return {blocked:true};
        collect({top: el.scrollTop, y: el.getBoundingClientRect().top});
        next=Math.floor(el.scrollTop+el.clientHeight*0.72);
        if (el.scrollTop+el.clientHeight>=el.scrollHeight-2){
          const h=el.scrollHeight;
          await sleep(650);
          if(!valid()) return {blocked:true};
          if(h===el.scrollHeight && !el.querySelector('[aria-busy=true],.loading:not([style*="display: none"])')){
            end=entries.size>0 && entries.size<max;break;
          }
        }
      }
    }
    if(!valid()) return {blocked:true};
    return {...result(),next:end?0:next,end};
  } finally { if(el) el.scrollTop=old; }
}
"""
