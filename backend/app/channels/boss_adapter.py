"""BOSS channel entry points. Autonomous outreach runs only through BossPilot."""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.browser.contracts import (
    BossApplyResult, BossChatScanResult, BossChatStatus, BossChatSummary, BossJobItem,
    CampaignStrategy, LLMGatewayProtocol, MassApplyProgressEvent, PIIScrubberProtocol,
)
from app.browser.ego_runner import mask_sensitive_text, normalize_dom_hash
from app.browser.hybrid_executor import HybridBrowserExecutor
from app.channels.base import ChannelAdapter
from app.channels.boss_chat import BOSS_CHAT_URL, BossChatMixin
from app.channels.boss_discovery import BOSS_SPACE_NAME, BossDiscoveryMixin
from app.channels.boss_identity import get_account_identity
from app.channels.boss_opening import OpeningSpec
from app.channels.boss_outreach import BossOutreachMixin
from app.channels.boss_pilot import BossPilot, Gate
from app.channels.boss_watch import BOSS_CHAT_LIST_EVAL_JS as _BOSS_CHAT_LIST_EVAL_JS
from app.channels.boss_watch import BossInboxPage

BOSS_SEARCH_BASE_URL = "https://www.zhipin.com/web/geek/jobs"
BOSS_PLATFORM_DAILY_CAP = 150

# Canonical Boss直聘 city code mapping (default: 全国 100010000)
BOSS_CITY_CODES: dict[str, str] = {
    "全国": "100010000",
    "北京": "101010100",
    "上海": "101020100",
    "广州": "101280100",
    "深圳": "101280600",
    "杭州": "101210100",
    "成都": "101270100",
    "南京": "101190100",
    "武汉": "101200100",
    "西安": "101110100",
    "苏州": "101190400",
    "天津": "101030100",
    "重庆": "101040100",
    "厦门": "101230200",
    "长沙": "101250100",
    "合肥": "101220100",
}

BOSS_JOB_TYPE_CODES: dict[str, str] = {
    "fulltime": "1901",
    "intern": "1902",
    "parttime": "1903",
}

BOSS_EXPERIENCE_CODES: dict[str, str] = {
    "在校生": "108",
    "应届生": "102",
    "经验不限": "101",
    "1年以内": "103",
    "1-3年": "104",
    "3-5年": "105",
    "5-10年": "106",
    "10年以上": "107",
}

BOSS_DEGREE_CODES: dict[str, str] = {
    "大专": "202",
    "本科": "203",
    "硕士": "204",
    "博士": "205",
}

BOSS_SCALE_CODES: dict[str, tuple[str, ...]] = {
    "startup": ("301",),
    "small": ("302",),
    "mid": ("303", "304"),
    "big": ("305", "306"),
}

HR_ACTIVE_FILTER_LABELS: dict[str, str] = {
    "all": "不限",
    "online": "在线/刚刚活跃",
    "today": "今日活跃",
    "3days": "3日内活跃",
    "week": "本周活跃",
    "month": "本月活跃",
}

_HR_ACTIVE_FILTER_MAX_RANK: dict[str, int] = {
    "online": 1,
    "today": 2,
    "3days": 3,
    "week": 4,
    "month": 5,
}

# Obviously unrelated non-tech roles filtered out in Stage 1 title screening unless explicitly targeted
_UNRELATED_TITLE_HINTS: tuple[str, ...] = (
    "客服", "客诉", "售后", "电话销售", "电销", "销售代表", "销售顾问", "房产经纪", "置业顾问",
    "财务", "会计", "出纳", "前台", "行政前台", "保安", "保洁", "司机", "厨师", "服务员",
    "美甲", "美容师", "理发", "带货主播", "保险代理", "催收", "分拣员", "普工", "操作工",
)

# Non-target functional/hardware tracks screened out in Stage 1 unless explicitly in strategy.target_roles
_NON_TARGET_TRACK_HINTS: tuple[str, ...] = (
    "产品经理", "视觉设计", "平面设计", "ui设计", "ux设计", "交互设计", "插画", "动画", "剪辑",
    "数据标注", "数据训练师", "管培生", "合规", "法务", "猎头", "招聘", "hrbp", "人力",
    "新媒体", "内容运营", "社群运营", "商务", "电芯", "芯片", "fpga", "ic设计", "pcb",
    "机械", "电气", "plc", "自动化控制", "模具", "化工", "材料研发",
)

_SALARY_K_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-~]\s*(\d+(?:\.\d+)?))?\s*[kK]")
_SALARY_WAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-~]\s*(\d+(?:\.\d+)?))?\s*万")
_SALARY_DAY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-~]\s*(\d+(?:\.\d+)?))?\s*元?\s*/\s*[天日]|(\d+(?:\.\d+)?)\s*(?:[-~]\s*(\d+(?:\.\d+)?))?\s*元\s*[天日]")
_SALARY_DAY_PREFIX_RE = re.compile(r"日薪\s*(\d+(?:\.\d+)?)\s*(?:[-~]\s*(\d+(?:\.\d+)?))?")
_SALARY_MONTH_RMB_RE = re.compile(r"(\d{4,5})\s*(?:[-~]\s*(\d{4,5}))?\s*元\s*/?\s*月")
_COMPANY_SIZE_NUM_RE = re.compile(r"(\d+)\s*(?:[-~]\s*(\d+))?\s*人")
_TECH_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+#._-]{1,20}")

_CHINESE_DOMAIN_TERMS: tuple[str, ...] = (
    "人工智能", "大模型", "算法", "后端", "前端", "全栈", "服务端", "开发", "研发",
    "测试", "测开", "运维", "数据", "数据分析", "数据工程", "机器学习", "深度学习",
    "自然语言", "计算机视觉", "推荐", "搜索", "广告", "嵌入式", "客户端", "移动端",
    "安卓", "鸿蒙", "云计算", "分布式", "微服务", "数据库", "网络", "安全", "架构",
    "工具链", "智能体", "多模态", "推理", "训练", "量化", "产品", "实习", "校招",
)

