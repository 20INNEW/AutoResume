"""Read-only BOSS search and full job observations used by the campaign's model tools."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode, urlsplit

from app.browser.contracts import BossFilterReceipt, BossJobItem, CampaignStrategy, ChannelSearchResult
from app.browser.control_state import AgentControlStoppedError
from app.browser.ego_runner import mask_sensitive_text

BOSS_SPACE_NAME = "autoresume-boss"


def verified_boss_job_id(url: str) -> str:
    """Accept only the HTTPS job detail route, never a URL containing it as a parameter."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.netloc.lower() not in {"www.zhipin.com", "zhipin.com"}:
        return ""
    match = re.fullmatch(r"/job_detail/([A-Za-z0-9_~-]+)\.html", parsed.path)
    return match[1] if match else ""


# A single expression so the outreach operation can re-read the identity in the
# actual document immediately before clicking. Never derive an ID from a name.
_BOSS_DETAIL_IDENTITY_JS = r"""
() => {
  const clean = (v) => String(v ?? "").replace(/\s+/g, " ").trim();
  const unique = (values) => Array.from(new Set(values
    .filter((v) => typeof v === "string" || Number.isSafeInteger(v))
    .map(clean).filter((s) => s && !/^(?:0|-1|null|undefined|boss_chat_\d+)$/i.test(s))));
  const route = /^\/job_detail\/([A-Za-z0-9_~-]+)\.html$/.exec(location.pathname);
  const pageId = /^https:\/\/(?:www\.)?zhipin\.com$/.test(location.origin) && route ? route[1] : "";
  const boss = document.querySelector(".job-boss-info, .job-detail-header .boss-info, .job-detail-box .boss-info, .boss-info-attr");
  const chat = document.querySelector("a.btn-startchat, .btn-startchat, .op-btn-chat, a[ka*='start_chat']");
  const sources = (el) => {
    const vm = el?.__vue__;
    const props = vm?.$props || {};
    return [props, props.data, props.jobInfo, props.jobDetail, vm?.jobInfo, vm?.jobDetail].filter(Boolean);
  };
  const elements = [...new Set([
    boss, chat,
    boss?.querySelector("[data-encrypt-boss-id], .boss-info-attr"),
    ...document.querySelectorAll(".job-boss-info, .job-detail-header .boss-info, .job-detail-box .boss-info"),
    ...[".job-detail-box", ".job-detail-container", ".job-detail", ".job-detail-body", ".job-banner"]
      .map((sel) => document.querySelector(sel)),
  ].filter(Boolean))];
  const records = elements.flatMap(sources);
  const hrRecords = [
    ...sources(boss),
    ...elements.map((el) => el.__vue__?.$props?.bossInfo || el.__vue__?.bossInfo),
    ...records.map((r) => r.bossInfo || r.boss),
  ].filter(Boolean);
  const jobIds = unique([
    pageId,
    ...elements.map((el) => el.dataset?.encryptJobId),
    ...records.map((r) => r.encryptJobId),
  ]);
  // On static detail pages the site's chat link carries the job/HR pair.
  // Inspect it in place; never follow it or return its other parameters.
  const links = [...document.querySelectorAll("a.btn-startchat[redirect-url]")];
  const targets = [];
  let invalidTarget = links.length > 0 && !links.includes(chat);
  for (const link of links) {
    try {
      const dest = new URL(link.getAttribute("redirect-url"), location.origin);
      const ids = dest.searchParams.getAll("id");
      const jobs = dest.searchParams.getAll("jobId");
      if (dest.origin !== location.origin || dest.username || dest.password ||
          dest.pathname !== "/web/geek/chat" || jobs.length !== 1 || jobs[0] !== pageId ||
          ids.length !== 1 || !/^[\w~-]{2,128}$/.test(ids[0]) || !unique(ids).length) {
        invalidTarget = true;
      } else {
        targets.push(ids[0]);
      }
    } catch { invalidTarget = true; }
  }
  const bossIds = unique([
    ...targets,
    ...elements.map((el) => el.dataset?.encryptBossId),
    ...[...records, ...hrRecords].map((r) => r.encryptBossId),
  ]);
  const uids = unique([boss?.dataset?.uid, ...hrRecords.map((r) => r.uid)]);
  const conflict = invalidTarget || !pageId || jobIds.length !== 1 || bossIds.length > 1 || uids.length > 1;
  const hrName = clean(boss?.querySelector(".name, .boss-name, .name-text")?.textContent) ||
    clean(hrRecords.find((r) => r.name)?.name || records.find((r) => r.bossName)?.bossName);
  let activity = clean(boss?.querySelector(".boss-active-time, .boss-online-tag, [class*='active-time']")?.textContent);
  if (!activity) {
    const match = clean(boss?.innerText).match(/(?:当前在线|刚刚活跃|今日活跃|今天活跃|昨日活跃|昨天活跃|\d+(?:分钟|小时|日|天)内活跃|\d+(?:分钟|小时)前活跃|本周活跃|本月活跃|近半年活跃|半年内活跃|半年前活跃)/);
    const metadata = [...hrRecords, ...records];
    activity = match?.[0] || clean(metadata.find((r) => r.activeTimeDesc)?.activeTimeDesc) ||
      (metadata.some((r) => r.bossOnline === true) ? "在线" : "");
  }
  return {
    external_job_id: pageId,
    hr_id: conflict ? "" : (bossIds[0] || uids[0] || ""),
    hr_name: hrName,
    hr_active_status: activity,
    identity_conflict: conflict,
  };
}
"""


