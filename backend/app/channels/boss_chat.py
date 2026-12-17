"""BOSS conversations: lock the current pane and verify writes against new messages."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.browser.contracts import (
    BossThreadMessage,
    BossThreadSnapshot,
    BrowserActionResult,
    HitlRequest,
    PIIScrubberProtocol,
)
from app.browser.ego_runner import mask_sensitive_text, normalize_dom_hash
from app.browser.hybrid_executor import IN_PAGE_HITL_DETECTOR_JS, HybridBrowserExecutor
from app.browser.space_manager import RESOLVE_SPACE_AND_PAGE_JS
from app.channels.boss_discovery import BOSS_SPACE_NAME
from app.channels.boss_identity import OWN_IDENTITY_JS

BOSS_CHAT_URL = "https://www.zhipin.com/web/geek/chat"
GREETING_NOTICES = {
    "greeting_pending": "BOSS 仍显示发送中，请先到原会话核对，勿重复发送。",
    "greeting_failed": "BOSS 显示招呼发送失败。请先核对原会话，确认未送达后再重试原消息，勿重复开聊。",
}
BeforeAction = Callable[[], Awaitable[bool]]

# Revalidate the observer's document and signed-in candidate in the same
# renderer turn as the normal thread/recipient checks, including each click.
_WATCH_GUARD = r"""
  if (req.accountKey) {
""" + OWN_IDENTITY_JS + r"""
    const here = () => location.origin === "https://www.zhipin.com" &&
      /^\/web\/geek\/chat\/?$/.test(location.pathname) && performance.timeOrigin === req.epoch;
    if (!here()) return null;
    const id = ownId();
    if (!id || await accountKey(id) !== req.accountKey || !here() || ownId() !== id) return null;
  }