# Deterministic fast-path keyword rules for Boss HR message classification (rejected checked first!)
_BOSS_STATUS_KEYWORDS: tuple[tuple[BossChatStatus, tuple[str, ...]], ...] = (
    (
        "rejected",
        (
            "不合适", "不太合适", "不太匹配", "暂不匹配", "不够匹配", "已经招满",
            "岗位已关闭", "职位已关闭", "暂时不考虑", "感谢投递，很遗憾", "很遗憾",
            "不看应届", "暂不看应届", "暂时不看", "通道未开", "先考虑其他",
            "暂不招", "暂停招聘", "已停招",
        ),
    ),
    (
        "interview_invite",
        ("面试", "约面", "一面", "二面", "视频面", "电话面", "方便聊一下", "安排面试", "腾讯会议", "飞书会议"),
    ),
    (
        "written_test",
        ("笔试", "机试", "测评", "在线测试", "笔试链接", "牛客", "赛码", "编程题"),
    ),
    (
        "asking_resume",
        ("发一份简历", "发下简历", "附件简历", "发我简历", "简历发", "看看简历", "投递简历", "请求您的简历"),
    ),
    (
        "follow_up",
        ("期望薪资", "目前薪资", "到岗时间", "最快入职", "在职吗", "离职原因", "学历", "几年经验", "base", "薪资范围"),
    ),
)

_ATTENTION_STATUSES: set[str] = {
    "asking_resume",
    "interview_invite",
    "written_test",
    "follow_up",
}


def classify_boss_message_heuristic(
    last_message: str,
    *,
    last_sender: str = "unknown",
    read_status_text: str = "",
) -> BossChatStatus:
    """Fast 0-token rule-based HR conversation status classifier."""
    text = (last_message or "").strip()
    lower = text.lower()

    if (
        "附件简历已发送" in text
        or "简历已发送给对方" in text
        or "已发送给boss" in lower
        or ("附件简历" in text and "点击查看附件" in text)
    ):
        return "sent"

    # Candidate's own outgoing messages MUST NEVER be misclassified as HR requests/invites
    if (
        last_sender == "me"
        or bool(read_status_text)
        or text.startswith(("[已读]", "[送达]", "[我]", "[AI已回]"))
    ):
        if "已读" in read_status_text or "[已读]" in text:
            return "read"
        return "sent"

    # Standalone uploaded resume file preview (e.g. "张三 - 简历.pdf") is not HR asking for resume
    if re.fullmatch(r"[^/\n]{1,80}\.(?:pdf|docx?|png|jpe?g)", text, re.I):
        return "sent"

    for status, keywords in _BOSS_STATUS_KEYWORDS:
        if any(kw.lower() in lower for kw in keywords):
            return status

    if not text:
        return "other"
    return "follow_up" if last_sender == "hr" else "other"


def default_draft_reply(summary: BossChatSummary) -> str | None:
    """Fallback polite Chinese reply draft when LLM is unavailable (never fabricates slots or terms)."""
    if summary.status_enum == "interview_invite":
        return (
            f"您好{summary.hr_name or ''}，非常感谢您的面试邀请！我对{summary.company_name}的"
            f"{summary.job_title or '该岗位'}很感兴趣，请问您这边方便安排的具体时间段与面试形式是？"
            "我核对完日程后第一时间回复您。"
        )
    if summary.status_enum == "written_test":
        return (
            f"您好{summary.hr_name or ''}，收到笔试/测评通知了，感谢安排！"
            "我会尽快在截止时间前认真完成，完成后第一时间同步您。"
        )
    if summary.status_enum == "follow_up":
        return (
            f"您好{summary.hr_name or ''}，感谢关注我的简历！关于您提到的问题，"
            "我这边可以进一步为您详细说明，方便的话我们可以继续沟通岗位细节。"
        )
    return None


def normalize_company_size(raw_text: str) -> str:
    """Normalize Boss直聘 company scale labels ('0-20人'..'10000人以上') into startup|small|mid|big."""
    text = (raw_text or "").strip().lower()
    if not text:
        return ""
    if text in ("big", "mid", "small", "startup"):
        return text
    if "大厂" in text or "10000人以上" in text or "1000-9999" in text or "1000人以上" in text:
        return "big"
    if "中厂" in text or "500-999" in text or "100-499" in text:
        return "mid"
    if "小厂" in text or "20-99" in text:
        return "small"
    if "初创" in text or "0-20" in text or "20人以下" in text:
        return "startup"

    m = _COMPANY_SIZE_NUM_RE.search(text)
    if m:
        low = int(m.group(1))
        high = int(m.group(2)) if m.group(2) else low
        if high >= 1000 or ("以上" in text and low >= 1000):
            return "big"
        if high >= 100 or ("以上" in text and low >= 100):
            return "mid"
        if high >= 20 and not ("以下" in text and high <= 20):
            return "small"
        return "startup"
    return ""


def decode_boss_salary_text(salary_text: str) -> str:
    """Decode Boss直聘's Private-Use-Area salary font digits (U+E031..U+E03A -> '0'..'9')."""
    if not salary_text:
        return ""
    out_chars: list[str] = []
    for ch in salary_text:
        cp = ord(ch)
        if 0xE031 <= cp <= 0xE03A:
            out_chars.append(str(cp - 0xE031))
        else:
            out_chars.append(ch)
    return "".join(out_chars)