_BOSS_SEARCH_EVAL_JS = r"""
async ({ limit, expectedFilters }) => {
  const onSearch = () => /^https:\/\/(?:www\.)?zhipin\.com$/.test(location.origin) &&
    /^\/web\/geek\/jobs?\/?$/.test(location.pathname);
  if (!onSearch()) {
    return {error: "未进入目标岗位搜索页"};
  }
  const clean = (v) => String(v ?? "").trim();
  // Navigation requests filters. Only the rendered controls can confirm them.
  const readFilters = () => {
    const visible = (root, selector) => {
      const found = [...root.querySelectorAll(selector)].filter((el) =>
        el.getClientRects().length && getComputedStyle(el).visibility === "visible");
      return found.length === 1 ? found[0] : null;
    };
    const bar = visible(document, ".c-filter-condition");
    const input = visible(document, 'input[placeholder="搜索职位、公司"]');
    if (!onSearch() || !bar || !input) return {filter_error: "controls"};
    const query = clean(input.value);
    const city = clean(visible(bar, ".cur-city-label")?.textContent);
    if (city !== expectedFilters.city || query !== expectedFilters.query) return {filter_error: "search"};
    const selected = {};
    const groups = new Set();
    for (const group of bar.querySelectorAll(".condition-filter-select")) {
      const label = clean(group.querySelector(".placeholder-text")?.textContent);
      if (!label || groups.has(label)) return {filter_error: "controls"};
      groups.add(label);
      // Dropdowns are collapsed. Read the selected rows, not the list of available options.
      const active = [...group.querySelectorAll("li.active")];
      const count = clean(group.querySelector(".select-num")?.textContent);
      const marked = group.classList.contains("is-select");
      if (!active.length && !marked && !count) continue;
      if (label !== "求职类型" || !expectedFilters.selected[label]) return {filter_error: "extra"};
      if (!marked || count !== "(1)" || active.length !== 1 ||
          active[0].getAttribute("ka") !== "sel-job-rec-jobType-1902" ||
          clean(active[0].textContent) !== "实习") return {filter_error: "type"};
      selected[label] = [clean(active[0].textContent)];
    }
    if (!groups.has("求职类型") || !groups.has("薪资待遇")) return {filter_error: "controls"};
    if (expectedFilters.selected["求职类型"] && !selected["求职类型"]) return {filter_error: "type"};
    const area = bar.querySelector(".cur-area-label");
    if (bar.querySelector(".condition-position-select.is-select, .condition-industry-select.is-select, .condition-position-select .select-num, .condition-industry-select .select-num") ||
        (area && clean(area.textContent) !== "工作区域")) {
      return {filter_error: "extra"};
    }
    return {filter_receipt: {city, query, selected}};
  };
  const proof = expectedFilters ? readFilters() : {};
  if (proof.filter_error) return proof;
  const items = [];
  const seen = new Set();
  const pager = document.querySelector(".options-pages a.next, .options-pages .ui-icon-arrow-right");
  const target = limit || 45;
  const collect = () => {
    const raw = document.querySelectorAll(
      ".job-card-wrap, .job-card-wrapper, li.job-card-box, [ka^='search_list_']"
    );
    for (const node of raw) {
      if (items.length >= target) break;
      const card = node.closest(".job-card-wrap, .job-card-wrapper") || node;
      const props = card.__vue__?.$props || {};
      const data = props.data || props.source || card.querySelector(".job-card-box")?.__vue__?.$props?.data || {};
      const link = card.querySelector("a[href*='/job_detail/']");
      const href = link?.getAttribute("href") ||
        (data.encryptJobId ? "/job_detail/" + data.encryptJobId + ".html" : "");
      if (!href) continue;
      let url;
      try { url = new URL(href, location.origin); } catch (_e) { continue; }
      const id = /^\/job_detail\/([A-Za-z0-9_~-]+)\.html$/.exec(url.pathname)?.[1];
      if (!id || !/^https:\/\/(?:www\.)?zhipin\.com$/.test(url.origin) || url.username || url.password) continue;
      if (data.encryptJobId && String(data.encryptJobId) !== id) continue;
      if (seen.has(id)) continue;
      seen.add(id);
      const field = (sel) => clean(card.querySelector(sel)?.textContent);
      const tags = (sel) => [...card.querySelectorAll(sel)].map((n) => clean(n.textContent)).filter(Boolean);
      const companyTags = tags(".company-tag-list li");
      const jobTags = tags(".tag-list li, .job-card-footer .tag-list span");
      const req = tags(".job-info .tag-list li, .tag-list li");
      const hr = card.querySelector(".info-public, .boss-info");
      const hrTitle = clean(data.bossTitle || hr?.querySelector("em")?.textContent);
      const hrName = clean(data.bossName || clean(hr?.textContent).replace(hrTitle, ""));
      const activity = clean(data.activeTimeDesc) || field(".boss-active-time, .boss-online-tag, [class*='active-time']");
      items.push({
        job_title: clean(data.jobName || field(".job-name, .job-title, a.job-card-left")),
        company_name: clean(data.brandName || field(".company-name a, .company-name")),
        company_size_raw: clean(data.brandScaleName || companyTags.find((t) => /人/.test(t))),
        industry: clean(data.brandIndustry || companyTags[0]),
        salary_range: clean(data.salaryDesc || field(".job-salary, .salary")),
        city: clean(data.cityName || field(".company-location, .job-area, .job-area-wrapper").split("·")[0]),
        experience_req: clean(data.jobExperience || req.find((t) => /年|应届|在校|不限|天\/周/.test(t))),
        education_req: clean(data.jobDegree || req.find((t) => /大专|本科|硕士|博士|学历/.test(t))),
        hr_id: clean(data.encryptBossId || data.bossInfo?.encryptBossId || hr?.dataset?.encryptBossId ||
          card.dataset?.encryptBossId || data.bossInfo?.uid || hr?.dataset?.uid),
        hr_name: hrName,
        hr_title: hrTitle,
        hr_active_status: activity || (data.bossOnline === true ? "在线" : ""),
        external_job_id: id,
        job_url: url.href,
        already_contacted: [true, 1, "1", "true"].includes(data.contact),
        tags: [...new Set([data.skills, data.jobLabels, jobTags, companyTags].filter(Array.isArray).flat().map(clean).filter(Boolean))],
      });
    }
  };
  collect();
  // Collect *before* scrolling too: a virtual list can replace all rendered rows.
  if (!pager && items.length && items.length < target) {
    const scroller = [...document.querySelectorAll(".job-list-box, .job-list-container, .job-list-wrap")]
      .find((el) => el.scrollHeight > el.clientHeight + 20) || document.scrollingElement;
    if (scroller) {
      const start = scroller.scrollTop;
      try {
        for (let step = 0; step < 12 && items.length < target; ++step) {
          const previous = items.length;
          scroller.scrollTop += Math.max(scroller.clientHeight * 0.85, 350);
          await new Promise((resolve) => setTimeout(resolve, 650));
          if (expectedFilters && readFilters().filter_error) return {filter_error: "changed"};
          collect();
          if (items.length === previous && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1) break;
        }
      } finally {
        scroller.scrollTop = start;
      }
    }
  }
  return {
    ...proof,
    items,
    has_next_page: Boolean(pager && !pager.closest(".disabled, [aria-disabled='true']")),
    hash_payload: items.map((item) => [item.external_job_id, item.hr_id, item.job_title, item.salary_range]),
  };
}
"""


