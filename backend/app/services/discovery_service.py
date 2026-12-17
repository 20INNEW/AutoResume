"""Auto-discovery of open company career portals and manual job lead ingestion."""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import JobLead, Resume
from app.llm.deepseek_gateway import (
    DeepSeekGateway,
    is_direct_career_portal_url,
    sanitize_public_url,
)
from app.services.market_service import score_job_heuristic

logger = logging.getLogger(__name__)
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")

CURATED_OPEN_PORTALS: list[dict[str, Any]] = [
    {
        "company_name": "字节跳动",
        "company_domain": "jobs.bytedance.com",
        "company_size": "big",
        "industry": "互联网",
        "job_title": "后端研发工程师（抖音电商 / AI 平台）",
        "city": "北京/上海",
        "salary_range": "28k-45k·15薪",
        "job_url": "https://jobs.bytedance.com/campus/position",
        "jd_text": "负责高并发微服务架构、Go/Python 后端服务及大模型 Agent 工程平台开发。",
    },
    {
        "company_name": "美团",
        "company_domain": "zhaopin.meituan.com",
        "company_size": "big",
        "industry": "互联网",
        "job_title": "后端开发工程师（核心本地商业）",
        "city": "北京/上海",
        "salary_range": "26k-42k·15.5薪",
        "job_url": "https://zhaopin.meituan.com/web/campus",
        "jd_text": "参与核心交易链路分布式系统设计与稳定性治理，熟悉 Java/Go/Python、MySQL、Redis、Kafka。",
    },
    {
        "company_name": "腾讯",
        "company_domain": "careers.tencent.com",
        "company_size": "big",
        "industry": "互联网",
        "job_title": "后台开发工程师（微信 / 混元 AI）",
        "city": "深圳/北京",
        "salary_range": "28k-45k·16薪",
        "job_url": "https://careers.tencent.com/search.html",
        "jd_text": "负责海量用户后台服务架构与大模型推理服务工程优化，要求扎实的计算机基础与高并发经验。",
    },
    {
        "company_name": "阿里巴巴",
        "company_domain": "talent.alibaba.com",
        "company_size": "big",
        "industry": "云计算",
        "job_title": "云原生后端 / 通义 AI 应用研发工程师",
        "city": "杭州/北京",
        "salary_range": "28k-46k·16薪",
        "job_url": "https://talent.alibaba.com/campus/home",
        "jd_text": "参与阿里云与通义千问生态应用服务研发，熟悉分布式存储、Kubernetes、Python/Java。",
    },
    {
        "company_name": "米哈游",
        "company_domain": "jobs.mihoyo.com",
        "company_size": "mid",
        "industry": "游戏",
        "job_title": "游戏后端与 AI 平台开发工程师",
        "city": "上海",
        "salary_range": "30k-48k·16薪",
        "job_url": "https://jobs.mihoyo.com/#/campus/position",
        "jd_text": "负责全球化高并发游戏服务端与内部 AI 创作工具平台研发，熟悉 Go/C++/Python。",
    },
    {
        "company_name": "小红书",
        "company_domain": "job.xiaohongshu.com",
        "company_size": "mid",
        "industry": "互联网",
        "job_title": "AI 应用工程师（社区搜索与推荐）",
        "city": "上海/北京",
        "salary_range": "30k-50k·16薪",
        "job_url": "https://job.xiaohongshu.com/campus",
        "jd_text": "负责大模型 Agent 检索增强与社区多模态内容理解服务落地，熟悉 Python、FastAPI、PyTorch。",
    },
    {
        "company_name": "DeepSeek 深度求索",
        "company_domain": "careers.deepseek.com",
        "company_size": "startup",
        "industry": "人工智能",
        "job_title": "全栈 / Agent 基础设施工程师",
        "city": "北京/杭州",
        "salary_range": "35k-65k",
        "job_url": "https://careers.deepseek.com/",
        "jd_text": "构建前沿大模型推理服务、评测与多模态 Agent 基础设施，要求极强工程能力与 Python/Rust/Go 经验。",
    },
    {
        "company_name": "蔚来汽车",
        "company_domain": "nio.jobs.feishu.cn",
        "company_size": "mid",
        "industry": "智能汽车",
        "job_title": "智能座舱 AI 后端研发工程师",
        "city": "上海/北京",
        "salary_range": "26k-40k·15薪",
        "job_url": "https://nio.jobs.feishu.cn/campus",
        "jd_text": "基于飞书招聘网申，负责 NOMI 车载语音大模型云端编排与低延迟微服务系统。",
    },
    {
        "company_name": "MiniMax 稀宇科技",
        "company_domain": "vrfi1sk8a0.jobs.feishu.cn",
        "company_size": "startup",
        "industry": "人工智能",
        "job_title": "AI Agent 应用开发实习生 / 全栈研发",
        "city": "上海/北京",
        "salary_range": "300-450元/天",
        "job_url": "https://vrfi1sk8a0.jobs.feishu.cn/campus",
        "jd_text": "参与多模态 Agent 应用与工具链工程开发，熟悉 Python/TypeScript/MCP/FastAPI。",
    },
    {
        "company_name": "月之暗面 Moonshot AI",
        "company_domain": "moonshot.jobs.feishu.cn",
        "company_size": "startup",
        "industry": "人工智能",
        "job_title": "大模型应用与工具链实习生",
        "city": "北京/上海",
        "salary_range": "350-500元/天",
        "job_url": "https://moonshot.jobs.feishu.cn/campus",
        "jd_text": "负责 Kimi Agent 工具编排、长上下文检索与后端研发，欢迎优秀在校生与应届生投递。",
    },
]