"""

# page.evaluate serializes a single function, without its surrounding lexical scope.
# Inline the same pane resolver into both the read and the synchronous click checks.
_PANE_DOM = r"""
  if (location.origin !== "https://www.zhipin.com" || !/^\/web\/geek\/chat\/?$/.test(location.pathname)) return null;
  const visible = (e) => {
    if (!e) return false;
    const style = getComputedStyle(e);
    const r = e.getBoundingClientRect();
    return style.display !== "none" && style.visibility !== "hidden" &&
      style.opacity !== "0" && r.width > 0 && r.height > 0;
  };
  const all = (root, sel) => [...root.querySelectorAll(sel)].filter(visible);
  const one = (root, sel) => {
    const found = all(root, sel);
    return found.length === 1 ? found[0] : null;
  };
  const text = (e) => String(e?.innerText || e?.textContent || "").trim();
  const enabled = (e) => visible(e) && !e.matches(".disabled,.unable,[disabled],[aria-disabled='true']");
  const id = (v) => {
    if (typeof v === "number" && !Number.isSafeInteger(v)) return "";
    const s = String(v ?? "").trim();
    return !s || /^(?:0|-1|null|undefined|boss_chat_\d+)$/i.test(s) ? "" : s;
  };
  const pane = one(document, ".chat-conversation");
  if (!pane) return null;
  // A selected sidebar row can change before the conversation body. Never use it as
  // the sole proof of the recipient, and never fall back to a global editor.
  const sources = [pane, pane.querySelector(".chat-controls"), pane.querySelector(".chat-editor"),
    pane.querySelector(".chat-record"), pane.querySelector(".chat-position-content"),
    ...[...pane.querySelectorAll("[d-c='62009'], [d-c='62011']")].map(e => e.parentElement)]
    .map(e => e?.__vue__?.conversation$ || e?.__vue__?.$props?.conversation)
    .filter(Boolean);
  const conv = sources.find(c => id(c.encryptBossId) || id(c.uid)) || {};
  const encryptBossId = id(conv.encryptBossId || pane.dataset?.encryptBossId);
  const uid = id(conv.uid || pane.dataset?.uid);
  if (!encryptBossId && !uid) return null;
  const selected = document.querySelector(".user-list .friend-content.selected, .user-list li.selected, .friend-list li.selected");
  const side = selected?.__vue__?.$props?.source || selected?.closest("li")?.__vue__?.$props?.source;
  const sideSources = [selected?.dataset || {}, side || {}];
  sources.push(pane.dataset || {});
  for (const src of [...sources, ...sideSources]) {
    if ((id(src.encryptBossId) && encryptBossId && id(src.encryptBossId) !== encryptBossId) ||
        (id(src.uid) && uid && id(src.uid) !== uid)) return null;
  }
  const position = pane.querySelector(".position-content, .job-info");
  const linkId = position?.querySelector("a[href*='/job_detail/']")?.href?.match(/\/job_detail\/([^/?#]+)\.html/)?.[1];
  const jobs = new Set([linkId, ...sources.map(c => c.encryptJobId), conv.job?.encryptJobId, position?.dataset?.encryptJobId]
    .map(id).filter(Boolean));
  if (jobs.size > 1) return null;
  const jobId = [...jobs][0] || "";
  if (jobId && sideSources.some(s => id(s.encryptJobId) && id(s.encryptJobId) !== jobId)) return null;
  const editor = one(pane, "#chat-input, .chat-input[contenteditable='true'], textarea.chat-input");
  const input = () => String(editor?.value ?? editor?.innerText ?? editor?.textContent ?? "").replace(/\r\n?/g, "\n");
  const richDraft = () => Boolean(editor?.querySelector("img, video, a, [contenteditable='false']") ||
    pane.querySelector(".file-preview, .image-preview, .quote-message"));
  const draftPresent = () => richDraft() || !!input().replace(/^\n$/, "") || !!editor.textContent;
  const hasDraft = editor ? draftPresent() : null;
  const list = pane.querySelector(".chat-message, .message-content, ul.im-list");
  // BOSS inserts a comparison card even into brand-new, empty threads.
  // Text alone is not enough: an actual HR message may quote that exact title.
  const isComparison = row => {
    const m = row.__vue__?.$props?.message;
    return m?.bizType === 317 && m.type === 4 && m.isSelf === false &&
      m.text === "你与该职位竞争者PK情况" &&
      text(row.querySelector(".message-card-top-title")) === m.text;
  };
  const rows = list ? all(list, "li.message-item").filter(row => !isComparison(row)) : [];
  const loading = !list || all(pane, ".loading, .message-loading, [aria-busy='true']").length > 0;
  const hasMessages = loading ? null : Boolean(rows.length || [...sources, side].some(c =>
    c?.lastText || id(c?.lastMid || c?.lastMsgId) || Number(c?.unreadCount) > 0));
  const target = { encryptBossId, uid, jobId, hasDraft, hasMessages };
"""

BOSS_CHAT_TARGET_JS = (
    "async function getActiveBossChatId(page) {\n  return await page.evaluate(() => {\n"
    + _PANE_DOM
    + "    return target;\n  });\n}\n"
)

_SELECT_JS = r"""
async function selectBossConversationRow(page, chatId, pin = null, diagnostic = {}) {
  const matches = a => a && chatId && (a.encryptBossId === chatId || a.uid === chatId);
  if (matches(await getActiveBossChatId(page))) return true;
  // Only click actual conversation rows. Virtual lists require scrolling the sidebar,
  // not searching the document for an arbitrary matching data-id.
  for (let step = -1; step < 21; step++) {
    const found = await page.evaluate(async req => {
""" + _WATCH_GUARD + r"""
      const wanted = req.chatId;
      const candidates = document.querySelectorAll(".user-list li[role='listitem'], .friend-list li, .chat-user-list .friend-content, .geek-list-item");
      for (const row of candidates) {
        const fc = row.querySelector(".friend-content") || row;
        const source = row.__vue__?.$props?.source || fc.__vue__?.$props?.source;
        const ids = [source?.encryptBossId, source?.uid, row.dataset?.encryptBossId, row.dataset?.uid, row.dataset?.id,
                     fc.dataset?.encryptBossId,fc.dataset?.uid];
        if (!ids.some(v => String(v || "") === wanted)) continue;
        fc.click();
        return true;
      }
      return false;
    }, {chatId, ...pin});
    if (found) {
      diagnostic.reason="会话身份未匹配";
      for (let attempt = 0; attempt < 12; attempt++) {
        await page.waitForTimeout(200);
        const actual=await getActiveBossChatId(page);
        if(matches(actual)) return true;
        diagnostic.reason=actual ? "会话身份未匹配" : "会话面板未就绪";
      }
      return false;
    }
    if (pin && pin.position == null) return false;
    if (pin && step > 4) return false; // Watched summaries must still be rendered on the original page.
    const more = await page.evaluate((n) => {
      const el = [...document.querySelectorAll(".user-list-content, .chat-user-list, .friend-list, .user-list")]
        .find(e => e.scrollHeight > e.clientHeight + 20);
      if (!el || (n > 0 && el.scrollTop + el.clientHeight >= el.scrollHeight - 1)) return false;
      el.scrollTop = n < 0 ? -n-1 : n * Math.floor(el.clientHeight * 0.75);
      el.dispatchEvent(new Event("scroll"));
      return true;
    }, pin ? -1-Math.max(0,pin.position+[0,-350,350,-700,700,1050][step+1]) : step+1);
    if (!more) return false;
    await page.waitForTimeout(300);
  }
  return false;
}
"""

_MESSAGES_DOM = r"""
  if (!req.chatId || (encryptBossId !== req.chatId && uid !== req.chatId) ||
      (req.expectedJobId && jobId !== req.expectedJobId) || loading) return null;

  const messages = [];
  let requestControl = null;
  const uniqueName = (...values) => {
    const names = new Set(values.map(v => String(v ?? "").trim()).filter(Boolean));
    return names.size === 1 ? [...names][0] : "";
  };
  for (const row of rows) {
    const m = row.__vue__?.$props?.message || {};
    const label = text(row);
    if (Number(m.bizType) === 317 || /查看更多高薪职位/.test(label)) continue;
    const mid = id(m.mid ?? row.dataset?.mid);
    const mine = row.classList.contains("item-myself");
    const theirs = row.classList.contains("item-friend");
    let sender = "system";
    if (!row.classList.contains("item-system")) {
      if (!theirs && (m.isSelf === true || (m.isSelf == null && mine))) sender = "me";
      if (!mine && (m.isSelf === false || (m.isSelf == null && theirs))) sender = "hr";
    }
    const card_buttons = all(row, ".message-card-buttons .card-btn, .card-btn, button, a")
      .filter(enabled).map(text).filter(s => s && s.length <= 24);
    const body = row.querySelector(".message-text, .text-content") || row;
    const content = String(m.text || body.innerText || body.textContent || "").replace(/\r\n?/g, "\n");
    // A BOSS request can stay in the sidebar after the two buttons are disabled.
    // Never treat a free-text imitation or a WeChat confirmation as a file request.
    const card = row.querySelector(".message-card-wrap");
    const request = card && card.querySelector(".dialog-icon.resume") &&
      /^(?:我想要一份您的附件简历[，,]您是否同意|想要您的简历|请求您的简历|发一份简历)[？?]?$/.test(
        text(card.querySelector(".message-card-top-title")).replace(/\s/g, ""));
    const accepts = request ? all(card, ".message-card-buttons .card-btn")
      .filter(e => enabled(e) && /^(同意|发简历)$/.test(text(e))) : [];
    const notice = row.classList.contains("item-system") && sender === "system" ? label.trim() : "";
    const sentFile = notice.match(/^您的附件简历\s*(.{1,160}?)\s*已发送给Boss点击查看附件[。！!]?$/i)?.[1]?.trim();
    const alreadySent = Boolean(sentFile ||
      /^(?:对方已同意，您的附件简历已发送给对方|对方已查看了?您的附件简历)[。！!]?$/.test(notice));
    const attachment = row.querySelector(".resume-card, .message-resume, .attachment-resume, [data-type='resume']");
    // Plain BOSS texts carry an empty resume object, even without a file.
    // A nested payload or a visible resume card must still win over text.
    const plainText = m.type === 1 && m.messageType === "text" && !m.fileName;
    const resume = [m.resume, m.body?.resume].find(v =>
      v && !(plainText && typeof v === "object" && !Object.keys(v).length));
    const isResume = !!(attachment || resume || /^(resume|resume_sent|attachment_resume)$/.test(m.messageType));
    const fileLabel = attachment?.querySelector(".resume-name, .file-name, [data-resume-name]");
    const filename = uniqueName(resume?.fileName || resume?.name, m.fileName,
      fileLabel?.dataset?.resumeName, text(fileLabel));
    let msg_type = sender === "system" || m.type === 4 ? "system_card" : m.type === 3 ? "greeting" : "text";
    if (isResume && sender === "me") msg_type = "resume_sent";
    else if (sender === "hr" && accepts.length === 1) {
      msg_type = "resume_request";
      requestControl = accepts[0];
    }
    else if (sender === "hr" && request) msg_type = "system_card";
    else if (sender === "hr" && /交换微信|换微信/.test(label) && card_buttons.includes("同意")) msg_type = "wechat_request";
    else if (sender !== "me" && /复制微信号|对方的?微信号|已交换微信|已同意交换微信/.test(label)) msg_type = "wechat_exchanged";
    else if (sender === "me" && /请求与对方交换微信|发起了交换微信|等待对方同意/.test(label)) msg_type = "wechat_request";
    else if (m.messageType === "interview" || label.includes("面试邀请")) {
      const condition = Number(m.interview?.condition ?? m.body?.interview?.condition);
      if ([4, 5].includes(condition) || row.querySelector(".icon-interview-reject")) msg_type = "system_card";
      else if (condition === 3 || label.includes("已接受面试") || row.querySelector(".icon-interview-accept")) msg_type = "interview_card";
      else msg_type = "text";
    }
    // Only a status belonging to this message counts. Never parse "已读" from free text.
    const state = String(m.sendStatus ?? m.status ?? "").toLowerCase();
    const badge = text(row.querySelector(".status-read, .read-tag, .message-status")).replace(/^\[|\]$/g, "");
    let status = "";
    if (state === "read" || badge === "已读") status = "read";
    else if (state === "delivered" || badge === "送达" || badge === "已送达") status = "delivered";
    else if (state === "sent" || state === "success" || badge === "已发送") status = "sent";
    else if (conv.lastIsSelf === true && mid && id(conv.lastMid || conv.lastMsgId) === mid) {
      status = ({1: "delivered", 2: "read"})[conv.lastMsgStatus] || "";
    }
    const failed = Boolean(m.failed || /fail|error|retry/.test(state) || /失败|重发/.test(badge) ||
      row.querySelector(".send-fail, .message-error, .message-status.status-error, .resend"));
    const pending = Boolean(m.isSending || /pending|sending|loading/.test(state) || /发送中/.test(badge) ||
      row.querySelector(".sending, .message-status.status-loading") ||
      ((req.requireEmpty || req.receipt) && state === "0"));
    if (failed || pending) status = "";
    let ms = Number(m.time || 0);
    if (ms && ms < 1e11) ms *= 1000;
    const time = ms && !isNaN(new Date(ms).getTime()) ? new Date(ms).toISOString() : "";
    messages.push({mid, sender, text: content, time, msg_type, card_buttons, status, filename,
      ...(alreadySent ? {alreadySent, sentFile} : {}),
      ...(req.receipt ? {failed, pending} : {}),
      recipient: id(m.toUid ?? m.toId), recipientBossId: id(m.toEncryptBossId)});
  }
  const last = messages.at(-1);
  const priorFile = messages.some(m => m.alreadySent || m.msg_type === "resume_sent");
  const anchor = { encryptBossId, uid, jobId, last: last ?
    [last.mid, last.sender, last.text, last.msg_type, last.time, last.card_buttons] : null };
  // First-contact attachments only: validate in the very same renderer turn as
  // each click, not just against a snapshot taken before the authorization callback.
  if (req.greeting && !req.receipt) {
    const expected = req.greeting;
    if (!jobId || jobId !== req.expectedJobId || hasDraft !== false ||
        [...list.querySelectorAll("li.message-item")].filter(row => !isComparison(row)).length !== 1 ||
        messages.length !== 1 ||
        last.sender !== "me" || !last.status || !last.mid || last.mid !== expected.id ||
        /^(?:temp|local|draft|pending)[_-]/i.test(last.mid) || last.text !== expected.text ||
        !["text", "greeting"].includes(last.msg_type) || last.card_buttons.length || last.filename ||
        (last.recipient && last.recipient !== uid) ||
        (last.recipientBossId && last.recipientBossId !== encryptBossId)) return null;
    const m = rows[0].__vue__?.$props?.message;
    if (m?.interview || m?.body?.interview || /interview|wechat|weixin|resume|card/i.test(m?.messageType || "")) return null;
    for (const c of [conv, side]) {
      if (!c) continue;
      const latestId = id(c.lastMid || c.lastMsgId);
      if (c.lastIsSelf === false || (latestId && latestId !== last.mid) || Number(c.unreadCount) > 0 ||
          Number(c.requestResume) > 0 || Number(c.requestWeiXin) > 0) return null;
    }
  }
"""

_READ_DOM = r"""
  const scroller = [list, ...list.querySelectorAll(".message-content, .chat-message-content, .scroll-container")]
    .find(e => e.scrollHeight > e.clientHeight + 2) || list;
  if (req.scroll) {
    scroller.scrollTop = req.scroll === "up" ? 0 : scroller.scrollHeight;
    scroller.dispatchEvent(new Event("scroll"));
    return true;
  }
  const top = text(pane.querySelector(".top-info, .base-info")).split(/[\r\n]+/);
  const jobText = text(position).replace(/[\uE031-\uE03A]/g, c => String(c.codePointAt(0) - 0xE031));
  const wx = messages.findLast(m => m.msg_type === "wechat_exchanged");
  return {
    ...target, anchor, messages,
    company_name: conv.brandName || side?.brandName || top[1] || "",
    hr_name: conv.name || side?.name || top[0] || "",
    hr_title: conv.title || side?.title || top[2] || "",
    job_title: conv.jobName || side?.jobName || text(position?.querySelector(".position-name, .job-name, a")),
    city: conv.cityName || side?.cityName || text(position?.querySelector(".city, .job-city")) || jobText.match(/北京|杭州|广州|深圳|西安|上海|成都|武汉|南京/)?.[0] || "",
    salary_range: jobText.match(/\d+[-~]\d+(?:[kK]|元\/[天日月])[^\s]*/)?.[0] || "",
    hr_wechat_in_card: wx?.text.match(/(?:对方的?|HR)?微信号?[:：\s]*([A-Za-z][A-Za-z0-9_-]{4,23}|1[3-9]\d{9})/)?.[1] || "",
    can_send_resume: enabled(one(pane, ".chat-controls .toolbar-btn[d-c='62009'], .chat-controls .btn-resume")),
    can_exchange_wechat: enabled(one(pane, ".chat-controls .btn-weixin")),
    resume_already_sent: priorFile,
    wechat_request_already_sent: messages.some(m => m.sender === "me" && m.msg_type === "wechat_request"),
  };
"""

_READ_JS = (
    "async function readBossPane(req) {\n" + _WATCH_GUARD + _PANE_DOM + _MESSAGES_DOM + _READ_DOM + "}\n"
    + r"""
async function extractOpenBossThread(page, req) {
  if (!await page.evaluate(readBossPane, {...req, scroll: "down"})) return null;
  await page.waitForTimeout(300);
  const latest = await page.evaluate(readBossPane, req);
  if (!latest || (latest.hasMessages && !latest.messages.length)) return null;
  let merged = latest.messages, reachedStart = false;
  const seen = new Set(merged.map(m => m.mid).filter(Boolean));
  if (req.history && merged.length && merged.length < req.maxMessages) {
    // Merge overlapping virtual-list windows by stable ID. Never infer order from
    // an unrelated, non-overlapping window or leave the pane scrolled into the past.
    for (let i = 0; i < 20 && merged.length < req.maxMessages; i++) {
      if (!await page.evaluate(readBossPane, {...req, scroll: "up"})) return null;
      await page.waitForTimeout(450);
      const older = await page.evaluate(readBossPane, req);
      if (!older) return null;
      const overlap = older.messages.findIndex(m => seen.has(m.mid));
      if (overlap <= 0) {reachedStart = overlap===0 && !!merged[0]?.mid && older.messages[0]?.mid===merged[0].mid; break;}
      const prefix = older.messages.slice(0, overlap);
      for (const m of prefix) if (m.mid) seen.add(m.mid);
      merged = [...prefix, ...merged];
    }
    if (!await page.evaluate(readBossPane, {...req, scroll: "down"})) return null;
    await page.waitForTimeout(350);
  }
  const final = await page.evaluate(readBossPane, req);
  if (!final || JSON.stringify(latest.anchor) !== JSON.stringify(final.anchor)) return null;
  return {...final, history_complete: reachedStart && merged.length<=req.maxMessages, messages: merged.slice(-req.maxMessages),
    resume_already_sent: final.resume_already_sent || merged.some(m => m.alreadySent || m.msg_type === "resume_sent")};
}
"""
)

_BOSS_CHAT_HELPERS_JS = BOSS_CHAT_TARGET_JS + _SELECT_JS + _READ_JS

_WRITE_DOM = r"""
  const stop = error => ({error});
  if (req.retryId) {
    // Re-read the exact failed outgoing bubble and the entire suffix at click time.
    const prior = messages.slice(0,-1);
    const prev = prior.at(-1);
    const beforeLast = prev ? [prev.mid,prev.sender,prev.text,prev.msg_type,prev.time,prev.card_buttons] : null;
    if (JSON.stringify({...anchor,last:beforeLast}) !== JSON.stringify(req.anchor) ||
        JSON.stringify(prior.map(m=>m.mid)) !== JSON.stringify(req.beforeIds) ||
        !last || last.mid !== req.retryId || last.sender !== "me" || !last.failed || last.pending ||
        last.status || hasDraft !== false || prior.some(m=>m.mid===last.mid) ||
        (last.recipient && last.recipient!==uid) || (last.recipientBossId && last.recipientBossId!==encryptBossId) ||
        (req.kind==="reply" ? last.text!==req.replyText || !["text","greeting"].includes(last.msg_type) :
          !req.expectedName || last.msg_type!=="resume_sent" || last.filename!==req.expectedName ||
          prior.some(m=>m.alreadySent || m.msg_type==="resume_sent")) ||
        all(document,".dialog-container, .boss-dialog, [role='dialog'], .panel-resume").length)
      return stop("原消息状态改变，未重试");
    const original = [...rows].filter(r=>id(r.__vue__?.$props?.message?.mid ?? r.dataset?.mid)===last.mid);
    const button = original.length===1 && one(original[0],".resend, .send-fail, .message-status.status-error");
    if (!button || !enabled(button) || !/^(?:点击)?(?:重新发送|重发|重试)$/.test(
        text(button)||button.title||button.getAttribute("aria-label")||"")) return stop("无明确的原消息重试入口");
    button.click();
    return {before:{ids:req.beforeIds,lastId:prev?.mid||"",name:req.expectedName,at:req.startedAt}};
  }
  if (JSON.stringify(anchor) !== JSON.stringify(req.anchor) || (hasMessages && !last?.mid))
    return stop("会话或最新消息发生变化，未发送");
  if (req.requireEmpty && hasMessages !== false) return stop("对话已有消息，未重复打招呼");
  const dialogs = all(document, ".dialog-container, .boss-dialog, .boss-popup__wrapper, [role='dialog'], .panel-wechat, .panel-contact, .panel-resume");
  const confirm = req.step === "confirm";
  if (!confirm && dialogs.length) return stop("页面已有弹窗，未操作");
  const click = (button, name = "") => {
    const before = {ids: messages.map(m => m.mid), lastId: last?.mid || "", name, at: Date.now()};
    button.click();
    return {before};
  };
  // Check the live editor on each turn. Native maxlength counts UTF-16 units;
  // contenteditable may only expose the attribute. Never trim an approved draft.
  const greetingLengthError = () => {
    if (req.kind !== "reply" || req.requireEmpty !== true || !editor) return null;
    const attribute = editor.getAttribute?.("maxlength")?.trim();
    const limit = editor.tagName === "TEXTAREA" && editor.maxLength >= 0
      ? editor.maxLength : /^\d+$/.test(attribute) ? Number(attribute) : null;
    return limit !== null && req.replyText.length > limit
      ? stop("首句招呼超过输入框上限（" + limit + "），未发送") : null;
  };
  if (req.step === "submit") {
    const lengthError = greetingLengthError();
    if (lengthError) return lengthError;
    const button = one(pane, "button.btn-send, .btn-send, .send-message");
    if (!enabled(editor) || richDraft() || input() !== req.replyText || !enabled(button) ||
        text(button) !== "发送" || button.closest(".panel-resume, .panel-wechat, .panel-contact"))
      return stop("回复内容或发送按钮无法核实，未发送");
    return click(button);
  }
  if (hasDraft !== false) return stop("输入框已有草稿或无法辨认，未操作");
  if (req.step === "prepare") {
    if (!enabled(editor) || !req.replyText?.trim() || /\{\{[^}]+\}\}/.test(req.replyText))
      return stop("回复内容为空、含未填字段或输入框不可用");
    // No keyboard fallback: a stale global focus could send the draft to another user.
    editor.focus();
    if (document.activeElement !== editor || draftPresent()) return stop("无法确认空白输入框");
    const lengthError = greetingLengthError();
    if (lengthError) return lengthError;
    if (editor.tagName === "TEXTAREA") editor.value = req.replyText;
    else if (editor.isContentEditable) editor.textContent = req.replyText;
    else return stop("无法辨认输入框");
    editor.dispatchEvent(new Event("input", {bubbles: true}));
    return {prepared: input() === req.replyText};
  }
  if (req.kind !== "resume" || priorFile)
    return stop("此会话已有附件或操作类型无效");
  if (req.acceptCard && (last?.msg_type !== "resume_request" || last.sender !== "hr" ||
      !enabled(requestControl) || !req.expectedName || !req.expectedJobId))
    return stop("最新简历请求已失效或文件、岗位不明，未发送");
  if (req.step === "open") {
    const toolbar = one(pane, ".chat-controls .toolbar-btn[d-c='62009'], .chat-controls .btn-resume");
    const button = req.acceptCard ? requestControl : toolbar;
    if (!enabled(button) || (!req.acceptCard && !/^(发送?简历|发送?附件简历)$/.test(text(button))))
      return stop("平台发简历控件不可用");
    const selectedNames = req.expectedName ? [button.dataset?.selectedResumeName,
      conv.selectedResume?.fileName, conv.selectedResumeName, toolbar?.dataset?.defaultResumeName] : [];
    const defaults = new Set([button.dataset?.defaultResumeName, conv.defaultResume?.fileName,
      conv.defaultResumeName, ...selectedNames].map(s => String(s || "").trim()).filter(Boolean));
    if (defaults.size > 1) return stop("平台默认简历信息不一致");
    const name = [...defaults][0] || "";
    // A direct-send control is safe only if the default file is already identifiable.
    const popup = button.getAttribute("aria-haspopup") === "dialog" || button.getAttribute("aria-haspopup") === "true"
      || button.getAttribute("aria-controls") === "panel-resume"
      || (!req.acceptCard && !req.greeting && pane.querySelector(".panel-resume"));
    if ((!name && !popup) || (name && req.expectedName && name !== req.expectedName))
      return stop("未能确认平台默认附件简历，请到 BOSS 核对文件");
    return click(button, name);
  }
  if (!confirm) return stop("未知操作，未发送");
  const panel = one(document, ".panel-resume");
  if (!panel || dialogs.some(d => d !== panel && !d.contains(panel)) ||
      panel.closest(".panel-wechat, .panel-contact") || /微信|手机号|联系方式|上传附件|暂无附件/.test(text(panel)))
    return stop("无法确定是唯一的简历确认弹窗");
  for (const owner of [panel.__vue__?.conversation$, panel.dataset]) {
    if ((owner?.encryptBossId && id(owner.encryptBossId) !== encryptBossId) ||
        (owner?.uid && id(owner.uid) !== uid) || (owner?.encryptJobId && id(owner.encryptJobId) !== jobId))
      return stop("简历弹窗收件人或职位不匹配");
  }
  const selectedFiles = all(panel, ".resume-item.selected, .resume-item.active, .resume-item[aria-checked='true'], [data-resume-selected='true']");
  if (selectedFiles.length > 1) return stop("简历选择不唯一");
  const file = selectedFiles[0];
  const choice = file || panel;
  const labels = all(choice, ".resume-name, .file-name, [data-resume-name]");
  const name = uniqueName(labels[0]?.dataset?.resumeName, text(labels[0]));
  const known = req.openedDefault;
  const selectedMatch = req.expectedName && file && name === req.expectedName &&
    file.matches(".resume-item.selected, .resume-item[aria-checked='true'], [data-resume-selected='true']");
  if (labels.length !== 1 || !name || (req.expectedName && name !== req.expectedName) || (known && name !== known) ||
      (!known && !selectedMatch && !(choice.dataset?.default === "true" || choice.querySelector(".default-tag, .is-default") ||
        /默认(?:附件)?简历/.test(text(choice))))) return stop("未能核实平台已选的附件简历");
  const buttons = all(panel, ".btn-sure-v2, .btn-sure, button").filter(e =>
    enabled(e) && /^(发送|确认发送|确定|确认)$/.test(text(e)) && !e.closest(".panel-wechat, .panel-contact"));
  if (buttons.length !== 1) return stop("简历确认按钮不唯一或未启用");
  return click(buttons[0], name);
"""

_WRITE_JS = (
    "async function writeBossPane(req) {\n" + _WATCH_GUARD + _PANE_DOM + _MESSAGES_DOM + _WRITE_DOM + "}\n"
    + r"""
async function verifyBossSend(page, req, before) {
  // A first greeting can stay in BOSS's sending state after the editor clears.
  // Observe this same pane only; no re-selection, reload, editing or second click.
  const first = req.kind === "reply" && req.step === "submit" && req.requireEmpty === true &&
    !!req.expectedJobId && !before.lastId && !before.ids.length;
  const delays = Array(12).fill(300);
  if (first) delays.push(1000, 2000, 4000, 300);
  const deadline = Date.now() + 19000;
  let seenId = "", seenStatus = "", observedId = "", pending = false;
  for (const interval of delays) {
    const delay = seenId ? 300 : interval;
    if (first && Date.now() + delay >= deadline) break;
    await page.waitForTimeout(delay);
    if (first) {
      const gate = await detectHitlGateInPage(page);
      if (gate) return {verified: false, gate};
    }
    const snap = await page.evaluate(readBossPane, {...req, receipt: true});
    const wasPending = pending;
    pending = false;
    if (!snap || snap.encryptBossId !== req.anchor.encryptBossId ||
        snap.uid !== req.anchor.uid || snap.jobId !== req.anchor.jobId) break;
    const at = before.lastId ? snap.messages.findIndex(m => m.mid === before.lastId) : -1;
    if (before.lastId && at < 0) break;
    const after = snap.messages.slice(at + 1);
    // Some HR-requested files appear only as an outgoing-file system receipt.
    // Require the pre-verified full name, a fresh ID and timestamp and two stable
    // observations. BOSS drops the PDF extension on this specific receipt.
    const mine = after.filter(m => m.sender === "me");
    if (req.kind === "resume" && !req.greeting && req.expectedName && before.name === req.expectedName &&
        after.length === 1 && after[0].sender === "system" && after[0].sentFile && after[0].time &&
        !after[0].failed && !after[0].pending &&
        [before.name, before.name.replace(/\.pdf$/i, "")].includes(after[0].sentFile)) {
      mine.push({...after[0], sender: "me", msg_type: "resume_sent", status: "sent",
        filename: before.name, systemReceipt: true});
    }
    if (!after.length && req.step === "open") {
      const panel = await page.evaluate(() => [...document.querySelectorAll(".panel-resume")].some(e =>
        e.getBoundingClientRect().width && e.getBoundingClientRect().height));
      // Do not emit the candidate's file name. With an explicit expected file,
      // the caller can reconstruct a verified toolbar choice from this boolean.
      if (panel) return req.expectedName
        ? {confirm: true, matchedName: before.name === req.expectedName}
        : {confirm: true, openedDefault: before.name};
    }
    const m = mine[0];
    if (mine.length > 1) break;
    if (first) {
      if (after.length !== mine.length || (observedId && observedId !== m?.mid) ||
          (wasPending && !m) || (seenId && !m?.status)) break;
      observedId = m?.mid || "";
    }
    if (!m || (!first && !m.mid)) { seenId = ""; continue; }
    if ((m.recipient && m.recipient !== snap.uid) || (m.recipientBossId && m.recipientBossId !== snap.encryptBossId)) break;
    const matches = req.kind === "reply"
      ? (m.msg_type === "text" || m.msg_type === "greeting") && m.text === req.replyText
      : m.msg_type === "resume_sent" && before.name && m.filename === before.name;
    if (!matches) break;
    const sentAt = Date.parse(m.time);
    if (m.time && (sentAt < before.at - 3000 || sentAt > Date.now() + 30000)) break;
    if (m.failed) return {verified: false, failed: true,
      failedId: !m.pending && m.mid && !before.ids.includes(m.mid) && after.length === 1 &&
        (m.time || before.lastId) ? m.mid : ""};
    if (m.pending) { pending = true; continue; }
    if (!m.mid || !m.status) continue;
    if (before.ids.includes(m.mid) || /^(?:temp|local|draft|pending)[_-]/i.test(m.mid)) break;
    if (!m.time && !before.lastId) break;
    if (seenId === m.mid && (!first || seenStatus === m.status)) {
      return {verified: true, evidence: {
        message_id: m.mid, external_chat_id: snap.encryptBossId === req.chatId ? snap.encryptBossId : snap.uid,
        job_id: snap.jobId, status: m.status, sender: m.sender, kind: req.kind,
        content_verified: true, time: m.time, ...(req.kind === "resume" ? {file_verified: true} : {}),
        ...(m.systemReceipt ? {source: "boss_system_receipt"} : {}),
      }};
    }
    seenId = m.mid;
    seenStatus = m.status;
  }
  return {verified: false, pending};
}

async function dispatchBossMessage(page, req) {
  if (req.kind === "reply" && !req.retryId) {
    const ready = await page.evaluate(writeBossPane, {...req, step: "prepare"});
    if (!ready?.prepared) return fail(ready?.error || "无法确认会话或完整回复内容");
    await page.waitForTimeout(180);
  }
  // The final recipient, job, thread, draft and control checks and click share
  // one synchronous renderer turn. Never issue a second send to resolve doubt.
  const result = await page.evaluate(writeBossPane, req.retryId ? {...req, receipt:true} : req);
  if (!result?.before) return fail(result?.error || "目标会话已改变，未发送");
  const verifySend = await verifyBossSend(page, req, result.before);
  const gate = verifySend.gate || await detectHitlGateInPage(page);
  if (gate) {
    await task.handOff();
    return {ok: false, data: {hitlGate: gate, delivery_stage: "uncertain"}, error: gate.message};
  }
  if (verifySend.confirm) return {ok: true, data: verifySend};
  if (verifySend.failed) return {ok: false, data: {delivery_stage: "uncertain", reason: "greeting_failed", failedId:verifySend.failedId}};
  if (verifySend.pending) return {ok: false, data: {delivery_stage: "uncertain", reason: "greeting_pending"}};
  if (!verifySend.verified) return fail("未能回读本次消息或送达状态，请到 BOSS 核对，勿重复发送", "uncertain");
  return {ok: true, data: {
    externalChatId: req.chatId, evidence: verifySend.evidence,
    ...(req.kind === "reply" ? {sentReply: true, delivery_stage: "greeted"}
      : {sentResume: true, delivery_stage: "resume_sent"}),
  }};
}
"""
)

_CHAT_GATE_JS = IN_PAGE_HITL_DETECTOR_JS + r"""
function fail(error, delivery_stage = "failed") {
  return {ok: false, error, data: {delivery_stage}};
}
const isChat = url => /^https:\/\/www\.zhipin\.com\/web\/geek\/chat(?:[/?#]|$)/.test(url);
async function withChat(action) {
  if (!task || !page) return fail("原聊天标签页已不可用，未切换会话");
  const gate = await detectHitlGateInPage(page);
  if (gate) {
    await task.handOff();
    return {ok: false, data: {hitlGate: gate, delivery_stage: "failed"}, error: gate.message};
  }
  if (!isChat(await page.url())) return fail("不在 BOSS 聊天页");
  return await action();
}
"""

_SESSION_JS = RESOLVE_SPACE_AND_PAGE_JS + _CHAT_GATE_JS + r"""
const {task, page} = await resolveSpaceAndPage(INPUT.spaceId ?? null, INPUT.spaceName, INPUT.pageLabel || "p1");
"""

# The first attachment is a continuation of a verified greeting, not permission
# to take over another task, recreate a tab, navigate, scroll or select a contact.
_LOCKED_SESSION_JS = _CHAT_GATE_JS + r"""
async function originalChat() {
  const matches = (await listTaskSpaces()).filter(s => (s.id ?? s.spaceId) === INPUT.spaceId);
  if (matches.length !== 1 || (matches[0].ownership && matches[0].ownership !== "agent")) return {};
  if (INPUT.accountKey && matches[0].ownership !== "agent") return {};
  const task = await taskSpace(INPUT.spaceId);
  if (task.spaceId !== INPUT.spaceId || (task.ownership && task.ownership !== "agent")) return {};
  const tabs = (await task.pages()).filter(p => p.label === INPUT.pageLabel);
  if (tabs.length !== 1) return {};
  const page = task.page(INPUT.pageLabel);
  if (page.label !== INPUT.pageLabel || !isChat(await page.url())) return {};
  if (INPUT.accountKey && !await page.evaluate(async req => {
""" + _WATCH_GUARD + r"""
    return true;
  }, {accountKey: INPUT.accountKey, epoch: INPUT.epoch})) return {};
  return {task, page};
}
const {task, page} = await originalChat();
"""

_LOCKED_FETCH_SCRIPT = _LOCKED_SESSION_JS + _READ_JS + r"""
const result = await withChat(async () => {
  const thread = await page.evaluate(readBossPane, INPUT);
  if (!thread) return fail("原会话已变化或无法核实唯一的本人招呼，未发送附件");
  return {ok: true, data: {thread, externalChatId: INPUT.chatId}};
});
emitResult({...result, spaceId: task?.spaceId, pageLabel: page?.label, url: INPUT.chatUrl});
"""

_FETCH_BODY = r"""
const result = changed ? fail("聊天标签页已改变") : await withChat(async () => {
  const pin = INPUT.accountKey ? {accountKey: INPUT.accountKey, epoch: INPUT.epoch, position: INPUT.position} : null;
  const diagnostic = {};
  const selected = await selectBossConversationRow(page, INPUT.chatId, pin, diagnostic);
  if (!selected) return fail(pin && pin.position!=null ? (diagnostic.reason||"列表定位未命中") : "无法核实目标 BOSS 会话");
  const thread = await extractOpenBossThread(page, INPUT);
  if (!thread) return fail("会话或最新消息正在变化，请稍后核对");
  return {ok: true, data: {thread, externalChatId: INPUT.chatId}};
});
emitResult({...result, spaceId: task?.spaceId, pageLabel: page?.label, url: INPUT.chatUrl});
"""
_WATCH_FETCH_SCRIPT = _LOCKED_SESSION_JS + _BOSS_CHAT_HELPERS_JS + "const changed = !task || !page;\n" + _FETCH_BODY
_FETCH_SCRIPT = _SESSION_JS + _BOSS_CHAT_HELPERS_JS + r"""
const changed = (INPUT.spaceId != null && INPUT.spaceId !== task.spaceId) ||
  (INPUT.pageLabel && (INPUT.pageLabel !== page.label || !isChat(await page.url())));
if (!changed && !isChat(await page.url())) {
  await page.goto(INPUT.chatUrl, {waitUntil: "domcontentloaded", timeout: 30000});
  await page.waitForTimeout(1000);
}
""" + _FETCH_BODY

_SEND_BODY = _READ_JS + _WRITE_JS + r"""
const result = await withChat(async () => {
  if (task.spaceId !== INPUT.spaceId || page.label !== INPUT.pageLabel) return fail("聊天标签页已改变");
  return await dispatchBossMessage(page, INPUT);
});
emitResult({...result, spaceId: task?.spaceId, pageLabel: page?.label, url: INPUT.chatUrl});
"""
_SEND_SCRIPT = _SESSION_JS + _SEND_BODY
_LOCKED_SEND_SCRIPT = _LOCKED_SESSION_JS + _SEND_BODY


def _failed(chat_id: str, key: str, error: str, *, uncertain: bool = False,
            result: BrowserActionResult | None = None) -> BrowserActionResult:
    res = result or BrowserActionResult(success=False)
    res.success = False
    if res.status not in {"awaiting_human", "unavailable"}:
        res.status = "error"
    res.error = error
    res.data = {key: False, "externalChatId": chat_id, "evidence": {},
                "delivery_stage": "uncertain" if uncertain else "failed"}
    return res


def _thread_hash(raw: dict[str, Any]) -> str:
    # Independent of pagination, but bound to the recipient, position and exact
    # most recent message, including its server ID. Repeated "好的" is a new event.
    return normalize_dom_hash(raw["anchor"])


class BossChatMixin:
    executor: HybridBrowserExecutor
    pii_scrubber: PIIScrubberProtocol | None

    async def _chat_run(
        self, script: str, payload: dict[str, Any], scrubber: PIIScrubberProtocol | None,
    ) -> BrowserActionResult:
        writing = script in (_SEND_SCRIPT, _LOCKED_SEND_SCRIPT)
        if payload.get("accountKey"):
            pin = getattr(self, "_last_chat_page", None)
            if (not pin or (pin.space_id, pin.label) != (payload["spaceId"], payload["pageLabel"])
                    or not pin.scope or (payload["chatId"] not in pin.scope and payload["chatId"] not in (getattr(pin, "positions", None) or {}))
                    or script not in (_WATCH_FETCH_SCRIPT, _LOCKED_SEND_SCRIPT)):
                return BrowserActionResult(success=False, status="error", error="监听页已变化")
            payload = {**payload, "epoch": pin.epoch}
            if getattr(pin, "full_account", ""):
                if payload["accountKey"] != pin.full_account:
                    return BrowserActionResult(success=False, status="error", error="账号已变化")
                payload["position"] = (pin.positions or {}).get(payload["chatId"])
        result = await self.executor.runner.run_script(
            script, payload=payload, pii_scrubber=scrubber,
            # Automatic replies must match the approved text byte-for-byte.
            # Never expand a contact placeholder supplied by a model or a page.
            restore_pii=False,
            action_label="正在核验并发送 BOSS 消息" if writing else "正在核对 BOSS 会话与最新消息",
            site_url=BOSS_CHAT_URL, tier="L1",
        )
        gate = result.data.get("hitlGate")
        if isinstance(gate, dict):
            result.success = False
            result.status = "awaiting_human"
            result.tier = "HITL"
            result.hitl = HitlRequest(
                reason=gate.get("reason", "login"),
                message=gate.get("message") or "请接管 BOSS 完成验证。",
                space_id=result.space_id, page_label=result.page_label,
                url=gate.get("url") or result.url, detected_signals=list(gate.get("signals") or []),
            )
        return result

    async def _read_chat(
        self, chat_id: str, space_id: int | None, scrubber: PIIScrubberProtocol | None,
        *, limit: int = 0, job_id: str | None = None, page_label: str | None = None,
        greeting: dict[str, str] | None = None, account_key: str | None = None, receipt: bool = False,
    ) -> BrowserActionResult:
        if not chat_id.strip() or chat_id.startswith("boss_chat_"):
            return BrowserActionResult(success=False, status="error", error="目标会话没有稳定 ID")
        script = _WATCH_FETCH_SCRIPT if account_key else (_LOCKED_FETCH_SCRIPT if greeting else _FETCH_SCRIPT)
        res = await self._chat_run(script, {
            "accountKey": account_key,
            "chatId": chat_id, "spaceId": space_id, "spaceName": BOSS_SPACE_NAME,
            "chatUrl": BOSS_CHAT_URL, "pageLabel": page_label, "expectedJobId": job_id,
            "history": bool(limit), **({"receipt": True} if receipt else {}), "maxMessages": limit or 100, "greeting": greeting,
        }, scrubber)
        raw = res.data.get("thread")
        if res.success and (
            not isinstance(raw, dict) or not isinstance(raw.get("anchor"), dict)
            or chat_id not in (raw.get("encryptBossId"), raw.get("uid"))
            or job_id and raw.get("jobId") != job_id
            or page_label and res.page_label != page_label
            or space_id is not None and res.space_id != space_id
        ):
            return BrowserActionResult(success=False, status="error", error="会话身份或职位无法核实")
        return res

    async def fetch_conversation_thread(
        self, *, external_chat_id: str, space_id: int | None = None, max_messages: int = 25,
        pii_scrubber: PIIScrubberProtocol | None = None, page_label: str | None = None,
        account_key: str | None = None,
    ) -> BossThreadSnapshot:
        scrubber = pii_scrubber or self.pii_scrubber
        res = await self._read_chat(external_chat_id, space_id, scrubber, limit=max(1, int(max_messages)),
                                    page_label=page_label, account_key=account_key)
        if not res.success:
            return BossThreadSnapshot(
                status=res.status if res.status in {"awaiting_human", "unavailable"} else "error",
                external_chat_id=external_chat_id, hitl=res.hitl, space_id=res.space_id, error=res.error,
            )
        raw = res.data["thread"]
        messages: list[BossThreadMessage] = []
        contains_pii = getattr(scrubber, "contains_raw_pii", None)
        for item in raw["messages"]:
            msg = BossThreadMessage.model_validate(item)
            if msg.sender == "me":
                msg.text = mask_sensitive_text(msg.text, scrubber)
            elif contains_pii and contains_pii(msg.text):
                msg.text = mask_sensitive_text(msg.text, scrubber)
            messages.append(msg)
        wx = raw.get("hr_wechat_in_card", "")
        if wx and contains_pii and contains_pii(wx):
            wx = ""
        types = {m.msg_type for m in messages}
        interview = next((m.text for m in reversed(messages) if m.msg_type == "interview_card"), "")
        return BossThreadSnapshot(
            status="ok", external_chat_id=external_chat_id, space_id=res.space_id,
            company_name=raw.get("company_name", ""), hr_name=raw.get("hr_name", ""),
            hr_title=raw.get("hr_title", ""), job_title=raw.get("job_title", ""),
            salary_range=raw.get("salary_range", ""), city=raw.get("city", ""),
            history_complete=raw.get("history_complete") is True, messages=messages, thread_hash=_thread_hash(raw), external_job_id=raw.get("jobId") or "",
            pending_resume_request=bool(messages and messages[-1].msg_type == "resume_request"
                                        and not raw.get("resume_already_sent") and "resume_sent" not in types),
            pending_wechat_request=any(m.msg_type == "wechat_request" and m.sender == "hr" for m in messages),
            wechat_exchanged_in_card="wechat_exchanged" in types, hr_wechat_in_card=wx,
            interview_card_text=interview, resume_already_sent=bool(raw.get("resume_already_sent") or "resume_sent" in types),
            wechat_request_already_sent=bool(raw.get("wechat_request_already_sent")),
            can_send_resume=bool(raw.get("can_send_resume")), can_exchange_wechat=bool(raw.get("can_exchange_wechat")),
        )

    async def _deliver_chat(
        self, *, kind: str, chat_id: str, space_id: int | None, scrubber: PIIScrubberProtocol | None,
        expected_hash: str | None, job_id: str | None, before_action: BeforeAction | None,
        text: str = "", name: str | None = None, require_empty: bool = False, page_label: str | None = None,
        greeting: dict[str, str] | None = None, account_key: str | None = None, accept_card: bool = False,
    ) -> BrowserActionResult:
        reply = kind == "reply"
        key = "sentReply" if reply else "sentResume"
        stage = "greeted" if reply else "resume_sent"
        if reply and (not text.strip() or "{{" in text or "}}" in text):
            return _failed(chat_id, key, "回复为空或含未填字段，未发送")
        if not expected_hash and not greeting and not (reply and require_empty and job_id):
            return _failed(chat_id, key, "缺少已审核的会话版本或首句职位，未操作")
        if before_action is None or await before_action() is not True:
            return _failed(chat_id, key, "授权已失效，未操作")
        read = await self._read_chat(chat_id, space_id, scrubber, job_id=job_id, page_label=page_label,
                                     greeting=greeting, account_key=account_key)
        if not read.success or read.status != "ok" or read.space_id is None or not read.page_label:
            return _failed(chat_id, key, read.error or "未能锁定会话", result=read)
        raw = read.data["thread"]
        if not reply and raw.get("resume_already_sent"):
            return _failed(chat_id, key, "会话中已有附件发送或查看记录，未重复发送")
        if greeting:
            messages = raw.get("messages")
            only = messages[0] if isinstance(messages, list) and len(messages) == 1 else None
            if (not isinstance(only, dict) or only.get("mid") != greeting["id"] or only.get("text") != greeting["text"]
                    or only.get("sender") != "me" or only.get("msg_type") not in ("text", "greeting")
                    or only.get("status") not in ("sent", "delivered", "read") or raw.get("resume_already_sent")):
                return _failed(chat_id, key, "无法核实原会话中唯一的本人招呼，未发送附件")
        if expected_hash is not None and expected_hash != _thread_hash(raw):
            return _failed(chat_id, key, "最新消息已改变，原操作已取消")
        if raw.get("hasDraft") is not False or (require_empty and raw.get("hasMessages") is not False):
            return _failed(chat_id, key, "已有草稿、消息或状态不明，未发送")
        payload = {
            "chatId": chat_id, "chatUrl": BOSS_CHAT_URL, "spaceName": BOSS_SPACE_NAME,
            "spaceId": read.space_id, "pageLabel": read.page_label, "anchor": raw["anchor"],
            "kind": kind, "expectedJobId": job_id, "requireEmpty": require_empty,
            "replyText": text.replace("\r\n", "\n").replace("\r", "\n"), "expectedName": name,
            "greeting": greeting, "accountKey": account_key,
            "acceptCard": bool(accept_card and not greeting and raw.get("messages")
                               and raw["messages"][-1].get("msg_type") == "resume_request"),
        }
        from app.services import boss_receipts as journal
        attempt = None
        # The resume toolbar may either send immediately or open a file picker.
        # A second submit is never a retry: only a freshly observed confirmation
        # dialog on the original, unchanged conversation can reach this branch.
        for step in (["submit"] if reply else ["open", "confirm"]):
            if await before_action() is not True:
                return _failed(chat_id, key, "授权已失效，已停止操作", uncertain=step == "confirm")
            if attempt is None:
                attempt = await journal.begin(payload, raw["messages"])
                if attempt and await before_action() is not True:
                    attempt.kind, attempt.due = "cancelled", None
                    await journal.scope.get()[0].commit()
                    return _failed(chat_id, key, "授权已失效，未发送")
            try:
                res = await self._chat_run(_LOCKED_SEND_SCRIPT if greeting or account_key else _SEND_SCRIPT,
                                           {**payload, "step": step}, scrubber)
            except Exception:
                return _failed(chat_id, key, "外发结果未知，请到 BOSS 核对", uncertain=True)
            if (attempt is not None and not res.success and res.status == "error"
                    and res.data.get("reason") == "greeting_failed" and res.data.get("failedId")
                    and res.data.get("delivery_stage") == "uncertain" and not attempt.retried
                    and not res.hitl and not res.data.get("hitlGate") and await before_action() is True):
                attempt.retried = True
                await journal.scope.get()[0].commit()
                if await before_action() is True:
                    import json
                    res = await self._chat_run(_LOCKED_SEND_SCRIPT, {
                        **payload, "step": step, "retryId": res.data["failedId"],
                        "beforeIds": json.loads(attempt.baseline),
                        "startedAt": int(attempt.created_at.timestamp()*1000),
                    }, scrubber)
                    if not res.success:
                        res.data.update(delivery_stage="uncertain",
                                        reason=res.data.get("reason") or "greeting_failed")
            if attempt is not None and not res.success and res.data.get("delivery_stage") == "failed":
                attempt.kind, attempt.due = "cancelled", None
                await journal.scope.get()[0].commit()
            reason = str(res.data.get("reason") or "")
            if (attempt and attempt.retried and reason == "greeting_failed"
                    and not res.hitl and res.status == "error"):
                return _failed(chat_id, key, "原消息重试后仍未确认，请核对原会话，勿重发。", result=res, uncertain=True)
            if (reply and require_empty and not res.success and res.status == "error"
                    and reason in GREETING_NOTICES and res.data.get("delivery_stage") == "uncertain"):
                unconfirmed = _failed(chat_id, key, GREETING_NOTICES[reason], result=res, uncertain=True)
                unconfirmed.data["reason"] = reason
                return unconfirmed
            if not res.success or res.status != "ok":
                return _failed(chat_id, key, res.error or "发送结果未知，请接管核对", result=res,
                               uncertain=res.data.get("delivery_stage") != "failed")
            if (greeting or account_key) and (res.space_id != space_id or res.page_label != page_label):
                return _failed(chat_id, key, "无法核实原始发送页，请接管核对", result=res, uncertain=True)
            if step == "open" and res.data.get("confirm") is True and not res.data.get(key):
                payload["openedDefault"] = name if res.data.get("matchedName") is True else res.data.get("openedDefault") or ""
                continue
            break
        evidence = res.data.get("evidence")
        if not (
            res.data.get(key) is True and res.data.get("externalChatId") == chat_id
            and res.data.get("delivery_stage") == stage and isinstance(evidence, dict)
            and evidence.get("external_chat_id") == chat_id and evidence.get("job_id") == raw.get("jobId")
            and evidence.get("kind") == kind and evidence.get("sender") == "me"
            and (reply or evidence.get("file_verified") is True)
            and evidence.get("content_verified") is True and evidence.get("status") in {"sent", "delivered", "read"}
            and isinstance(evidence.get("message_id"), str) and evidence["message_id"].strip()
            and all(m.get("mid") != evidence["message_id"] for m in raw["messages"])
        ):
            return _failed(chat_id, key, "缺少可靠消息回执，请核对，勿重复发送", uncertain=True, result=res)
        return res

    async def send_reply(
        self, *, external_chat_id: str, reply_text: str, space_id: int | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None, before_action: BeforeAction | None = None,
        expected_thread_hash: str | None = None, expected_job_id: str | None = None,
        require_empty_thread: bool = False, page_label: str | None = None,
        account_key: str | None = None,
    ) -> BrowserActionResult:
        return await self._deliver_chat(
            kind="reply", chat_id=external_chat_id, text=reply_text, space_id=space_id,
            scrubber=pii_scrubber or self.pii_scrubber, expected_hash=expected_thread_hash,
            job_id=expected_job_id, before_action=before_action, require_empty=require_empty_thread,
            page_label=page_label, account_key=account_key,
        )

    async def send_attachment_resume(
        self, *, external_chat_id: str, accept_card_first: bool = True, space_id: int | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None, before_action: BeforeAction | None = None,
        expected_thread_hash: str | None = None, expected_resume_name: str | None = None,
        expected_job_id: str | None = None, expected_greeting_id: str | None = None,
        expected_greeting_text: str | None = None, page_label: str | None = None,
        account_key: str | None = None,
    ) -> BrowserActionResult:
        """A verified first greeting or an approved HR thread authorizes one native file action."""
        greeting = None
        if expected_greeting_id is not None or expected_greeting_text is not None:
            required = (external_chat_id, page_label, expected_job_id)
            if (type(space_id) is not int or space_id <= 0
                    or not all(isinstance(v, str) and v.strip() for v in required)
                    or not isinstance(expected_greeting_id, str) or not expected_greeting_id.strip()
                    or not isinstance(expected_greeting_text, str) or not expected_greeting_text.strip()
                    or not isinstance(expected_resume_name, str) or not expected_resume_name.strip()
                    or any(c in expected_resume_name for c in ("/", "\\", ":", "\0", "\r", "\n"))
                    or expected_resume_name != expected_resume_name.strip()):
                return _failed(external_chat_id, "sentResume", "首发附件缺少原文件名、招呼凭证或聊天页信息")
            greeting = {
                "id": expected_greeting_id,
                "text": expected_greeting_text.replace("\r\n", "\n").replace("\r", "\n"),
            }
        return await self._deliver_chat(
            kind="resume", chat_id=external_chat_id, name=expected_resume_name, space_id=space_id,
            scrubber=pii_scrubber or self.pii_scrubber, expected_hash=expected_thread_hash,
            job_id=expected_job_id, before_action=before_action, page_label=page_label, greeting=greeting,
            account_key=account_key, accept_card=accept_card_first,
        )

    async def exchange_wechat(
        self, *, external_chat_id: str, accept_card_first: bool = True, space_id: int | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None,
    ) -> BrowserActionResult:
        message = "交换微信需本人到 BOSS 会话中确认。"
        return BrowserActionResult(
            success=False, status="awaiting_human", tier="HITL", error=message, space_id=space_id,
            hitl=HitlRequest(reason="manual_intervention", message=message, space_id=space_id, url=BOSS_CHAT_URL),
            data={"externalChatId": external_chat_id, "wechatActionSent": False, "delivery_stage": "failed"},
        )