_BOSS_JOB_DETAIL_EVAL_JS = r"""
async ({ expectedJobId } = {}) => {
  const readIdentity = (""" + _BOSS_DETAIL_IDENTITY_JS + r""");
  const initial = readIdentity();
  if (!initial.external_job_id || initial.identity_conflict || initial.external_job_id !== expectedJobId) {
    return { ...initial, jd_complete: false, jd_text: "" };
  }
  const clean = (v) => String(v ?? "").replace(/\s+/g, " ").trim();
  const field = (selector) => {
    const element = document.querySelector(selector);
    return clean(element?.textContent) || clean(element?.getAttribute?.("title"));
  };
  const visible = (el) => {
    if (!el || el.hidden || el.getAttribute("aria-hidden") === "true" || el.closest("[hidden], [aria-hidden='true']")) return false;
    const style = getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && style.opacity !== "0";
  };
  // Recognized description regions only. A generic main/detail fallback would
  // also collect sidebar ads, related listings, headers and recruiter controls.
  const bodyNodes = () => {
    const regions = [...document.querySelectorAll(
      ".job-sec-text, .job-detail-body .desc, .job-detail-section .text, .detail-content .text"
    )];
    // Older layouts put plain text directly in .job-detail-body. Accept it
    // only if there are no UI elements or unrelated sections in the region.
    if (!regions.length) {
      for (const n of document.querySelectorAll(".job-detail-body")) {
        if (!n.querySelector(":not(p, br, span, b, strong, ul, ol, li)")) regions.push(n);
      }
    }
    // The independently folded company intro also uses .job-sec-text.
    const candidates = regions.filter((n) => visible(n) && !n.closest(
      ".company-info-box, .recommend-list, .similar-job, .job-card-wrap, .job-card-wrapper"
    ));
    return candidates.filter((el) => !candidates.some((other) => other !== el && other.contains(el)));
  };
  const controls = (nodes) => {
    const result = new Set();
    for (const node of nodes) {
      const section = node.closest(".job-sec, .job-detail-section, .job-detail-body") || node;
      for (const btn of section.querySelectorAll("button, [aria-expanded], .show-more, .btn-more, .more-btn, .expand, .read-more")) {
        if (visible(btn) && /^(展开|展开全文|展开全部|查看全文|展开职位描述|查看更多职位描述)$/.test(clean(btn.textContent))) {
          result.add(btn);
        }
      }
    }
    return [...result];
  };
  const before = bodyNodes();
  for (const btn of controls(before)) {
    // Do not click link targets, submit controls, chat actions or arbitrary modals.
    if (btn.matches("button[type='button'], span.show-more, span.expand, div.show-more, div.expand") &&
        !btn.closest("form, a, [href], [disabled], [aria-disabled='true'], .btn-startchat, .op-btn-chat")) {
      btn.click();
      await new Promise((resolve) => setTimeout(resolve, 350));
    }
  }
  const identity = readIdentity();
  if (identity.external_job_id !== expectedJobId || identity.identity_conflict ||
      (initial.hr_id && initial.hr_id !== identity.hr_id)) {
    return { ...identity, identity_conflict: true, jd_complete: false, jd_text: "" };
  }
  const nodes = bodyNodes();
  const fragments = [...new Set(nodes.map((n) => (n.innerText || n.textContent || "").trim()).filter(Boolean))];
  const clipped = nodes.some((n) => {
    const style = getComputedStyle(n);
    return n.closest("[aria-busy='true'], [aria-expanded='false'], .is-collapsed, .is-folded") ||
      (n.clientHeight > 0 && n.scrollHeight > n.clientHeight + 2 &&
       (["hidden", "clip"].includes(style.overflowY) || parseInt(style.webkitLineClamp, 10) > 0));
  });
  const incomplete = fragments.some((v) => /(?:…|\.{3,}|展开全文|展开全部|查看全文)$/.test(v) ||
    /^(加载中|加载失败|暂无职位描述|登录后查看)/.test(v));
  const title = field(".job-banner h1, .info-primary .name h1, .job-detail-header .job-name, .job-detail-header h1");
  const company = field(".sider-company .company-info a[title], .job-detail-header .company-name, .job-banner .company-name") ||
    field(".sider-company .company-info a, .sider-company .company-name, .job-boss-info .company-name");
  const salary = field(".job-banner .salary, .info-primary .salary, .job-detail-header .job-salary, .job-detail-header .salary");
  const city = field(".job-banner .text-city, .info-primary .text-city, .job-detail-header .text-city, .job-detail-header .job-area");
  const meta = [...document.querySelectorAll(".sider-company p, .job-detail-header .company-tag-list li")].map((n) => clean(n.textContent));
  const tags = [...document.querySelectorAll(".job-keyword-list li, .job-detail-header .job-tags span")].map((n) => clean(n.textContent)).filter(Boolean);
  return {
    ...identity,
    job_title: title,
    company_name: company,
    salary_range: salary,
    city,
    company_size_raw: meta.find((t) => /人/.test(t)) || "",
    jd_text: fragments.join("\n"),
    jd_complete: !!(title && company && identity.hr_id && fragments.length && !clipped && !incomplete && !controls(nodes).length),
    tags,
    already_applied: field("a.btn-startchat, .btn-startchat, .op-btn-chat, a[ka*='start_chat']").includes("继续沟通"),
  };
}
"""