def _distill_boss_role_query(part: str) -> str:
    """Distill one verbose role phrase into a crisp, high-precision Boss直聘 search keyword."""
    cleaned = re.sub(r"\s+", " ", part).strip(" -_/·、，,")
    if not cleaned:
        return ""
    lower = cleaned.lower()

    # High-precision canonical Boss search terms for verbose AI/engineering descriptions
    if "agent" in lower:
        return "AI Agent"
    if "rag" in lower:
        return "RAG"
    if "可观测" in cleaned or "成本治理" in cleaned or "ai 平台" in lower or "ai平台" in lower:
        return "AI 平台开发"
    if "安全评测" in cleaned or ("评测" in cleaned and ("ai" in lower or "模型" in cleaned)):
        return "AI 评测"
    if "知识库" in cleaned:
        return "AI 知识库"

    # Strip verbose role suffixes ("应用研发工程师", "检索研发工程师", "工程师")
    compact = re.sub(
        r"(?:高级|资深|初级|中级)?(?:应用|检索|系统|质量|业务)?(?:研发|开发|工程)?工程师$",
        "",
        cleaned,
    ).strip(" -_/·、，,")
    if "后端" in cleaned:
        return "后端开发"
    if "全栈" in cleaned and "ai" in lower:
        return "AI 全栈"
    if "全栈" in cleaned:
        return "全栈开发"
    if "前端" in cleaned:
        return "前端开发"
    if "大模型" in cleaned and ("应用" in cleaned or "实习" in cleaned or "研发" in cleaned or "开发" in cleaned):
        return "大模型应用"

    if 2 <= len(compact) <= 10:
        return compact
    if 2 <= len(cleaned) <= 10:
        return cleaned

    tech_hits = _TECH_TOKEN_RE.findall(cleaned)
    if tech_hits:
        anchor = " ".join(tech_hits[:2])
        if ("研发" in cleaned or "开发" in cleaned) and len(anchor) <= 8:
            return f"{anchor}开发"
        return anchor[:12]
    return compact[:10] if len(compact) >= 2 else cleaned[:10]


def normalize_boss_search_queries(target_roles: list[str], *, max_queries: int = 5) -> list[str]:
    """Convert verbose resume/LLM role descriptions into concise, high-recall Boss直聘 search terms.

    Emits ONE crisp primary keyword per target role first so later roles (e.g. 后端开发工程师)
    are never pushed out by splitting an earlier composite role.
    """
    primary_queries: list[str] = []
    secondary_queries: list[str] = []
    seen: set[str] = set()

    def _add(bucket: list[str], term: str) -> bool:
        t = re.sub(r"\s+", " ", term).strip(" -_/·、，,")
        if len(t) < 2:
            return False
        key = t.lower()
        if key in seen:
            return False
        seen.add(key)
        bucket.append(t)
        return True

    for raw in target_roles:
        role = (raw or "").strip()
        if not role:
            continue
        no_paren = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", role).strip()
        base = no_paren or role

        # Split composite slash/enumeration roles; prefer the highest-signal technical part first
        parts = [p.strip() for p in re.split(r"[/、|｜]+", base) if p.strip()]
        if not parts:
            continue

        # Prefer part containing crisp tech tokens (e.g. "RAG 检索研发工程师" over generic "知识库")
        ordered_parts = sorted(
            parts,
            key=lambda p: (0 if _TECH_TOKEN_RE.search(p) else 1, len(p)),
        )
        added_primary = False
        for part in ordered_parts:
            distilled = _distill_boss_role_query(part)
            if not distilled:
                continue
            if not added_primary:
                if _add(primary_queries, distilled):
                    added_primary = True
            else:
                _add(secondary_queries, distilled)

    combined = [*primary_queries, *secondary_queries]
    return combined[:max_queries] or ([r.strip() for r in target_roles if r and r.strip()][:max_queries] or [""])


def build_boss_filters_from_strategy(
    strategy: CampaignStrategy,
    *,
    small_mid_scale_only: bool = False,
) -> dict[str, str]:
    """Map CampaignStrategy recruitment types, experience, degree & company size into Boss URL params."""
    filters: dict[str, str] = {}
    rec_types = [str(r).strip().lower() for r in getattr(strategy, "recruitment_types", []) if str(r).strip()]
    exp_levels = [str(e).strip() for e in getattr(strategy, "experience_levels", []) if str(e).strip()]
    degrees = [str(d).strip() for d in getattr(strategy, "degree_requirements", []) if str(d).strip()]

    # Job type: restrict to 实习 (1902) only when user explicitly selected intern-only
    if rec_types == ["intern"]:
        filters["jobType"] = BOSS_JOB_TYPE_CODES["intern"]

    # Experience codes
    exp_codes: list[str] = []
    if exp_levels:
        for lvl in exp_levels:
            code = BOSS_EXPERIENCE_CODES.get(lvl)
            if code and code not in exp_codes:
                exp_codes.append(code)
    elif rec_types and "social" not in rec_types:
        if "intern" in rec_types:
            exp_codes.append(BOSS_EXPERIENCE_CODES["在校生"])
        if any(rt in rec_types for rt in ("campus", "autumn", "spring")):
            for code in (BOSS_EXPERIENCE_CODES["应届生"], BOSS_EXPERIENCE_CODES["经验不限"]):
                if code not in exp_codes:
                    exp_codes.append(code)
    if exp_codes:
        filters["experience"] = ",".join(exp_codes)

    # Degree codes
    deg_codes = [BOSS_DEGREE_CODES[d] for d in degrees if d in BOSS_DEGREE_CODES]
    if deg_codes:
        filters["degree"] = ",".join(dict.fromkeys(deg_codes))

    # Company scale codes
    allowed_sizes = [
        normalize_company_size(s) or s.strip().lower()
        for s in (strategy.company_sizes or [])
        if s and s.strip()
    ]
    all_four = {"startup", "small", "mid", "big"}
    target_sizes = (
        [s for s in ("startup", "small", "mid") if not allowed_sizes or s in allowed_sizes]
        if small_mid_scale_only
        else allowed_sizes
    )
    if target_sizes and set(target_sizes) != all_four:
        scale_codes: list[str] = []
        for sz in target_sizes:
            for code in BOSS_SCALE_CODES.get(sz, ()):
                if code not in scale_codes:
                    scale_codes.append(code)
        if scale_codes:
            filters["scale"] = ",".join(scale_codes)

    return filters