def extract_domain(url: str) -> str:
    """Extract normalized host/domain from a job/portal URL."""
    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "unknown.portal"


def infer_company_from_domain(domain: str) -> str:
    """Infer readable company label from domain if user only pasted a link."""
    mapping = {
        "bytedance.com": "字节跳动",
        "meituan.com": "美团",
        "tencent.com": "腾讯",
        "alibaba.com": "阿里巴巴",
        "mihoyo.com": "米哈游",
        "xiaohongshu.com": "小红书",
        "deepseek.com": "DeepSeek",
        "jd.com": "京东",
        "baidu.com": "百度",
        "huawei.com": "华为",
        "netease.com": "网易",
        "bilibili.com": "哔哩哔哩",
        "zhipin.com": "Boss直聘企业",
    }
    for key, label in mapping.items():
        if key in domain:
            return label
    parts = [p for p in domain.split(".") if p not in ("jobs", "careers", "campus", "talent", "zhaopin", "com", "cn", "io")]
    return parts[0].capitalize() if parts else domain


async def _get_default_resume_context(session: AsyncSession) -> tuple[str | None, str, list[str]]:
    stmt = select(Resume).order_by(Resume.is_default.desc(), Resume.created_at.desc()).limit(1)
    resume = (await session.execute(stmt)).scalar_one_or_none()
    if resume is None:
        return None, "后端开发工程师", ["Python", "Go", "FastAPI", "SQL", "Redis", "LLM"]
    try:
        structured = json.loads(resume.structured_json or "{}")
    except json.JSONDecodeError:
        structured = {}
    skills = structured.get("skills") if isinstance(structured.get("skills"), list) else []
    return resume.id, resume.target_role or "后端开发工程师", [str(s) for s in skills]