def _name_matches(expected: str, observed: str) -> bool:
    return bool(observed) and (not expected or "".join(expected.split()).casefold() == "".join(observed.split()).casefold())


_FILTER_ERRORS = {
    "controls": "无法读回搜索框或筛选栏",
    "search": "搜索词或城市与本次计划不一致",
    "type": "未确认只选中「实习」",
    "extra": "页面有计划之外的筛选条件",
    "changed": "滚动时筛选条件变化",
}


def campaign_filters(
    strategy: CampaignStrategy, query: str, city: str,
) -> tuple[dict[str, str], BossFilterReceipt]:
    from app.channels.boss_adapter import BOSS_JOB_TYPE_CODES, HR_ACTIVE_FILTER_LABELS

    # Do not infer "在校生" or a company-size restriction from preferences.
    # BOSS offers monthly brackets, not an exact daily minimum or HR activity.
    filters: dict[str, str] = {}
    receipt = BossFilterReceipt(query=query, city=city, selected={})
    if set(strategy.recruitment_types) == {"intern"}:
        filters["jobType"] = BOSS_JOB_TYPE_CODES["intern"]
        receipt.selected["求职类型"] = ["实习"]
    if strategy.salary_min_daily:
        receipt.detail_checks.append(f"日薪≥{strategy.salary_min_daily}元")
    if strategy.salary_min_k:
        receipt.detail_checks.append(f"月薪≥{strategy.salary_min_k}K")
    if strategy.hr_active_filter != "all":
        receipt.detail_checks.append(HR_ACTIVE_FILTER_LABELS[strategy.hr_active_filter])
    return filters, receipt