def normalize_hr_active_rank(raw_status: str) -> tuple[int | None, str]:
    """Map Boss直聘 HR active labels into recency rank (1=online .. 6=stale) and canonical label."""
    text = re.sub(r"\s+", "", (raw_status or "").strip())
    if not text:
        return None, ""
    lower = text.lower()

    if any(tok in lower for tok in ("半年前", "近半年", "半年内", "一年内", "2月内", "3月内", "离线")):
        return 6, text
    if any(tok in lower for tok in ("刚刚活跃", "当前在线", "在线", "online")):
        return 1, text
    if any(tok in lower for tok in ("今日活跃", "今天活跃", "分钟前", "小时前", "分钟内", "小时内", "today")):
        return 2, text
    if any(tok in lower for tok in ("昨日活跃", "昨天活跃", "2日内", "3日内", "3天内", "近3日", "3days")):
        return 3, text
    if any(tok in lower for tok in ("本周活跃", "7日内", "7天内", "近一周", "近7日", "week")):
        return 4, text
    if any(tok in lower for tok in ("本月活跃", "30日内", "近一月", "近30日", "month")):
        return 5, text
    return None, text


def check_hr_active_against_strategy(
    hr_active_status: str,
    strategy: CampaignStrategy,
) -> str | None:
    """Return a concise Chinese `skip_reason` if known HR active status violates `strategy.hr_active_filter`.

    If `hr_active_status` is empty/unknown on the search card, returns `None` so Stage 2 inspects
    the job detail page before deciding.
    """
    flt = str(getattr(strategy, "hr_active_filter", "all") or "all").strip().lower()
    if flt == "all" or flt not in _HR_ACTIVE_FILTER_MAX_RANK:
        return None
    rank, label = normalize_hr_active_rank(hr_active_status)
    if rank is None:
        return None
    max_rank = _HR_ACTIVE_FILTER_MAX_RANK[flt]
    if rank > max_rank:
        expected_label = HR_ACTIVE_FILTER_LABELS.get(flt, flt)
        return f"HR 活跃度「{label}」不符合筛选要求（需{expected_label}）"
    return None


def check_title_and_stage_against_strategy(
    job: BossJobItem,
    strategy: CampaignStrategy,
) -> str | None:
    """Stage-1 quick filter on job title, city, contact state, HR active status, and recruitment stage."""
    if getattr(job, "already_contacted", False):
        return "此前已沟通过该岗位"

    hr_skip = check_hr_active_against_strategy(job.hr_active_status, strategy)
    if hr_skip is not None:
        return hr_skip

    # Excluded cities check (e.g. "上海")
    excluded_cities = [c.strip() for c in getattr(strategy, "excluded_cities", []) if c and c.strip()]
    if excluded_cities and job.city:
        for ec in excluded_cities:
            if ec in job.city:
                return f"城市「{job.city}」属于已排除地区（{ec}）"

    # Target cities check (when explicit cities set and not 全国)
    target_cities = [c.strip() for c in (strategy.target_cities or []) if c and c.strip() and c.strip() != "全国"]
    if target_cities and job.city and "全国" not in job.city:
        if not any(tc in job.city for tc in target_cities):
            return f"城市「{job.city}」不在目标地区范围内"

    # Stage 1 obviously unrelated job title rejection (unless explicitly in target_roles)
    title_lower = (job.job_title or "").strip().lower()
    target_roles_blob = " ".join(strategy.target_roles or []).lower()
    for bad_hint in _UNRELATED_TITLE_HINTS:
        if bad_hint in title_lower and bad_hint not in target_roles_blob:
            return f"岗位名称「{job.job_title}」属于无关方向（{bad_hint}）"
    for track_hint in _NON_TARGET_TRACK_HINTS:
        if track_hint in title_lower and track_hint not in target_roles_blob:
            return f"岗位名称「{job.job_title}」与目标技术方向不匹配（{track_hint}）"

    # Recruitment type / experience compatibility check (check BOTH title markers AND experience_req)
    rec_types = [str(r).strip().lower() for r in getattr(strategy, "recruitment_types", []) if str(r).strip()]
    exp_req = (job.experience_req or "").strip()
    if rec_types and "social" not in rec_types:
        has_campus_or_intern_tag = any(tok in title_lower for tok in ("实习", "校招", "应届", "秋招", "春招"))
        if any(tok in title_lower for tok in ("社招", "社会招聘")) and not has_campus_or_intern_tag:
            return f"岗位名称「{job.job_title}」明确为社招岗位，不在当前校招/实习范围内"
        if exp_req and any(tok in exp_req for tok in ("3-5年", "5-10年", "10年以上")):
            return f"工作经验要求（{exp_req}）与当前校招/实习阶段不符"
        if rec_types == ["intern"] and "1-3年" in exp_req and "实习" not in title_lower:
            return f"岗位要求 {exp_req}，非目标实习岗位"
    elif rec_types == ["social"]:
        if any(tok in title_lower for tok in ("实习生", "日常实习", "暑期实习", "校招", "应届")):
            return f"岗位名称「{job.job_title}」为实习/校招岗，不在当前社招范围内"

    # Explicit degree cap check (avoid applying to PhD/Master-only posts when user restricted degree)
    degrees = [str(d).strip() for d in getattr(strategy, "degree_requirements", []) if str(d).strip()]
    edu_req = (job.education_req or "").strip()
    if degrees and edu_req and "不限" not in edu_req:
        rank = {"大专": 1, "本科": 2, "硕士": 3, "博士": 4}
        max_user_rank = max((rank.get(d, 0) for d in degrees), default=0)
        job_rank = rank.get(edu_req, 0)
        if max_user_rank > 0 and job_rank > max_user_rank:
            return f"学历要求（{edu_req}）高于设定范围"

    return None