async def discover_open_portals(
    session: AsyncSession,
    *,
    target_roles: list[str] | None = None,
    target_cities: list[str] | None = None,
    target_industries: list[str] | None = None,
    gateway: DeepSeekGateway | None = None,
) -> dict[str, Any]:
    """Auto-discover open career portals using DeepSeek web search (with curated offline fallback)."""
    roles = target_roles or ["后端开发工程师", "AI 应用工程师"]
    cities = target_cities or ["北京", "上海", "杭州", "深圳"]
    industries = target_industries or ["互联网", "人工智能", "游戏", "云计算"]

    candidates: list[dict[str, Any]] = []
    source_mode = "curated_fallback"

    if gateway and gateway.is_configured:
        try:
            short_cities = " ".join(cities[:3])
            clean_roles = [
                re.split(r"[/|、,，;；]+", _PAREN_RE.sub("", r).strip())[0].strip()
                for r in roles
                if r and r.strip()
            ]
            clean_roles = [r for r in clean_roles if r] or ["后端开发工程师"]
            primary_role = clean_roles[0]
            secondary_role = clean_roles[1] if len(clean_roles) > 1 else primary_role

            search_queries = [
                f"{primary_role} 招聘 官网 网申 职位 实习 {short_cities}",
                f"{secondary_role} {industries[0]} 大厂 中厂 独角兽 创业公司 校招 实习 投递",
                f"{primary_role} jobs.feishu.cn mokahr zhiye campus intern {short_cities}",
            ]
            search_results = await gateway.multi_web_search(
                search_queries,
                count_per_query=6,
                ori_question=f"{primary_role} {short_cities} 开放网申企业官方招聘入口",
                session=session,
                purpose="portal_discovery_search",
            )
            # Only allow real employer career portals / ATS links (exclude training spam, news, and university boards)
            direct_results = [
                {**r, "url": sanitize_public_url(r.get("url"))}
                for r in search_results
                if is_direct_career_portal_url(str(r.get("url") or ""))
            ]
            verified_urls = {r["url"] for r in direct_results if r.get("url")}
            evidence_lines = [
                f"[{i}] {r.get('title', '')} | URL: {r.get('url', '')} | {(r.get('summary') or r.get('snippet') or '')[:220]}"
                for i, r in enumerate(direct_results[:12], start=1)
            ]
            user_content = (
                f"目标岗位：{', '.join(roles)}；目标城市：{', '.join(cities)}；"
                f"关注行业：{', '.join(industries)}。请返回 6-10 条近期开放投递的企业官方招聘/ATS 入口（同时覆盖头部大厂、成长型中厂、中小厂与 AI 创业公司，排除培训机构、新闻报道与高校公告页）。"
            )
            if evidence_lines:
                user_content += "\n\n实时检索结果（job_url 必须原样复制自以下结果，严禁编造 URL）：\n" + "\n".join(evidence_lines)

            resp = await gateway.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是全网校招/社招/实习网申入口发现 Agent。请严格基于真实联网检索结果提取正在开放投递的企业官方招聘/ATS 入口，"
                            '输出严格 JSON：{"portals": [{"company_name":"","company_domain":"","company_size":"big|mid|small|startup","industry":"",'
                            '"job_title":"","city":"","salary_range":"","job_url":"","jd_text":""}]}。'
                            "严禁编造链接，严禁输出培训机构/新闻文章/高校就业公告页。"
                        ),
                    },
                    {"role": "user", "content": user_content},
                ],
                reasoning_effort="none",
                json_mode=True,
                enable_web_search=(len(direct_results) == 0),
                max_tokens=3200,
                purpose="portal_discovery",
                session=session,
            )
            for src in resp.web_sources:
                u = sanitize_public_url(src.get("url"))
                if u and is_direct_career_portal_url(u):
                    verified_urls.add(u)
            if isinstance(resp.parsed_json, dict) and isinstance(resp.parsed_json.get("portals"), list):
                cleaned_candidates: list[dict[str, Any]] = []
                for p in resp.parsed_json["portals"]:
                    if not isinstance(p, dict):
                        continue
                    clean_url = sanitize_public_url(p.get("job_url"))
                    if not clean_url or not is_direct_career_portal_url(clean_url):
                        continue
                    if verified_urls and clean_url not in verified_urls:
                        continue
                    cleaned_candidates.append({**p, "job_url": clean_url})
                candidates = cleaned_candidates
                if candidates:
                    source_mode = resp.model
        except Exception as exc:
            logger.warning("DeepSeek web portal discovery fallback to curated list: %s", exc)

    if not candidates:
        candidates = list(CURATED_OPEN_PORTALS)

    existing_urls = set((await session.execute(select(JobLead.job_url))).scalars().all())
    resume_id, default_role, skills = await _get_default_resume_context(session)

    created: list[JobLead] = []
    skipped = 0
    for item in candidates:
        url = str(item.get("job_url", "")).strip()
        if not url or url in existing_urls:
            skipped += 1
            continue
        domain = str(item.get("company_domain") or extract_domain(url)).strip().lower()
        company_name = str(item.get("company_name") or infer_company_from_domain(domain)).strip()
        job_title = str(item.get("job_title") or roles[0]).strip()
        jd_text = str(item.get("jd_text") or "").strip()

        score, reasons, greeting = score_job_heuristic(
            resume_skills=skills,
            target_role=default_role,
            job_title=job_title,
            jd_text=jd_text,
            company_name=company_name,
        )
        raw_size = str(item.get("company_size") or "").strip().lower()
        comp_size = raw_size if raw_size in ("big", "mid", "small", "startup") else ""
        lead = JobLead(
            channel="portal",
            company_name=company_name,
            company_domain=domain,
            company_size=comp_size,
            industry=str(item.get("industry") or "互联网"),
            job_title=job_title,
            city=str(item.get("city") or cities[0]),
            salary_range=str(item.get("salary_range") or "薪资面议"),
            job_url=url,
            jd_text=jd_text,
            match_score=score,
            match_reasons_json=json.dumps(reasons, ensure_ascii=False),
            custom_greeting=greeting,
            recommended_resume_id=resume_id,
            approval_status="discovered",
        )
        session.add(lead)
        existing_urls.add(url)
        created.append(lead)

    if created:
        await session.commit()
        for lead in created:
            await session.refresh(lead)

    return {
        "discovered_count": len(created),
        "skipped_duplicates": skipped,
        "source_mode": source_mode,
        "items": [serialize_job_lead(lead) for lead in created],
    }


