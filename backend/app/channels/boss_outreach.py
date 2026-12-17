"""One authorised BOSS introduction. Opening a chat is not a delivery receipt."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.browser.contracts import (
    BossApplyResult,
    BossDeliveryStage,
    BossGreetingMode,
    BossJobItem,
    BrowserActionResult,
    HitlRequest,
)
from app.browser.ego_runner import mask_sensitive_text
from app.browser.hybrid_executor import IN_PAGE_HITL_DETECTOR_JS
from app.browser.space_manager import RESOLVE_SPACE_AND_PAGE_JS
from app.channels.boss_chat import BOSS_CHAT_TARGET_JS, BOSS_SPACE_NAME, GREETING_NOTICES
from app.channels.boss_discovery import _BOSS_DETAIL_IDENTITY_JS, verified_boss_job_id

_SETTINGS_URL = "https://www.zhipin.com/web/geek/notify-set?ka=notify-set"
_CHECK_SETTINGS = "请接管 BOSS，在「设置打招呼语」关闭自动发送并确认已保存，再重试。"
_NO_AUTH = "未获得本次投递授权或授权已撤销，已停止操作。"

# The settings probe and the single job click are separate runner invocations so that
# the caller can revoke permission (and re-check the account) between them.
_STEP_JS = RESOLVE_SPACE_AND_PAGE_JS + IN_PAGE_HITL_DETECTOR_JS + r"""
const {task, page} = await resolveSpaceAndPage(INPUT.spaceId, INPUT.spaceName, "p1");
async function result(current, data) {
  const url = (await current.url()).split(/[?#]/)[0];
  const envelope = {ok: true, spaceId: task.spaceId, pageLabel: current.label, url, data};
  if (data.hitlGate) await task.handOff();
  return envelope;
}
async function manual(current, message, clicked = false) {
  return result(current, {clicked, hitlGate: {reason: "manual_intervention", message}});
}
async function navigate(url, selector) {
  // After a handoff the user may already have opened the relevant settings
  // panel. Reloading the parent page would discard that selection.
  const onSettings = INPUT.settingsUrl && (await page.url()).split(/[?#]/)[0] === url.split("?")[0];
  if (!onSettings) await page.goto(url, {waitUntil: "domcontentloaded", timeout: 30000});
  let gate = await detectHitlGateInPage(page);
  if (!gate) {
    try { await page.waitForSelector(selector, {state: "visible", timeout: 5000}); }
    catch (_) {} // Explicit checks below decide; a timeout is never evidence of absence.
    gate = await detectHitlGateInPage(page);
  }
  return gate;
}
"""

# Look for a single, explicitly named switch, not an unchecked class, missing
# toast, nearby text, or the unrelated notification switches on the same page.
_VERIFY_DEFAULT_JS = _STEP_JS + r"""
const switches = "[role='switch'], [role='checkbox'], input[type='checkbox']";
const panelSwitch = ".greeting-container .greeting-header .writer h4 .ui-switch";
const nav = ".page-account .account-tab-nav li.nav-list";
async function readGreetingSetting(openPanel = false) {
  return page.evaluate(({selector, panelSwitch, nav, openPanel}) => {
    if (location.origin !== "https://www.zhipin.com" || location.pathname !== "/web/geek/notify-set")
      return null;
    const visible = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" &&
        style.display !== "none" && Number(style.opacity) > 0;
    };
    const named = (text) => /^(?:设置|自动发送|默认发送|自动|默认)?打招呼语$/.test(
      String(text || "").replace(/\s+/g, "")
    );
    const controls = [...document.querySelectorAll(selector)].filter(visible).filter((el) => {
      const label = el.getAttribute("aria-label") ||
        document.getElementById(el.getAttribute("aria-labelledby") || "")?.textContent;
      if (label) return named(label);
      if ([...(el.labels || [])].some((l) => named(l.textContent))) return true;
      const row = el.closest("label, li, [role='group'], .setting-item, .setting-row, .switch-item");
      return row?.querySelectorAll(selector).length === 1 &&
        [...row.querySelectorAll("label, .title, .name, .label, .setting-title")].some(
          (n) => named(n.innerText)
        );
    });
    const custom = [...document.querySelectorAll(panelSwitch)].filter(visible);
    const busy = "[aria-busy='true'], [aria-disabled='true'], [disabled], [inert]";
    if (openPanel && !controls.length && !custom.length) {
      // Only select the named settings tab. Never click a toggle or follow a link.
      const tabs = [...document.querySelectorAll(nav)].filter(el =>
        visible(el) && el.innerText.trim() === "设置打招呼语");
      const interactive = "a, [href], button, input, label, form, [role='link'], .ui-switch, " + selector;
      if (tabs.length !== 1 || tabs[0].closest(busy + ", " + interactive) ||
          tabs[0].querySelector(interactive)) return null;
      tabs[0].click();
      return "panel-opened";
    }
    if (controls.length + custom.length !== 1) return null;
    const el = custom[0] || controls[0];
    if (el.disabled || el.indeterminate || el.closest(busy))
      return null;
    const aria = el.getAttribute("aria-checked");
    if (aria !== null && aria !== "false") return null;
    if (custom.length) {
      const panel = el.closest(".greeting-container");
      const props = el.__vue__?.$props;
      const hidden = el.querySelectorAll("input[type='hidden']");
      if (el.closest("h4")?.innerText.trim() !== "启用招呼语" ||
          panel?.querySelector("[aria-busy='true'], .loading, .is-loading") ||
          panel?.__vue__?.greetingStatus !== 0 || props?.disabled !== false ||
          props.trueValue !== 1 || props.falseValue !== 0 || props.value !== 0 ||
          hidden.length !== 1 || hidden[0].value !== "0") return null;
      return "vue-greeting";
    }
    if (el.type === "checkbox") return el.checked === false ? "checkbox" : null;
    return aria === "false" ? "aria-checked" : null;
  }, {selector: switches, panelSwitch, nav, openPanel});
}
async function verifyDefaultOff() {
  let gate = await navigate(INPUT.settingsUrl, [switches, panelSwitch, nav].join(", "));
  if (gate) return result(page, {hitlGate: gate});
  let source = await readGreetingSetting(true);
  if (source === "panel-opened") {
    try { await page.waitForSelector(panelSwitch, {state: "visible", timeout: 5000}); }
    catch (_) {} // The panel may have been replaced by a login or verification request.
    gate = await detectHitlGateInPage(page);
    if (gate) return result(page, {hitlGate: gate});
    source = await readGreetingSetting();
    if (source !== "vue-greeting") return manual(page, INPUT.instructions);
  }
  await page.waitForTimeout(500);
  gate = await detectHitlGateInPage(page);
  if (gate) return result(page, {hitlGate: gate});
  if (!source || await readGreetingSetting() !== source) return manual(page, INPUT.instructions);
  return result(page, {defaultGreetingOff: true, source});
}
emitResult(await verifyDefaultOff());
"""

_OPEN_JOB_JS = _STEP_JS + BOSS_CHAT_TARGET_JS + r"""
// Some versions open a small composer on the job page instead of navigating.
// Never type there: only the full chat exposes stable thread and message IDs.
function inlineChatUrl({jobId, hrId, selector}) {
  if (location.origin !== "https://www.zhipin.com" ||
      location.pathname !== "/job_detail/" + jobId + ".html") return "";
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" &&
      s.display !== "none" && Number(s.opacity) > 0;
  };
  const editors = [...document.querySelectorAll("textarea, [contenteditable='true']")].filter(visible);
  const buttons = [...document.querySelectorAll(selector)].filter(visible);
  if (editors.length !== 1 || buttons.length !== 1 || document.querySelector(selector) !== buttons[0] ||
      (buttons[0].innerText || "").trim() !== "继续沟通") return "";
  const editor = editors[0];
  const hint = editor.getAttribute("placeholder") || editor.getAttribute("data-placeholder") ||
    editor.getAttribute("aria-label");
  if (hint !== "请简短描述您的问题" || editor.value || editor.textContent ||
      editor.querySelector("img,video,a,[contenteditable='false']")) return "";
  const identity = (__DETAIL_IDENTITY__)();
  if (identity.identity_conflict || identity.external_job_id !== jobId || identity.hr_id !== hrId) return "";
  const link = buttons[0].getAttribute("redirect-url");
  if (!link) return "";
  const url = new URL(link, location.origin);
  if (url.origin !== location.origin || url.username || url.password || url.hash ||
      url.pathname !== "/web/geek/chat" ||
      url.searchParams.getAll("id").length !== 1 || url.searchParams.get("id") !== hrId ||
      url.searchParams.getAll("jobId").length !== 1 || url.searchParams.get("jobId") !== jobId ||
      [...url.searchParams.keys()].some(k => !["id", "jobId", "securityId", "lid"].includes(k))) return "";
  return url.href;
}

async function openTarget() {
  if (task.spaceId !== INPUT.spaceId) return result(page, {state: "wrong_target"});
  const selector = ".btn-startchat, .op-btn-chat, a[ka*='start_chat']";
  const gate = await navigate(INPUT.jobUrl, selector);
  if (gate) return result(page, {hitlGate: gate});
  const oldLabels = new Set((await task.pages()).map((p) => p.label));

  // Re-read the target and click in the same DOM turn. Never re-query by a
  // broad selector after validating a different element or retry a failed click.
  const state = await page.evaluate(({jobId, hrId, expectedActivity, selector}) => {
    const identity = (__DETAIL_IDENTITY__)();
    if (identity.identity_conflict || identity.external_job_id !== jobId || identity.hr_id !== hrId)
      return "wrong_target";
    const buttons = [...document.querySelectorAll(selector)].filter((btn) => {
      const style = getComputedStyle(btn);
      const rect = btn.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" &&
        style.display !== "none" && Number(style.opacity) > 0;
    });
    if (buttons.length !== 1 || document.querySelector(selector) !== buttons[0]) return "unavailable";
    const btn = buttons[0];
    const label = (btn.innerText || btn.textContent || "").trim();
    if (label === "继续沟通") return "already_applied";
    // An activity badge can disappear or change on reload after the settings check.
    if (expectedActivity && identity.hr_active_status !== expectedActivity &&
        !["当前在线", "在线", "刚刚活跃", "刚刚在线"].includes(identity.hr_active_status))
      return "activity_changed";
    if (label !== "立即沟通" || btn.matches(":disabled, [disabled], [aria-disabled='true'], .disabled"))
      return "unavailable";
    btn.click();
    return "clicked";
  }, {jobId: INPUT.jobId, hrId: INPUT.hrId, expectedActivity: INPUT.expectedActivity, selector});
  if (state !== "clicked") return result(page, {state});

  let current = page, followed = false;
  const expected = {jobId: INPUT.jobId, hrId: INPUT.hrId, selector};
  for (let i = 0; i < (followed ? 18 : 8); ++i) {
    await current.waitForTimeout(400);
    const added = (await task.pages()).filter((p) => !oldLabels.has(p.label));
    if (added.length > 1) break;
    if (added.length === 1) current = task.page(added[0].label);
    const hitlGate = await detectHitlGateInPage(current);
    if (hitlGate) return result(current, {clicked: true, hitlGate});
    const post = await current.evaluate(() => {
      if (location.origin !== "https://www.zhipin.com") return "unknown";
      const text = [...document.querySelectorAll(
        ".greet-boss-dialog, .boss-popup__wrapper, .dialog-wrap, .dialog-container, .chat-block-dialog, [role='alert'], .toast"
      )].filter((n) => n.getBoundingClientRect().width > 0).map((n) => n.innerText).join(" ");
      if (/(?:沟通人数已达上限|今日沟通次数已用完|今天沟通的人数已达上限)/.test(text)) return "cap";
      if (/已向.{0,50}打招呼|已发送.{0,10}招呼语/.test(text)) return "default_sent";
      if (/^\/web\/geek\/chat\/?$/.test(location.pathname)) return "chat";
      return location.pathname.startsWith("/job_detail/") ? "detail" : "unknown";
    });
    if (post === "cap") return result(current, {state: "skipped_daily_cap"});
    if (post === "default_sent") return manual(current, "平台提示已发送打招呼语，未补发。请核对会话。", true);
    if (post === "detail" && current === page && !added.length && !followed && i >= 1) {
      const dest = await current.evaluate(inlineChatUrl, expected);
      if (!dest) continue;
      // Only follow the site's own target after it stays stable. Keep the link
      // in the browser task; don't persist query parameters or send them to AI.
      await current.waitForTimeout(250);
      if (await current.evaluate(inlineChatUrl, expected) !== dest) break;
      followed = true;
      await current.goto(dest, {waitUntil: "domcontentloaded", timeout: 15000});
      continue;
    }
    if (post !== "chat") continue;
    const target = await getActiveBossChatId(current);
    if (!target || !target.jobId || !(target.encryptBossId || target.uid)) continue;
    if (target.jobId !== INPUT.jobId || ![target.encryptBossId, target.uid].includes(INPUT.hrId)) break;
    if (target.hasDraft == null || target.hasMessages == null) continue;
    const empty = target.hasDraft === false && target.hasMessages === false;
    if (empty) {
      await current.waitForTimeout(350);
      const latest = await getActiveBossChatId(current);
      if (!latest || latest.jobId !== target.jobId || latest.encryptBossId !== target.encryptBossId ||
          latest.uid !== target.uid || latest.hasDraft !== false || latest.hasMessages !== false) continue;
    }
    return result(current, {
      state: "opened",
      opened: {external_chat_id: target.encryptBossId === INPUT.hrId ? target.encryptBossId : target.uid,
               external_job_id: target.jobId},
      empty,
      hitlGate: empty || INPUT.isolateDelivery ? null : {
        reason: "manual_intervention", message: "会话已有消息或草稿，未补发招呼语。请接管核对。",
      },
    });
  }
  if (INPUT.isolateDelivery) return result(current, {state:"unverified", clicked:true});
  return manual(current, "点击后未核实同一职位和招聘者的会话，请接管核对，切勿重复投递。", true);
}
emitResult(await openTarget());
""".replace("__DETAIL_IDENTITY__", _BOSS_DETAIL_IDENTITY_JS)


def _valid_receipt(reply: BrowserActionResult, chat_id: str, job_id: str) -> bool:
    receipt = reply.data.get("evidence")
    return (
        reply.success and reply.status == "ok"
        and reply.data.get("sentReply") is True
        and reply.data.get("externalChatId") == chat_id
        and reply.data.get("delivery_stage") == "greeted"
        and isinstance(receipt, dict)
        and receipt.get("external_chat_id") == chat_id
        and receipt.get("job_id") == job_id
        and receipt.get("kind") == "reply"
        and receipt.get("sender") == "me"
        and receipt.get("content_verified") is True
        and receipt.get("status") in ("sent", "delivered", "read")
        and isinstance(receipt.get("message_id"), str)
        and bool(receipt["message_id"].strip())
    )


class BossOutreachMixin:
    """First contact only. The campaign independently authorizes and verifies any attachment."""

    async def apply(
        self,
        *,
        job_url: str,
        profile: dict[str, Any],
        resume_path: str | None = None,
        greeting: str | None = None,
        require_submit_confirm: bool = False,
        space_id: int | None = None,
        company_name: str = "",
        job_title: str = "",
        boss_greeting_mode: BossGreetingMode = "custom_only",
        force_custom_greeting: bool = False,
        before_action: Callable[[], Awaitable[bool]] | None = None,
        db_session: Any = None,
        task_id: str | None = None,
        job: BossJobItem | None = None,
        send_resume: bool = False,
        expected_resume_name: str | None = None,
        verify_hr_activity: bool = False,
    ) -> BossApplyResult:
        """Require an approved job and its exact tailored text, not just a URL."""
        result = BossApplyResult(
            job_url=job_url,
            company_name=company_name or (job.company_name if job else ""),
            job_title=job_title or (job.job_title if job else ""),
            space_id=space_id,
            status="skipped",
            delivery_stage="skipped",
        )

        def stop(reason: str, stage: BossDeliveryStage = "skipped") -> BossApplyResult:
            result.delivery_stage = stage
            if stage == "skipped":
                result.skip_reason = reason
            else:
                result.status = "error"
                result.error = reason
            return result

        def manual(
            reason: str,
            stage: BossDeliveryStage = "pending_review",
            response: BrowserActionResult | None = None,
        ) -> BossApplyResult:
            result.status = "awaiting_human"
            result.delivery_stage = stage
            gate = response.data.get("hitlGate") if response else None
            gate = gate if isinstance(gate, dict) else {}
            result.hitl = (response and response.hitl) or HitlRequest(
                reason=gate.get("reason") or "manual_intervention",
                message=gate.get("message") or reason,
                space_id=result.space_id,
                page_label=response.page_label if response else None,
                url=response.url if response else "",
            )
            result.error = result.hitl.message
            return result

        if before_action is None:
            return stop(_NO_AUTH)
        if send_resume:
            return stop("直接开聊不能附带简历，请使用已单独授权的投放任务。")
        if require_submit_confirm or boss_greeting_mode not in ("custom_only", "auto"):
            return manual("请确认该岗位使用个性化招呼语，不能使用平台默认招呼。")
        job_id = verified_boss_job_id(job_url)
        if (
            not job or job.channel != "boss" or not job_id or job_id != job.external_job_id
            or job.job_url != job_url or not job.hr_id.strip()
            or re.fullmatch(r"(?:0|-1|null|undefined|boss_chat_\d+)", job.hr_id, re.I)
            or not job.company_name.strip() or not job.job_title.strip()
            or result.company_name != job.company_name or result.job_title != job.job_title
        ):
            return stop("岗位、公司或招聘者身份缺失或冲突，未开聊。")
        hr_id = job.hr_id
        if verify_hr_activity and not job.hr_active_status.strip():
            return stop("缺少可核对的招聘者活跃信息，未开聊。")
        if job.already_contacted:
            result.status = "already_applied"
            return stop("该岗位已有沟通记录。")
        if (
            not greeting or len(greeting.strip()) < 8 or job.custom_greeting != greeting
            or re.search(r"[{}]|\[(?:姓名|公司|职位|岗位|手机号)\]|简历已发|已.{0,3}(?:发|附|投递).{0,3}简历", greeting)
        ):
            return stop("缺少已核准的岗位专属招呼语，未开聊。")

        async def run(script: str, label: str, url: str, **inputs: Any) -> BrowserActionResult:
            response = await self.executor.runner.run_script(
                script,
                payload={"spaceId": result.space_id, "spaceName": BOSS_SPACE_NAME, **inputs},
                pii_scrubber=self.pii_scrubber,
                restore_pii=False,
                action_label=label,
                site_url=url,
                tier="L1",
            )
            if response.space_id is not None:
                result.space_id = response.space_id
            return response

        if await before_action() is not True:
            return stop(_NO_AUTH)
        settings = await run(
            _VERIFY_DEFAULT_JS, "核验 BOSS 自动打招呼已关闭", _SETTINGS_URL,
            settingsUrl=_SETTINGS_URL, instructions=_CHECK_SETTINGS,
        )
        if (
            not settings.success or settings.status != "ok" or settings.data.get("hitlGate")
            or settings.space_id is None or (space_id is not None and settings.space_id != space_id)
            or settings.data.get("defaultGreetingOff") is not True
            or settings.data.get("source") not in ("aria-checked", "checkbox", "vue-greeting")
        ):
            return manual(_CHECK_SETTINGS, response=settings)

        if await before_action() is not True:
            return stop(_NO_AUTH)
        try:
            from app.services.boss_receipts import scope
            opened = await run(
                _OPEN_JOB_JS, "核对职位与招聘者后发起沟通", job_url,
                jobUrl=job_url, jobId=job_id, hrId=hr_id,
                expectedActivity=job.hr_active_status if verify_hr_activity else "", isolateDelivery=scope.get() is not None,
            )
        except Exception:
            return manual("未取得开聊结果，请接管核对后再操作。", "uncertain")
        state = opened.data.get("state")
        if opened.status == "awaiting_human" or (opened.data.get("hitlGate") and state != "opened"):
            stage = "uncertain" if opened.data.get("clicked") else "pending_review"
            return manual("请接管核对 BOSS 会话。", stage, opened)
        if not opened.success or opened.status != "ok":
            return manual(opened.error or "未能确认开聊结果，请接管核对。", "uncertain", opened)
        if state == "already_applied":
            result.status = "already_applied"
            return stop("该岗位已有沟通记录。")
        if state == "activity_changed":
            result.delivery_stage = "pending_review"
            result.skip_reason = "招聘者活跃状态已变化或无法回读，未开聊。"
            return result
        if state == "skipped_daily_cap":
            result.status = "skipped_daily_cap"
            return stop("BOSS 今日沟通人数已达上限。")
        if state in ("wrong_target", "unavailable"):
            return stop("未核实目标岗位、招聘者或唯一可用的「立即沟通」按钮，未点击。", "failed")
        evidence = opened.data.get("opened")
        if (
            state != "opened" or not isinstance(evidence, dict)
            or opened.space_id != settings.space_id or not opened.page_label
            or evidence.get("external_chat_id") != hr_id
            or evidence.get("external_job_id") != job_id
        ):
            return manual("开聊后未取得该岗位和招聘者的会话凭证。", "uncertain", opened)
        result.evidence["opened"] = evidence
        result.page_label = opened.page_label
        result.external_chat_id = hr_id
        if opened.data.get("empty") is not True or opened.data.get("hitlGate"):
            return manual("会话已有消息或草稿，未补发招呼语。请接管核对。", "opened", opened)

        if await before_action() is not True:
            return stop(_NO_AUTH, "opened")
        try:
            reply = await self.send_reply(
                external_chat_id=hr_id, reply_text=greeting, space_id=result.space_id, page_label=opened.page_label,
                before_action=before_action, expected_job_id=job_id, require_empty_thread=True,
            )
        except Exception:
            return manual("未取得招呼语回读结果，请接管核对，切勿重复发送。", "uncertain")
        if reply.status == "awaiting_human" or reply.hitl or reply.data.get("hitlGate"):
            return manual("请接管核对招呼语发送状态。", "uncertain", reply)
        if not _valid_receipt(reply, hr_id, job_id):
            reason = str(reply.data.get("reason") or "")
            if reason in GREETING_NOTICES and reply.data.get("delivery_stage") == "uncertain":
                return manual(GREETING_NOTICES[reason], "uncertain", reply)
            if not reply.success and reply.data.get("delivery_stage") == "failed":
                return stop(reply.error or "已开聊，但未发送招呼语。", "opened")
            return manual("未能在目标会话回读己方新增的招呼语，请接管核对。", "uncertain", reply)
        result.evidence["greeted"] = reply.data["evidence"]
        result.greeting_sent = mask_sensitive_text(greeting, self.pii_scrubber)
        result.delivery_stage = "greeted"
        result.status = "applied"
        return result