def parse_daily_salary_range(salary_text: str) -> tuple[int | None, int | None, bool]:
    """Parse daily wage or intern monthly salary into `(low_daily, high_daily, is_negotiable)`.

    Handles:
    - Boss直聘 PUA font digits (`\uE031`..`\uE03A` -> `0`..`9`)
    - `200-300元/天`, `350/天`, `300元/日`, `日薪250-350`
    - Intern monthly salary `< 12K` (e.g. `4-6K`, `4000-6000元/月`) converted by `/ 22`
    - `面议` / `薪资面议` / empty -> `(None, None, True)`
    """
    text = decode_boss_salary_text((salary_text or "").strip())
    if not text:
        return None, None, True
    lower = text.lower()
    if any(tok in lower for tok in ("面议", "面谈", "negotiable")):
        return None, None, True

    m_day = _SALARY_DAY_RE.search(text)
    if m_day:
        low_s = m_day.group(1) or m_day.group(3)
        high_s = m_day.group(2) or m_day.group(4) or low_s
        return int(round(float(low_s))), int(round(float(high_s))), False

    m_prefix = _SALARY_DAY_PREFIX_RE.search(text)
    if m_prefix:
        low_v = int(round(float(m_prefix.group(1))))
        high_v = int(round(float(m_prefix.group(2) or m_prefix.group(1))))
        return low_v, high_v, False

    m_k = _SALARY_K_RE.search(text)
    if m_k:
        low_k = float(m_k.group(1))
        high_k = float(m_k.group(2) or m_k.group(1))
        if high_k < 12.0:
            return int(round(low_k * 1000.0 / 22.0)), int(round(high_k * 1000.0 / 22.0)), False
        return None, None, False

    m_rmb = _SALARY_MONTH_RMB_RE.search(text)
    if m_rmb:
        low_m = float(m_rmb.group(1))
        high_m = float(m_rmb.group(2) or m_rmb.group(1))
        if high_m < 12000.0:
            return int(round(low_m / 22.0)), int(round(high_m / 22.0)), False
        return None, None, False

    return None, None, False


def parse_salary_upper_k(salary_range: str) -> float | None:
    """Parse Boss直聘 salary range strings (e.g. '25-40K·16薪', '2-3万', '300-400元/天') into upper monthly K."""
    if not salary_range:
        return None
    text = decode_boss_salary_text(salary_range.strip())
    m_k = _SALARY_K_RE.search(text)
    if m_k:
        return float(m_k.group(2) or m_k.group(1))
    m_wan = _SALARY_WAN_RE.search(text)
    if m_wan:
        return float(m_wan.group(2) or m_wan.group(1)) * 10.0
    low_d, high_d, is_neg = parse_daily_salary_range(text)
    if not is_neg and high_d is not None:
        return round(float(high_d) * 21.75 / 1000.0, 2)
    return None


def check_salary_against_strategy(
    salary_range: str,
    strategy: CampaignStrategy,
) -> str | None:
    """Return a concise Chinese `skip_reason` if salary clearly violates strategy floors, else None."""
    if strategy.salary_min_daily is not None:
        low_d, high_d, is_neg = parse_daily_salary_range(salary_range)
        if is_neg:
            if not strategy.allow_negotiable_salary:
                return "薪资为面议/未标明，当前策略已关闭面议保留"
            return None
        if high_d is not None and high_d < strategy.salary_min_daily:
            disp = f"{low_d}-{high_d}元/天" if low_d and low_d != high_d else f"{high_d}元/天"
            return f"日薪 {disp} 低于期望 {strategy.salary_min_daily}元/天"

    if strategy.salary_min_k is not None:
        text = (salary_range or "").strip()
        is_neg_text = (not text) or any(tok in text.lower() for tok in ("面议", "面谈", "negotiable"))
        if is_neg_text:
            if not strategy.allow_negotiable_salary:
                return "薪资为面议/未标明，当前策略已关闭面议保留"
            return None
        upper_k = parse_salary_upper_k(text)
        if upper_k is not None and upper_k < float(strategy.salary_min_k):
            return f"薪资上限 {upper_k:g}K 低于期望 {strategy.salary_min_k}K"

    return None


def score_job_against_resume_heuristic(
    job: BossJobItem,
    resume_summary: str,
    strategy: CampaignStrategy,
) -> tuple[float, str, str]:
    """Legacy portal estimate. Never authorize BOSS contacts using this score."""
    resume_blob = f"{resume_summary} {' '.join(strategy.target_roles)} {' '.join(strategy.target_industries)}".lower()
    jd_blob = f"{job.job_title} {job.jd_text} {' '.join(job.tags)} {job.industry}".lower()

    resume_tech = {tok.lower() for tok in _TECH_TOKEN_RE.findall(resume_blob) if len(tok) >= 2}
    jd_tech = {tok.lower() for tok in _TECH_TOKEN_RE.findall(jd_blob) if len(tok) >= 2}
    resume_cn = {term for term in _CHINESE_DOMAIN_TERMS if term in resume_blob}
    jd_cn = {term for term in _CHINESE_DOMAIN_TERMS if term in jd_blob}

    all_jd_terms = jd_tech | jd_cn
    all_resume_terms = resume_tech | resume_cn
    matched = sorted(all_jd_terms & all_resume_terms)

    title_lower = job.job_title.lower()
    role_hit = any(
        role.strip().lower() in title_lower or any(tok in title_lower for tok in _TECH_TOKEN_RE.findall(role.lower()))
        for role in strategy.target_roles
        if role and role.strip()
    )
    cn_title_hit = any(term in title_lower for term in resume_cn)

    if not all_jd_terms:
        base_score = 70.0 if (role_hit or cn_title_hit) else 58.0
    else:
        overlap_ratio = len(matched) / max(1, min(len(all_jd_terms), 8))
        base_score = 32.0 + min(48.0, overlap_ratio * 48.0)
        if role_hit:
            base_score += 14.0
        elif cn_title_hit:
            base_score += 8.0
        if len(matched) >= 3:
            base_score += 6.0

    score = float(max(10, min(98, int(round(base_score)))))
    if matched:
        reason = f"命中关键技能/方向：{'、'.join(matched[:4])}"
    elif role_hit or cn_title_hit:
        reason = "岗位方向与目标角色一致"
    else:
        reason = "岗位 JD 技术栈与简历核心方向重合度较低"

    return score, reason, default_mass_apply_greeting(job, resume_summary)