async def add_manual_job_lead(
    session: AsyncSession,
    *,
    job_url: str,
    company_name: str | None = None,
    job_title: str | None = None,
    industry: str | None = None,
    city: str | None = None,
    salary_range: str | None = None,
    channel: str | None = None,
    jd_text: str | None = None,
) -> JobLead:
    """Create a JobLead from a manually pasted portal or Boss URL."""
    url = job_url.strip()
    domain = extract_domain(url)
    resolved_channel = channel or ("boss" if "zhipin.com" in domain else "portal")
    resolved_company = (company_name or "").strip() or infer_company_from_domain(domain)
    resume_id, default_role, skills = await _get_default_resume_context(session)
    resolved_title = (job_title or "").strip() or default_role

    score, reasons, greeting = score_job_heuristic(
        resume_skills=skills,
        target_role=default_role,
        job_title=resolved_title,
        jd_text=jd_text or "",
        company_name=resolved_company,
    )

    lead = JobLead(
        channel=resolved_channel,
        company_name=resolved_company,
        company_domain=domain,
        industry=(industry or "互联网").strip(),
        job_title=resolved_title,
        city=(city or "北京/上海").strip(),
        salary_range=(salary_range or "薪资面议").strip(),
        job_url=url,
        jd_text=(jd_text or "").strip(),
        match_score=score,
        match_reasons_json=json.dumps(reasons, ensure_ascii=False),
        custom_greeting=greeting,
        recommended_resume_id=resume_id,
        approval_status="discovered",
    )
    session.add(lead)
    await session.commit()
    await session.refresh(lead)
    return lead


def serialize_job_lead(lead: JobLead) -> dict[str, Any]:
    """Serialize ORM JobLead for REST API response."""
    legacy = lead.channel == "boss" and not lead.account_key and lead.approval_status == "applied"
    try:
        reasons = json.loads(lead.match_reasons_json or "[]")
    except json.JSONDecodeError:
        reasons = []
    return {
        "id": lead.id,
        "channel": lead.channel,
        "company_name": lead.company_name,
        "company_domain": lead.company_domain,
        "industry": lead.industry,
        "job_title": lead.job_title,
        "city": lead.city,
        "salary_range": lead.salary_range,
        "job_url": lead.job_url,
        "jd_text": lead.jd_text,
        "match_score": lead.match_score,
        "match_reasons": reasons,
        "custom_greeting": lead.custom_greeting,
        "recommended_resume_id": lead.recommended_resume_id,
        "campaign_id": lead.campaign_id,
        "company_size": lead.company_size or "",
        "skip_reason": "历史记录，没有可核实的发送凭证" if legacy else lead.skip_reason or "",
        "approval_status": "failed" if legacy else lead.approval_status,
        "delivery_stage": "uncertain" if legacy else lead.delivery_stage,
        "attachment_note": lead.attachment_note or "",
        "match_reason": lead.match_reason or "",
        "dry_run": bool(lead.dry_run),
        "discovered_at": lead.discovered_at.isoformat() if lead.discovered_at else None,
        "updated_at": lead.updated_at.isoformat() if lead.updated_at else None,
    }