class BossDiscoveryMixin:
    """Browser observations, not matching rules. Each unique job gets its own detail read."""

    @staticmethod
    def build_search_url(
        query: str,
        *,
        city: str = "",
        filters: dict[str, Any] | None = None,
        page: int = 1,
    ) -> str:
        from app.channels.boss_adapter import BOSS_CITY_CODES, BOSS_SEARCH_BASE_URL

        params: dict[str, str] = {"query": query}
        if city:
            params["city"] = BOSS_CITY_CODES.get(city.strip(), city.strip())
        if page > 1:
            params["page"] = str(page)
        if filters:
            for key in ("jobType", "experience", "degree", "salary", "scale", "stage"):
                if filters.get(key):
                    params[key] = str(filters[key])
        return f"{BOSS_SEARCH_BASE_URL}?{urlencode(params)}"

    async def search_jobs(
        self,
        query: str,
        *,
        city: str = "",
        limit: int = 45,
        max_pages: int = 3,
        filters: dict[str, Any] | None = None,
        strategy: CampaignStrategy | None = None,
        space_id: int | None = None,
        before_action: Callable[[], Awaitable[bool]] | None = None,
    ) -> ChannelSearchResult:
        from app.channels.boss_adapter import decode_boss_salary_text, normalize_company_size

        plan = None
        if strategy is not None:
            filters, plan = campaign_filters(strategy, query, city)
        expected = plan.model_dump(exclude={"detail_checks"}) if plan else None
        receipt = None
        jobs: list[BossJobItem] = []
        seen_ids: set[str] = set()
        ctrl = getattr(self.executor, "control_state", None)
        for page_num in range(1, max(1, int(max_pages)) + 1):
            if len(jobs) >= limit:
                break
            try:
                if ctrl is not None and not ctrl.is_stopped:
                    await ctrl.wait_if_paused()
            except AgentControlStoppedError:
                return ChannelSearchResult(status="error", channel=self.channel_name, space_id=space_id, error="浏览器已停止")
            if (ctrl is not None and ctrl.is_stopped) or (before_action is not None and await before_action() is not True):
                return ChannelSearchResult(
                    status="error", channel=self.channel_name, space_id=space_id,
                    error="本轮浏览授权已暂停或停止",
                )

            url = self.build_search_url(query, city=city, filters=filters, page=page_num)
            page_label = f"（第 {page_num} 页）" if page_num > 1 else ""
            args: dict[str, Any] = {"limit": limit - len(jobs)}
            if expected is not None:
                args["expectedFilters"] = expected
            res = await self.executor.extract_l1(
                url=url,
                eval_js=_BOSS_SEARCH_EVAL_JS,
                eval_arg=args,
                space_name=BOSS_SPACE_NAME,
                space_id=space_id,
                wait_selector=".job-card-wrap, .job-card-box, .job-card-wrapper, .job-list-empty, .empty-job-list",
                purpose="boss",
                action_label=f"正在 Boss直聘 搜索「{query}」({city or '全国'}){page_label}",
            )
            if res.space_id is not None:
                space_id = res.space_id
            if res.status == "awaiting_human" and res.hitl is not None:
                return ChannelSearchResult(
                    status="awaiting_human", channel=self.channel_name, jobs=jobs if strategy is None else [],
                    hitl=res.hitl, space_id=space_id,
                )
            extracted = res.data.get("extracted")
            if expected is not None and res.success:
                page = extracted if isinstance(extracted, dict) else {}
                if page.get("filter_error") or page.get("filter_receipt") != expected:
                    reason = _FILTER_ERRORS.get(str(page.get("filter_error")), "回读缺失或不一致")
                    return ChannelSearchResult(
                        status="error", channel=self.channel_name, space_id=space_id,
                        error=f"网页筛选{page_label}：{reason}，未打开本批岗位。",
                    )
                receipt = plan
            if not res.success or not isinstance(extracted, dict) or not isinstance(extracted.get("items"), list):
                return ChannelSearchResult(
                    status="unavailable" if res.status == "unavailable" else "error",
                    channel=self.channel_name, space_id=space_id, jobs=jobs if strategy is None else [],
                    error=res.error if strategy is None and res.error else "读取 Boss 搜索结果失败",
                )

            for raw in extracted["items"]:
                if not isinstance(raw, dict):
                    continue
                job_url = str(raw.get("job_url") or "")
                job_id = verified_boss_job_id(job_url)
                if not job_id or job_id in seen_ids or (raw.get("external_job_id") or job_id) != job_id:
                    continue
                seen_ids.add(job_id)
                tags = [tag for tag in raw.get("tags") or [] if isinstance(tag, str)]
                size = raw.get("company_size_raw") or raw.get("company_size") or next((t for t in tags if "人" in t), "")
                jobs.append(
                    BossJobItem(
                        external_job_id=job_id,
                        channel="boss",
                        company_name=str(raw.get("company_name") or ""),
                        company_size=normalize_company_size(str(size)),
                        industry=str(raw.get("industry") or ""),
                        job_title=str(raw.get("job_title") or ""),
                        city=str(raw.get("city") or ""),
                        salary_range=decode_boss_salary_text(str(raw.get("salary_range") or "")),
                        experience_req=str(raw.get("experience_req") or ""),
                        education_req=str(raw.get("education_req") or ""),
                        hr_id=str(raw.get("hr_id") or "").strip(),
                        hr_name=str(raw.get("hr_name") or ""),
                        hr_title=str(raw.get("hr_title") or ""),
                        hr_active_status=str(raw.get("hr_active_status") or ""),
                        job_url=job_url,
                        tags=tags,
                        already_contacted=bool(raw.get("already_contacted", False)),
                    )
                )
                if len(jobs) >= limit:
                    break
            if not extracted.get("has_next_page"):
                break

        return ChannelSearchResult(
            status="ok", channel=self.channel_name, jobs=jobs, space_id=space_id, filter_receipt=receipt,
        )

    async def fetch_job_detail_jd(
        self,
        job_url: str,
        *,
        space_id: int | None = None,
        company_name: str = "",
        job_title: str = "",
    ) -> dict[str, Any]:
        """Keep the full observed body distinct from its UI preview and never treat redirects as matches."""
        from app.channels.boss_adapter import decode_boss_salary_text, normalize_company_size

        expected_id = verified_boss_job_id(job_url)
        failure = {
            "status": "error", "space_id": space_id, "url": job_url, "jd_text": "",
            "jd_complete": False, "identity_verified": False,
        }
        if not expected_id:
            return {**failure, "error": "无法确认 Boss 岗位链接，已停止打开详情"}

        desc = " · ".join(p for p in (company_name, job_title) if p) or "目标岗位"
        res = await self.executor.extract_l1(
            url=job_url,
            eval_js=_BOSS_JOB_DETAIL_EVAL_JS,
            eval_arg={"expectedJobId": expected_id},
            space_name=BOSS_SPACE_NAME,
            space_id=space_id,
            wait_selector=".job-sec-text, .job-detail-body, .job-detail-section .text, .detail-content .text",
            wait_timeout_ms=8000,
            purpose="boss",
            action_label=f"正在读取 Boss 完整 JD：{desc}",
        )
        failure.update(space_id=res.space_id, url=res.url or job_url)
        if res.status == "awaiting_human" and res.hitl is not None:
            return {**failure, "status": "awaiting_human", "hitl": res.hitl}
        data = res.data.get("extracted")
        if not res.success or not isinstance(data, dict):
            return {**failure, "error": res.error or "读取 Boss 岗位详情失败"}
        if (
            verified_boss_job_id(res.url) != expected_id
            or data.get("external_job_id") != expected_id
            or data.get("identity_conflict")
        ):
            return {**failure, "error": "Boss 详情页与目标职位或招聘人身份不一致，需重新核对"}

        title = str(data.get("job_title") or "").strip()
        company = str(data.get("company_name") or "").strip()
        hr_id = str(data.get("hr_id") or "").strip()
        if re.fullmatch(r"(?:0|-1|null|undefined|boss_chat_\d+)", hr_id, re.I):
            hr_id = ""
        verified = bool(hr_id) and _name_matches(job_title, title) and _name_matches(company_name, company)
        body = data.get("jd_text")
        jd_text = mask_sensitive_text(body.strip(), self.pii_scrubber) if isinstance(body, str) else ""
        complete = verified and bool(jd_text) and data.get("jd_complete") is True
        return {
            "status": "ok",
            "space_id": res.space_id,
            "url": res.url,
            "external_job_id": expected_id,
            "identity_verified": verified,
            "job_title": title or job_title,
            "company_name": company or company_name,
            "company_size": normalize_company_size(str(data.get("company_size_raw") or data.get("company_size") or "")),
            "salary_range": decode_boss_salary_text(str(data.get("salary_range") or "")),
            "city": str(data.get("city") or ""),
            "hr_id": hr_id,
            "hr_name": str(data.get("hr_name") or ""),
            "hr_active_status": str(data.get("hr_active_status") or ""),
            "jd_text": jd_text,
            "jd_complete": complete,
            "jd_snippet": re.sub(r"\s+", " ", jd_text)[:240],
            "tags": list(data.get("tags") or []),
            "already_applied": bool(data.get("already_applied", False)),
        }