def filter_and_rank_jobs(
    jobs: list[BossJobItem],
    strategy: CampaignStrategy,
) -> tuple[list[BossJobItem], list[tuple[BossJobItem, str]]]:
    """Legacy reporting helper; never used by the BOSS campaign or its write path."""
    excluded = [kw.strip().lower() for kw in strategy.excluded_keywords if kw and kw.strip()]
    priorities = [c.strip().lower() for c in strategy.priority_companies if c and c.strip()]
    industries = [ind.strip().lower() for ind in strategy.target_industries if ind and ind.strip()]
    allowed_sizes = {normalize_company_size(s) or s.strip().lower() for s in strategy.company_sizes if s and s.strip()}
    prefer_small_mid = bool(getattr(strategy, "prefer_small_mid_first", True))

    kept: list[tuple[int, int, int, int, BossJobItem]] = []
    skipped: list[tuple[BossJobItem, str]] = []

    for idx, job in enumerate(jobs):
        stage_skip = check_title_and_stage_against_strategy(job, strategy)
        if stage_skip is not None:
            skipped.append((job, stage_skip))
            continue

        searchable = " ".join(
            [
                job.company_name,
                job.job_title,
                job.industry,
                job.jd_text,
                " ".join(job.tags),
            ]
        ).lower()

        matched_excluded = next((kw for kw in excluded if kw in searchable), None)
        if matched_excluded is not None:
            skipped.append((job, f"命中排除关键词: {matched_excluded}"))
            continue

        norm_size = normalize_company_size(job.company_size)
        if norm_size and allowed_sizes and norm_size not in allowed_sizes:
            skipped.append((job, f"公司规模（{norm_size}）不在目标范围内"))
            continue

        salary_skip = check_salary_against_strategy(job.salary_range, strategy)
        if salary_skip is not None:
            skipped.append((job, salary_skip))
            continue

        company_lower = job.company_name.lower()
        priority_rank = len(priorities)
        for p_idx, p_name in enumerate(priorities):
            if p_name in company_lower:
                priority_rank = p_idx
                break

        # When prefer_small_mid_first is enabled (and company isn't an explicit priority company),
        # rank startup/small/mid companies ahead of big companies while preserving relative order among small/mid.
        size_rank = 1 if (prefer_small_mid and norm_size == "big") else 0

        industry_rank = 1
        if industries:
            ind_blob = f"{job.industry} {' '.join(job.tags)} {job.company_name}".lower()
            if any(ind in ind_blob for ind in industries):
                industry_rank = 0

        kept.append((priority_rank, size_rank, industry_rank, idx, job))

    kept.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    # When multiple target cities are configured, round-robin interleave jobs across cities
    # WITHIN each identical (priority_rank, size_rank, industry_rank) tier so one city (e.g. 北京)
    # never starves 杭州/广州/深圳/西安 during a 30-job batch.
    explicit_cities = [c.strip() for c in (strategy.target_cities or []) if c and c.strip() and c.strip() != "全国"]
    if len(explicit_cities) <= 1 or len(kept) <= 2:
        return [item[4] for item in kept], skipped

    interleaved: list[BossJobItem] = []
    tier_start = 0
    while tier_start < len(kept):
        tier_key = (kept[tier_start][0], kept[tier_start][1], kept[tier_start][2])
        tier_end = tier_start + 1
        while tier_end < len(kept) and (kept[tier_end][0], kept[tier_end][1], kept[tier_end][2]) == tier_key:
            tier_end += 1

        # Group jobs in this tier by city in first-seen order, then round-robin pick
        buckets: dict[str, list[BossJobItem]] = {}
        city_order: list[str] = []
        for item in kept[tier_start:tier_end]:
            city_key = (item[4].city or "").strip().split("·")[0] or "_other"
            if city_key not in buckets:
                buckets[city_key] = []
                city_order.append(city_key)
            buckets[city_key].append(item[4])

        if len(city_order) <= 1:
            interleaved.extend(item[4] for item in kept[tier_start:tier_end])
        else:
            pos = 0
            while True:
                added_any = False
                for ck in city_order:
                    b = buckets[ck]
                    if pos < len(b):
                        interleaved.append(b[pos])
                        added_any = True
                if not added_any:
                    break
                pos += 1
        tier_start = tier_end

    return interleaved, skipped


def default_mass_apply_greeting(job: BossJobItem, resume_summary: str = "") -> str:
    """Deterministic concise Chinese Boss greeting fallback when LLM is not configured."""
    hr_prefix = f"{job.hr_name}您好" if job.hr_name else "您好"
    summary_hint = ""
    cleaned = re.sub(r"\s+", " ", (resume_summary or "")).strip()
    if cleaned:
        first_clause = re.split(r"[。！？\n]", cleaned)[0].strip()[:36]
        if first_clause:
            summary_hint = f"，具备{first_clause}相关经验"
    return (
        f"{hr_prefix}，看到贵司（{job.company_name}）正在招聘「{job.job_title}」{summary_hint}，"
        "与我的技术方向非常契合，期待进一步沟通并附上简历！"
    )


