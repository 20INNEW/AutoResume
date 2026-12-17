"""Universal company career portal adapter (Beisen / Moka / Feishu / Workday / custom ATS).

Capabilities:
- Automatic career portal form filling via `HybridBrowserExecutor` (L2 semantic parallel batch fill
  + missing required field detection + L3 visual CUA fallback).
- Respects `require_submit_confirm`: stops before final submit and calls `task.handOff()` by
  default, or submits directly when trust mode is enabled (`require_submit_confirm=False`).
- Candidate center / application progress page scanner: computes normalized SHA-256 DOM diff hash
  (0 LLM cost when unchanged), extracts raw structured progress items, normalizes stage label,
  and computes layout complexity signals (`is_complex_layout`) for the hybrid sandbox progress
  bar engine (docs/design.md Section 8).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any
from urllib.parse import urlparse

from app.browser.contracts import (
    BossJobItem,
    BrowserActionResult,
    CampaignStrategy,
    FormFillOutcome,
    LLMGatewayProtocol,
    PIIScrubberProtocol,
    PortalJdExtractResult,
    PortalProgressSnapshot,
    StageNormalized,
)
from app.browser.ego_runner import mask_sensitive_text
from app.browser.hybrid_executor import (
    HybridBrowserExecutor,
    detect_ats_vendor,
    extract_llm_response,
)
from app.channels.base import ChannelAdapter
from app.channels.boss_adapter import (
    normalize_company_size,
    parse_daily_salary_range,
    score_job_against_resume_heuristic,
)

PORTAL_APPLY_SPACE_NAME = "autoresume-portal-apply"
PORTAL_SCAN_SPACE_NAME = "autoresume-portal-scan"

# L1 DOM extractor for lightweight full-JD & daily-salary pre-check on enterprise career portals
_PORTAL_JD_EVAL_JS = """
({ atsVendor }) => {
  const clean = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const titleEl = document.querySelector(
    "h1, [class*='job-title'], [class*='position-name'], [class*='jobName'], .job-header h2"
  );
  const salaryEl = document.querySelector(
    "[class*='salary'], [class*='wage'], [class*='compensation'], [data-testid*='salary']"
  );
  const cityEl = document.querySelector(
    "[class*='location'], [class*='city'], [class*='workplace'], [data-testid*='location']"
  );
  const companyEl = document.querySelector(
    "[class*='company-name'], [class*='org-name'], header [class*='logo'] img[alt]"
  );

  const jdSections = [
    ...document.querySelectorAll(
      "[class*='job-desc'], [class*='job-detail'], [class*='position-desc'], [class*='description'], [class*='requirement'], [class*='responsibility'], article"
    ),
  ];
  let jdText = jdSections
    .map((n) => (n.innerText || n.textContent || "").trim())
    .filter((t) => t.length >= 20)
    .slice(0, 8)
    .join("\\n");
  if (!jdText) {
    const root = document.querySelector("main, [role='main'], #app, #root") || document.body;
    jdText = (root?.innerText || "").trim();
  }
  jdText = jdText.slice(0, 6000);

  let salaryRange = clean(salaryEl?.textContent || "");
  if (!salaryRange) {
    const salMatch = jdText.match(
      /(?:日薪\\s*)?\\d+(?:\\.\\d+)?(?:\\s*[-~]\\s*\\d+(?:\\.\\d+)?)?\\s*(?:元?\\/[天日]|元[天日]|[kK](?:·\\d+薪)?|万|元\\/月)|薪资面议|面议/
    );
    salaryRange = salMatch ? clean(salMatch[0]) : "";
  }

  const sizeMatch = jdText.match(/(?:\\d+\\s*[-~]\\s*\\d+\\s*人|\\d+人以上|20人以下)/);

  return {
    ats_vendor: atsVendor || "generic",
    job_title: clean(titleEl?.textContent || document.title || "").slice(0, 140),
    salary_range: salaryRange.slice(0, 60),
    city: clean(cityEl?.textContent || "").slice(0, 60),
    company_name: clean(companyEl?.textContent || companyEl?.getAttribute?.("alt") || "").slice(0, 100),
    company_size_raw: sizeMatch ? sizeMatch[0] : "",
    jd_text: jdText,
  };
}
"""

# L1 DOM progress extractor covering Beisen, Moka, Feishu Hire, Workday, and generic portals
_PORTAL_PROGRESS_EVAL_JS = """
({ atsVendor }) => {
  const clean = (s) => (s || "").replace(/\\s+/g, " ").trim();

  // Collect candidate application / timeline containers across major ATS & custom portals
  const containerSelectors = [
    ".application-item, .apply-card, .delivery-item, .record-item",
    "[class*='application-card'], [class*='apply-record'], [class*='progress-card']",
    "[class*='timeline'], [class*='step-bar'], [class*='process-bar'], .ant-steps, .el-steps",
    "table tbody tr",
  ];

  const structuredItems = [];
  const seenText = new Set();

  for (const sel of containerSelectors) {
    const nodes = [...document.querySelectorAll(sel)].slice(0, 25);
    for (const node of nodes) {
      const txt = clean(node.innerText);
      if (!txt || txt.length < 4 || seenText.has(txt)) continue;
      seenText.add(txt);

      const stepNodes = [
        ...node.querySelectorAll(
          ".ant-steps-item, .el-step, [class*='step-item'], [class*='node-item'], [class*='stage']"
        ),
      ].map((st) => ({
        label: clean(st.innerText).slice(0, 120),
        classes: String(st.className || ""),
        active: /active|current|process|ing/i.test(String(st.className || "")),
        completed: /finish|done|complete|pass|success/i.test(String(st.className || "")),
      }));

      structuredItems.push({
        selector: sel,
        text: txt.slice(0, 800),
        steps: stepNodes.slice(0, 15),
      });
    }
  }

  const mainRoot =
    document.querySelector("main, [role='main'], #app, #root, .main-content") || document.body;
  const rawText = clean(mainRoot?.innerText || "").slice(0, 8000);

  // Detect structural layout complexity signals for the hybrid progress bar engine
  const layoutSignals = [];
  const tableRows = document.querySelectorAll("table tbody tr").length;
  const multiStepBars = document.querySelectorAll(
    "[class*='timeline'], [class*='step-bar'], [class*='process-bar'], .ant-steps, .el-steps"
  ).length;
  const multiCards = document.querySelectorAll(
    ".application-item, .apply-card, .delivery-item, [class*='application-card']"
  ).length;

  if (/第一志愿|第二志愿|志愿一|志愿二|平行志愿|多志愿/.test(rawText)) {
    layoutSignals.push("multi_preference");
  }
  if (/(笔试|机试).*(性格测评|心理测评|素质测评|OT|测评)|(性格测评|心理测评|素质测评).*(笔试|机试)/.test(rawText)) {
    layoutSignals.push("dual_track_assessment");
  }
  if (multiStepBars >= 2) {
    layoutSignals.push(`parallel_timelines:${multiStepBars}`);
  }
  if (multiCards >= 2) {
    layoutSignals.push(`multi_application_cards:${multiCards}`);
  }
  if (tableRows >= 3 && document.querySelectorAll("table thead th").length >= 4) {
    layoutSignals.push(`matrix_table:${tableRows}x${document.querySelectorAll("table thead th").length}`);
  }
  if (/调剂|备胎池|人才库|复试分流|双轨/.test(rawText)) {
    layoutSignals.push("branching_pipeline");
  }

  return {
    ats_vendor: atsVendor || "generic",
    title: document.title || "",
    raw_text: rawText,
    structured_items: structuredItems.slice(0, 20),
    layout_signals: layoutSignals,
    hash_payload: {
      items: structuredItems.slice(0, 20).map((i) => ({ text: i.text, steps: i.steps })),
      raw_excerpt: rawText.slice(0, 3000),
    },
  };
}
"""

# Ordered from furthest/terminal stage to earliest stage so latest reached stage wins
_STAGE_NORMALIZATION_RULES: tuple[tuple[StageNormalized, tuple[str, ...]], ...] = (
    ("offer", ("录用", "意向书", "已发offer", "offer", "待入职", "已签约", "oc")),
    ("rejected", ("已淘汰", "未通过", "流程终止", "已结束", "不合适", "遗憾", "rejected", "declined")),
    ("hr_interview", ("hr面", "hr面试", "终面", "综合面", "高管面", "谈薪", "薪资沟通")),
    ("interview_2", ("二面", "复试", "三面", "交叉面", "技术二面", "second interview")),
    ("interview_1", ("一面", "初试", "面试中", "待面试", "已约面", "面试安排", "interview")),
    ("written_test", ("笔试", "在线测评", "性格测评", "机试", "考试", "assessment", "written test")),
    ("screening", ("简历初筛", "初筛", "筛选中", "用人部门评估", "简历评估", "screening", "under review")),
    ("viewed", ("已查看", "已被查看", "已读", "viewed")),
    ("applied", ("已投递", "已提交", "投递成功", "待处理", "submitted", "applied")),
)


def extract_company_domain(url: str) -> str:
    """Normalize a portal URL into a stable `company_domain` cache key (strips `www.`)."""
    netloc = urlparse(url).netloc.lower().strip()
    if ":" in netloc:
        netloc = netloc.split(":", 1)[0]
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc


def infer_stage_from_progress(
    raw_text: str,
    structured_items: list[dict[str, Any]],
) -> tuple[str, StageNormalized | None]:
    """Infer raw stage label and canonical `StageNormalized` value from extracted portal text."""
    # Prefer active step labels if structured timeline nodes exist
    active_labels: list[str] = []
    for item in structured_items:
        for step in item.get("steps") or []:
            if isinstance(step, dict) and step.get("active") and step.get("label"):
                active_labels.append(str(step["label"]))

    probe_text = " ".join(active_labels) if active_labels else raw_text
    probe_lower = probe_text.lower()

    for normalized, keywords in _STAGE_NORMALIZATION_RULES:
        for kw in keywords:
            if kw in probe_lower:
                raw_label = active_labels[0] if active_labels else kw
                return raw_label[:80], normalized

    # Second pass over full raw_text if active step label was generic (e.g. "进行中")
    if active_labels:
        full_lower = raw_text.lower()
        for normalized, keywords in _STAGE_NORMALIZATION_RULES:
            for kw in keywords:
                if kw in full_lower:
                    return active_labels[0][:80], normalized

    return (active_labels[0][:80] if active_labels else ""), None


class UniversalPortalAdapter(ChannelAdapter):
    """Universal enterprise career portal adapter supporting auto-fill and incremental progress scanning."""

    supports_job_search = False
    supports_auto_apply = True
    supports_chat_sync = False
    supports_progress_scan = True

    def __init__(
        self,
        executor: HybridBrowserExecutor,
        *,
        llm_gateway: LLMGatewayProtocol | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None,
    ) -> None:
        self.executor = executor
        self.llm_gateway = llm_gateway or executor.llm_gateway
        self.pii_scrubber = pii_scrubber or executor.pii_scrubber

    @property
    def channel_name(self) -> str:
        return "portal"

    @property
    def display_name(self) -> str:
        return "企业官网网申"

    async def extract_portal_jd(
        self,
        url: str,
        *,
        company_name: str = "",
        job_title: str = "",
        resume_summary: str = "",
        strategy: CampaignStrategy | None = None,
        space_id: int | None = None,
    ) -> PortalJdExtractResult:
        """Lightweight L1 full-JD & daily-salary extraction pre-check before auto-filling a portal.

        Preserves strict HITL `handOff()` safety on login/CAPTCHA/2FA.
        """
        cleaned_url = (url or "").strip()
        if not cleaned_url:
            return PortalJdExtractResult(status="error", error="Missing portal URL for JD extraction.")

        ats_vendor = detect_ats_vendor(cleaned_url)
        domain = extract_company_domain(cleaned_url)
        res = await self.executor.extract_l1(
            url=cleaned_url,
            eval_js=_PORTAL_JD_EVAL_JS,
            eval_arg={"atsVendor": ats_vendor},
            space_name=PORTAL_APPLY_SPACE_NAME,
            space_id=space_id,
            purpose="portal_apply",
            action_label=f"正在预读 {company_name or domain} 官网完整 JD 与薪资",
        )

        if res.status == "awaiting_human" and res.hitl is not None:
            return PortalJdExtractResult(
                status="awaiting_human",
                url=res.url or cleaned_url,
                company_name=company_name,
                company_domain=domain,
                ats_vendor=ats_vendor,
                job_title=job_title,
                hitl=res.hitl,
                space_id=res.space_id,
            )

        if not res.success:
            return PortalJdExtractResult(
                status="unavailable" if res.status == "unavailable" else "error",
                url=res.url or cleaned_url,
                company_name=company_name,
                company_domain=domain,
                ats_vendor=ats_vendor,
                job_title=job_title,
                space_id=res.space_id,
                error=res.error,
            )

        extracted = res.data.get("extracted")
        if not isinstance(extracted, dict):
            extracted = {}

        final_url = res.url or cleaned_url
        detected_vendor = detect_ats_vendor(final_url, str(extracted.get("jd_text") or "")[:1000])
        if detected_vendor != "generic":
            ats_vendor = detected_vendor

        jd_text = mask_sensitive_text(str(extracted.get("jd_text") or "").strip(), self.pii_scrubber)
        jd_snippet = re.sub(r"\s+", " ", jd_text).strip()[:240]
        resolved_title = str(extracted.get("job_title") or job_title or "").strip()
        resolved_company = str(company_name or extracted.get("company_name") or "").strip()
        salary_range = str(extracted.get("salary_range") or "").strip()
        city = str(extracted.get("city") or "").strip()
        company_size = normalize_company_size(str(extracted.get("company_size_raw") or ""))

        low_d, high_d, is_neg = parse_daily_salary_range(salary_range)

        match_score: float | None = None
        match_reason = ""
        if resume_summary.strip():
            match_score, match_reason = await self._score_portal_jd(
                job_title=resolved_title,
                company_name=resolved_company,
                company_size=company_size,
                city=city,
                salary_range=salary_range,
                jd_text=jd_text,
                job_url=final_url,
                resume_summary=resume_summary,
                strategy=strategy or CampaignStrategy(),
            )

        return PortalJdExtractResult(
            status="ok",
            url=final_url,
            company_name=resolved_company,
            company_domain=extract_company_domain(final_url) or domain,
            company_size=company_size,
            ats_vendor=ats_vendor,
            job_title=resolved_title,
            city=city,
            salary_range=salary_range,
            daily_salary_low=low_d,
            daily_salary_high=high_d,
            is_negotiable_salary=is_neg,
            jd_text=jd_text,
            jd_snippet=jd_snippet,
            match_score=match_score,
            match_reason=match_reason,
            space_id=res.space_id,
        )

    async def _score_portal_jd(
        self,
        *,
        job_title: str,
        company_name: str,
        company_size: str,
        city: str,
        salary_range: str,
        jd_text: str,
        job_url: str,
        resume_summary: str,
        strategy: CampaignStrategy,
    ) -> tuple[float, str]:
        """Score extracted portal JD against scrubbed resume with LLM + deterministic fallback."""
        safe_summary = resume_summary
        safe_jd = jd_text
        if self.pii_scrubber is not None and hasattr(self.pii_scrubber, "scrub_text"):
            safe_summary = self.pii_scrubber.scrub_text(safe_summary)
            safe_jd = self.pii_scrubber.scrub_text(safe_jd)

        pseudo_job = BossJobItem(
            channel="portal",
            company_name=company_name or "目标企业",
            company_size=company_size,
            job_title=job_title or "目标岗位",
            city=city,
            salary_range=salary_range,
            job_url=job_url,
            jd_text=safe_jd,
        )
        fb_score, fb_reason, _ = score_job_against_resume_heuristic(pseudo_job, safe_summary, strategy)
        if self.llm_gateway is None:
            return fb_score, fb_reason

        messages = [
            {
                "role": "system",
                "content": (
                    "你是求职匹配评审器。请根据脱敏简历摘要与企业官网完整 JD，输出严格 JSON："
                    '{"match_score": 0-100的整数, "reason": "15-40字中文匹配或差距原因"}'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"候选人脱敏简历摘要：{safe_summary[:900]}\n"
                    f"目标企业：{company_name} | 岗位：{job_title} | 城市：{city} | 薪资：{salary_range}\n"
                    f"完整 JD：\n{safe_jd[:2400]}"
                ),
            },
        ]
        try:
            resp = await self.llm_gateway.chat(
                messages,
                model="deepseek-flash",
                reasoning_effort="none",
                json_mode=True,
                purpose="portal_jd_precheck_score",
            )
            content, _, _ = extract_llm_response(resp)
            parsed = getattr(resp, "parsed_json", None)
            if not isinstance(parsed, dict) and content:
                cleaned = content.strip()
                if cleaned.startswith("```"):
                    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
                    cleaned = re.sub(r"\s*```$", "", cleaned)
                try:
                    parsed = json.loads(cleaned)
                except json.JSONDecodeError:
                    m = re.search(r"\{[\s\S]*\}", cleaned)
                    parsed = json.loads(m.group(0)) if m else None
            if isinstance(parsed, dict) and parsed.get("match_score") is not None:
                score = float(max(0.0, min(100.0, round(float(parsed["match_score"]), 1))))
                reason = mask_sensitive_text(str(parsed.get("reason") or fb_reason).strip()[:160], self.pii_scrubber)
                return score, reason
        except Exception:
            pass
        return fb_score, fb_reason

    async def apply(
        self,
        *,
        job_url: str,
        profile: dict[str, Any],
        resume_path: str | None = None,
        greeting: str | None = None,
        require_submit_confirm: bool = True,
        space_id: int | None = None,
        max_rounds: int = 4,
    ) -> FormFillOutcome:
        """Auto-fill a company career portal application form using L1/L2/L3 hybrid execution.

        - When `require_submit_confirm=True`: fills all fields & uploads resume, then stops before
          final submission and invokes `task.handOff()`.
        - When `require_submit_confirm=False` (autonomous mass-apply mode): performs full batch
          form-fill -> resume file upload -> automatic final submit click, while STILL halting
          immediately with `task.handOff()` on login/CAPTCHA/2FA or `MissingFieldPrompt`.
        """
        del greeting
        cleaned_url = (job_url or "").strip()
        if not cleaned_url:
            return FormFillOutcome(
                status="error",
                portal_url="",
                error="Missing portal job_url for application.",
            )
        ats_vendor = detect_ats_vendor(cleaned_url)
        return await self.executor.fill_form(
            url=cleaned_url,
            profile=profile,
            resume_path=resume_path,
            require_submit_confirm=require_submit_confirm,
            max_rounds=max_rounds,
            space_name=PORTAL_APPLY_SPACE_NAME,
            space_id=space_id,
            ats_vendor=ats_vendor,
        )

    async def confirm_submit(
        self,
        *,
        space_id: int,
        page_label: str = "p1",
        submit_selector: str | None = None,
    ) -> BrowserActionResult:
        """Execute final submit click on a paused portal application after user approval."""
        return await self.executor.confirm_submit(
            space_id=space_id,
            page_label=page_label,
            submit_selector=submit_selector,
            space_name=PORTAL_APPLY_SPACE_NAME,
        )

    async def scan_progress(
        self,
        *,
        target_url: str,
        last_dom_hash: str | None = None,
        company_name: str = "",
        capture_screenshot: bool = False,
        space_id: int | None = None,
    ) -> PortalProgressSnapshot:
        """Visit a portal progress / candidate center page and extract structured progress & layout signals.

        Returns `status="no_change"` (0 LLM cost) whenever normalized DOM hash matches `last_dom_hash`.
        """
        ats_vendor = detect_ats_vendor(target_url)
        domain = extract_company_domain(target_url)

        res = await self.executor.extract_l1(
            url=target_url,
            eval_js=_PORTAL_PROGRESS_EVAL_JS,
            eval_arg={"atsVendor": ats_vendor},
            last_dom_hash=last_dom_hash,
            space_name=PORTAL_SCAN_SPACE_NAME,
            space_id=space_id,
            capture_screenshot=capture_screenshot,
            purpose="portal_scan",
            action_label=f"正在巡检 {company_name or domain} 官网投递进度",
        )

        if res.status == "awaiting_human" and res.hitl is not None:
            return PortalProgressSnapshot(
                status="awaiting_human",
                portal_url=target_url,
                progress_url=res.url or target_url,
                company_name=company_name,
                company_domain=domain,
                ats_vendor=ats_vendor,
                changed=False,
                hitl=res.hitl,
                space_id=res.space_id,
                scanned_at=datetime.now(timezone.utc),
            )

        if res.status == "no_change":
            return PortalProgressSnapshot(
                status="no_change",
                portal_url=target_url,
                progress_url=res.url or target_url,
                company_name=company_name,
                company_domain=domain,
                ats_vendor=ats_vendor,
                dom_hash=res.dom_hash or (last_dom_hash or ""),
                changed=False,
                space_id=res.space_id,
                scanned_at=datetime.now(timezone.utc),
            )

        if not res.success:
            return PortalProgressSnapshot(
                status="unavailable" if res.status == "unavailable" else "error",
                portal_url=target_url,
                progress_url=res.url or target_url,
                company_name=company_name,
                company_domain=domain,
                ats_vendor=ats_vendor,
                changed=False,
                space_id=res.space_id,
                error=res.error,
                scanned_at=datetime.now(timezone.utc),
            )

        extracted = res.data.get("extracted") or {}
        if not isinstance(extracted, dict):
            extracted = {}

        raw_text = mask_sensitive_text(str(extracted.get("raw_text") or ""), self.pii_scrubber)
        structured_items = extracted.get("structured_items")
        if not isinstance(structured_items, list):
            structured_items = []
        layout_signals = [str(s) for s in (extracted.get("layout_signals") or [])]

        # Re-check ATS vendor from final redirected URL + page text
        final_url = res.url or target_url
        detected_vendor = detect_ats_vendor(final_url, raw_text[:1000])
        if detected_vendor != "generic":
            ats_vendor = detected_vendor

        stage_raw_label, stage_normalized = infer_stage_from_progress(raw_text, structured_items)
        is_complex = len(layout_signals) > 0

        return PortalProgressSnapshot(
            status="ok",
            portal_url=target_url,
            progress_url=final_url,
            company_name=company_name,
            company_domain=extract_company_domain(final_url) or domain,
            ats_vendor=ats_vendor,
            dom_hash=res.dom_hash or "",
            changed=True,
            raw_text=raw_text,
            structured_items=structured_items,
            stage_raw_label=stage_raw_label,
            stage_normalized=stage_normalized,
            is_complex_layout=is_complex,
            layout_signals=layout_signals,
            screenshot_path=res.data.get("screenshotPath"),
            space_id=res.space_id,
            scanned_at=datetime.now(timezone.utc),
        )

    async def check_health(self) -> dict[str, Any]:
        available, detail = await self.executor.runner.is_available()
        return {
            "channel": self.channel_name,
            "display_name": self.display_name,
            "browser_available": available,
            "detail": detail,
        }


__all__ = [
    "PORTAL_APPLY_SPACE_NAME",
    "PORTAL_SCAN_SPACE_NAME",
    "UniversalPortalAdapter",
    "extract_company_domain",
    "infer_stage_from_progress",
]