class BossAdapter(BossDiscoveryMixin, BossOutreachMixin, BossChatMixin, ChannelAdapter):
    """Boss直聘 channel adapter implementing search, throttled batch apply, and incremental chat sync."""

    supports_job_search = True
    supports_auto_apply = True
    supports_chat_sync = True
    supports_progress_scan = False

    def __init__(
        self,
        executor: HybridBrowserExecutor,
        *,
        llm_gateway: LLMGatewayProtocol | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None,
        daily_apply_cap: int = 30,
        min_delay_sec: float = 3.0,
        max_delay_sec: float = 8.0,
        sleep_fn: Callable[[float], Awaitable[Any]] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.executor = executor
        self.llm_gateway = llm_gateway or executor.llm_gateway
        self.pii_scrubber = pii_scrubber or executor.pii_scrubber
        self.daily_apply_cap = daily_apply_cap
        self.min_delay_sec = min_delay_sec
        self.max_delay_sec = max_delay_sec
        self._sleep = sleep_fn or asyncio.sleep
        self._rng = rng or random.Random()
        self._last_chat_page: BossInboxPage | None = None

    @property
    def channel_name(self) -> str:
        return "boss"

    @property
    def display_name(self) -> str:
        return "Boss直聘"

    async def get_account_identity(self) -> str:
        return await get_account_identity(self.executor)

    async def batch_apply(
        self,
        jobs: list[dict[str, Any]],
        *,
        profile: dict[str, Any],
        applied_today: int = 0,
        daily_cap: int | None = None,
        space_id: int | None = None,
    ) -> list[BossApplyResult]:
        """Preserve the batch interface without bypassing campaign authorization."""
        return [
            BossApplyResult(
                job_url=str(item.get("job_url") or ""), company_name=str(item.get("company_name") or ""),
                job_title=str(item.get("job_title") or ""), status="skipped", delivery_stage="pending_review",
                skip_reason="请通过已确认的投放任务逐岗读取 JD 和评估，不能直接批量发送。", space_id=space_id,
            )
            for item in jobs
        ]

    async def search_and_auto_apply(
        self,
        strategy: CampaignStrategy,
        resume_summary: str,
        *,
        resume_file_path: str | None = None,
        profile: dict[str, Any] | None = None,
        applied_today: int = 0,
        existing_job_urls: set[str] | None = None,
        space_id: int | None = None,
        on_progress: Callable[[MassApplyProgressEvent], Any] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        db_session: Any = None,
        task_id: str | None = None,
        before_action: Gate | None = None,
        dry_run: bool = False,
        expected_resume_name: str | None = None,
        recipient_locked: Callable[[str], Awaitable[bool]] | None = None,
        priority_jobs: Callable[[], Awaitable[list[BossApplyResult]]] | None = None,
        opening_spec: OpeningSpec | None = None,
    ) -> list[BossApplyResult]:
        """Use the complete pre-scrubbed resume supplied by the campaign.

        A raw profile and a local file path are not used to initiate contact.
        Only the separately authorized, verifiable platform attachment may be sent.
        """
        return await BossPilot(
            self, strategy, resume_summary, db_session=db_session, task_id=task_id,
            before_action=before_action, dry_run=dry_run, applied_today=applied_today,
            existing_job_urls=existing_job_urls, space_id=space_id, on_progress=on_progress,
            is_cancelled=is_cancelled, expected_resume_name=expected_resume_name,
            priority_jobs=priority_jobs, recipient_locked=recipient_locked,
            opening_spec=opening_spec,
        ).run()

    async def wait_for_inbox_change(
        self, *, space_id: int, page_label: str, account_key: str,
        chat_ids: list[str], timeout_ms: int = 20_000,
    ) -> str:
        """One short, signal-only wait on the last successfully scanned document."""
        pin = self._last_chat_page
        if pin is None or type(timeout_ms) is not int:
            return "blocked"
        signal, _ = await pin.run(
            self.executor, (space_id, page_label, account_key), chat_ids, timeout_ms=timeout_ms,
        )
        return signal if pin is self._last_chat_page else "blocked"

    async def scan_conversations(
        self,
        *,
        last_list_hash: str | None = None,
        known_msg_hashes: dict[str, str] | None = None,
        space_id: int | None = None,
        max_conversations: int = 30,
        full_account: str = "", offset_px: int = 0,
        db_session: Any = None,
        task_id: str | None = None,
        profile: dict[str, Any] | None = None,
        watch_page: tuple[int, str, str] | None = None,
        chat_ids: list[str] | None = None,
    ) -> BossChatScanResult:
        """Incremental Boss直聘 conversation scanner (0 LLM tokens when chat list hash unchanged)."""
        if watch_page is not None:
            pin = self._last_chat_page
            if pin is None or (space_id is not None and space_id != pin.space_id):
                return BossChatScanResult(status="blocked", error="没有可核验的 BOSS 聊天标签页。")
            signal, res = await pin.run(
                self.executor, watch_page, ['@inbox'] if full_account else chat_ids, max_items=max_conversations, last_hash=last_list_hash,
            )
            if signal == "blocked" or pin is not self._last_chat_page:
                return BossChatScanResult(status="blocked", error="BOSS 账号、授权范围或聊天标签页已变化。")
            if res is None:
                return BossChatScanResult(status="unavailable", error="无法读取原 BOSS 聊天标签页。")
        else:
            self._last_chat_page = None
            from app.channels.boss_watch import FULL_LIST_JS
            managed = (chat_ids is not None or full_account) and space_id is None
            res = await self.executor.extract_l1(
                url=BOSS_CHAT_URL,
                eval_js=FULL_LIST_JS if full_account else _BOSS_CHAT_LIST_EVAL_JS,
                eval_arg=({"maxItems":150, "account":full_account, "offset":offset_px} if full_account else {"maxItems": max_conversations, "chatIds": chat_ids}),
                last_dom_hash=last_list_hash,
                # An ordinary authorized scan establishes a stable inbox tab.
                # Search and outreach remain in their original space.
                space_name="autoresume-boss-inbox" if managed else BOSS_SPACE_NAME,
                space_id=space_id,
                wait_selector=".user-list, .friend-list, .chat-user-list",
                purpose="boss-inbox" if managed else "boss",
                **({"owned_space_only": True} if managed else {}),
                action_label="正在增量巡检 Boss直聘 HR 会话列表",
            )
            self._last_chat_page = BossInboxPage.from_scan(res, chat_ids)

        if res.status == "awaiting_human" and res.hitl is not None:
            return BossChatScanResult(
                status="awaiting_human",
                hitl=res.hitl,
                space_id=res.space_id,
                page_label=res.page_label,
            )

        if res.status == "no_change":
            return BossChatScanResult(
                status="no_change",
                list_dom_hash=res.dom_hash or (last_list_hash or ""),
                conversations=[],
                changed_count=0,
                space_id=res.space_id,
                page_label=res.page_label,
                llm_tokens_used=0,
            )

        if not res.success:
            return BossChatScanResult(
                status="unavailable" if res.status == "unavailable" else "error",
                space_id=res.space_id,
                page_label=res.page_label,
                error=res.error,
            )

        known_map = known_msg_hashes or {}
        extracted = res.data.get("extracted") or {}
        raw_convs = extracted.get("conversations") if isinstance(extracted, dict) else []

        positions = {}
        if full_account:
            from dataclasses import replace
            if not self._last_chat_page or not isinstance(extracted, dict) or extracted.get("blocked") or not isinstance(raw_convs,list):
                return BossChatScanResult(status="blocked",error="无法核实聊天页或当前登录账号")
            pin = self._last_chat_page
            positions = {str(r["external_chat_id"]):int(r.get("offset_px",0)) for r in raw_convs}
            if watch_page:
                if pin.full_account != full_account:
                    return BossChatScanResult(status="blocked")
                pin.positions.update(positions)
            else:
                self._last_chat_page = replace(pin, full_account=full_account, positions=positions,
                                               scope=frozenset(positions) | {"@inbox"})
        summaries: list[BossChatSummary] = []
        changed_indices: list[int] = []
        allowed = set(chat_ids) if chat_ids is not None else None
        for raw in raw_convs or []:
            if not isinstance(raw, dict):
                continue
            chat_id = str(raw.get("external_chat_id") or "")
            if allowed is not None and chat_id not in allowed:
                continue
            if not chat_id or re.fullmatch(r"boss_chat_\d+|0|-1|null|undefined", chat_id, re.I):
                continue
            last_msg = str(raw.get("last_message_preview") or "")
            sender = raw.get("last_message_sender")
            if sender not in ("hr", "me", "system", "unknown"):
                sender = "unknown"
            read_status = str(raw.get("read_status_text") or "")
            msg_hash = normalize_dom_hash(
                {
                    "msg": last_msg, "sender": sender, "unread": raw.get("unread_count", 0), "read": read_status,
                    **({"mid": raw["last_message_id"]} if raw.get("last_message_id") else {}),
                    **({"time": raw["last_message_time"]} if raw.get("last_message_time") else {}),
                }
            )
            changed = known_map.get(chat_id) != msg_hash
            heuristic_status = classify_boss_message_heuristic(
                last_msg,
                last_sender=sender,
                read_status_text=read_status,
            )
            summary = BossChatSummary(
                external_chat_id=chat_id,
                company_name=str(raw.get("company_name") or "未知公司"),
                hr_name=str(raw.get("hr_name") or ""),
                hr_title=str(raw.get("hr_title") or ""),
                job_title=str(raw.get("job_title") or ""),
                status_enum=heuristic_status,
                last_message_preview=mask_sensitive_text(last_msg, self.pii_scrubber),
                last_message_sender=sender,
                last_message_time=str(raw.get("last_message_time") or ""),
                last_msg_hash=msg_hash,
                unread_count=int(raw.get("unread_count") or 0),
                needs_attention=heuristic_status in _ATTENTION_STATUSES,
                changed=changed,
            )
            if changed:
                changed_indices.append(len(summaries))
            summaries.append(summary)

        return BossChatScanResult(
            status="ok",
            list_dom_hash=res.dom_hash or "",
            conversations=summaries, positions=positions,
            next_offset=int(extracted.get("next",0)), reached_end=extracted.get("end") is True,
            changed_count=len(changed_indices),
            space_id=res.space_id,
            page_label=res.page_label,
            llm_tokens_used=0,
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
    "BOSS_CHAT_URL",
    "BOSS_CITY_CODES",
    "BOSS_DEGREE_CODES",
    "BOSS_EXPERIENCE_CODES",
    "BOSS_JOB_TYPE_CODES",
    "BOSS_PLATFORM_DAILY_CAP",
    "BOSS_SCALE_CODES",
    "BOSS_SEARCH_BASE_URL",
    "BOSS_SPACE_NAME",
    "BossAdapter",
    "HR_ACTIVE_FILTER_LABELS",
    "build_boss_filters_from_strategy",
    "check_hr_active_against_strategy",
    "check_salary_against_strategy",
    "check_title_and_stage_against_strategy",
    "classify_boss_message_heuristic",
    "decode_boss_salary_text",
    "default_draft_reply",
    "default_mass_apply_greeting",
    "filter_and_rank_jobs",
    "normalize_boss_search_queries",
    "normalize_company_size",
    "normalize_hr_active_rank",
    "parse_daily_salary_range",
    "parse_salary_upper_k",
    "score_job_against_resume_heuristic",
]
