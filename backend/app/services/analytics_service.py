"""Five-dimensional recruitment analytics & DeepSeek LLM cost/cache-hit ledger queries."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentTask, Application, BossConversation, JobLead, LlmUsageLedger
from app.llm.budget_guard import SHANGHAI_TZ, UNSETTLED, BudgetGuard

STAGE_RANK: dict[str, int] = {
    "applied": 1,
    "viewed": 2,
    "screening": 3,
    "written_test": 4,
    "interview_1": 5,
    "interview_2": 6,
    "hr_interview": 7,
    "offer": 8,
    "rejected": 0,
}

STAGE_LABELS: dict[str, str] = {
    "applied": "已投递",
    "viewed": "已查看",
    "screening": "简历初筛",
    "written_test": "笔试/测评",
    "interview_1": "一面",
    "interview_2": "二面",
    "hr_interview": "HR面",
    "offer": "Offer / OC",
    "rejected": "已淘汰",
}

CHANNEL_META: list[tuple[str, str, bool]] = [
    ("boss", "Boss直聘", False),
    ("portal", "企业官网网申", False),
    ("liepin", "猎聘 (V2 预留)", True),
    ("zhilian", "智联招聘 (V2 预留)", True),
]


async def get_analytics_overview(
    session: AsyncSession,
    *,
    daily_budget_rmb: float = 10.0,
) -> dict[str, Any]:
    """Compute 5-dimensional overview: Industry, Company, Channel, Funnel, and AI Cost/Cache."""
    stored = (await session.execute(select(Application))).scalars().all()
    apps = [a for a in stored if a.channel != "boss" or (a.account_key and a.external_chat_id)]
    leads = (await session.scalars(select(JobLead).where(JobLead.dry_run.is_(False)))).all()
    chats = (await session.execute(select(BossConversation))).scalars().all()
    tasks = (await session.execute(select(AgentTask))).scalars().all()

    total_apps = len(apps)
    interview_stages = {"interview_1", "interview_2", "hr_interview"}
    active_interviews = sum(1 for a in apps if a.stage_normalized in interview_stages)
    written_tests = sum(1 for a in apps if a.stage_normalized == "written_test")
    offers = sum(1 for a in apps if a.stage_normalized == "offer")
    rejected = sum(1 for a in apps if a.stage_normalized == "rejected")
    boss_attention = sum(1 for c in chats if c.needs_attention)
    pending_hitl = sum(
        1 for t in tasks if t.status in ("awaiting_human", "awaiting_missing_field")
    )

    # 1. By Industry
    ind_map: dict[str, dict[str, Any]] = {}
    for a in apps:
        ind = a.industry or "其他"
        bucket = ind_map.setdefault(
            ind,
            {
                "name": ind,
                "industry": ind,
                "count": 0,
                "total": 0,
                "interview_count": 0,
                "offer_count": 0,
                "rejected_count": 0,
            },
        )
        bucket["count"] += 1
        bucket["total"] += 1
        if a.stage_normalized in interview_stages or a.stage_normalized == "offer":
            bucket["interview_count"] += 1
        if a.stage_normalized == "offer":
            bucket["offer_count"] += 1
        if a.stage_normalized == "rejected":
            bucket["rejected_count"] += 1
    by_industry = sorted(ind_map.values(), key=lambda x: x["total"], reverse=True)

    # 2. By Company
    comp_map: dict[str, dict[str, Any]] = {}
    for a in apps:
        key = a.company_name
        bucket = comp_map.setdefault(
            key,
            {
                "name": a.company_name,
                "company_name": a.company_name,
                "company_domain": a.company_domain,
                "industry": a.industry,
                "count": 0,
                "total": 0,
                "interviews": 0,
                "interview_count": 0,
                "offers": 0,
                "offer_count": 0,
                "highest_stage": a.stage_normalized,
                "highest_stage_label": STAGE_LABELS.get(a.stage_normalized, a.stage_raw_label),
            },
        )
        bucket["count"] += 1
        bucket["total"] += 1
        if a.stage_normalized in interview_stages or a.stage_normalized == "offer":
            bucket["interviews"] += 1
            bucket["interview_count"] += 1
        if a.stage_normalized == "offer":
            bucket["offers"] += 1
            bucket["offer_count"] += 1
        if STAGE_RANK.get(a.stage_normalized, 0) > STAGE_RANK.get(bucket["highest_stage"], 0):
            bucket["highest_stage"] = a.stage_normalized
            bucket["highest_stage_label"] = STAGE_LABELS.get(a.stage_normalized, a.stage_raw_label)
    by_company = sorted(
        comp_map.values(),
        key=lambda x: (x["offer_count"], STAGE_RANK.get(x["highest_stage"], 0), x["total"]),
        reverse=True,
    )

    # 3. By Channel (Boss + Portal + V2 placeholders)
    ch_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "interview_count": 0, "offer_count": 0, "leads_count": 0}
    )
    for a in apps:
        ch_counts[a.channel]["total"] += 1
        if a.stage_normalized in interview_stages or a.stage_normalized == "offer":
            ch_counts[a.channel]["interview_count"] += 1
        if a.stage_normalized == "offer":
            ch_counts[a.channel]["offer_count"] += 1
    for lead in leads:
        ch_counts[lead.channel]["leads_count"] += 1

    by_channel = [
        {
            "channel": code,
            "label": label,
            "display_name": label,
            "coming_soon": is_v2,
            "is_v2_placeholder": is_v2,
            "count": ch_counts[code]["total"],
            "total": ch_counts[code]["total"],
            "leads_count": ch_counts[code]["leads_count"],
            "interviews": ch_counts[code]["interview_count"],
            "interview_count": ch_counts[code]["interview_count"],
            "offers": ch_counts[code]["offer_count"],
            "offer_count": ch_counts[code]["offer_count"],
        }
        for code, label, is_v2 in CHANNEL_META
    ]

    # 4. Conversion Funnel (cumulative milestones)
    def _reached(min_rank: int) -> int:
        return sum(1 for a in apps if STAGE_RANK.get(a.stage_normalized, 0) >= min_rank)

    funnel_raw = [
        ("applied", "已投递", total_apps),
        ("viewed", "已查看 / 初筛", _reached(2)),
        ("written_test", "笔试 / 测评", _reached(4)),
        ("interview", "业务面试", _reached(5)),
        ("hr_interview", "HR 终面", _reached(7)),
        ("offer", "Offer / OC", _reached(8)),
    ]
    funnel = [
        {
            "stage": code,
            "label": label,
            "count": count,
            "rate": round(count / total_apps, 4) if total_apps > 0 else 0.0,
        }
        for code, label, count in funnel_raw
    ]

    # 5. Daily AI Cost & Cache Hit Rate (last 14 days in Asia/Shanghai)
    now_sh = datetime.now(timezone.utc).astimezone(SHANGHAI_TZ)
    cutoff_utc = (now_sh - timedelta(days=13)).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).astimezone(timezone.utc)
    ledger_rows = (
        await session.execute(
            select(LlmUsageLedger).where(
                LlmUsageLedger.created_at >= cutoff_utc,
                LlmUsageLedger.reasoning_effort.notin_(UNSETTLED),
            )
        )
    ).scalars().all()

    daily_buckets: dict[str, dict[str, Any]] = {}
    for offset in range(13, -1, -1):
        day_str = (now_sh - timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_buckets[day_str] = {
            "date": day_str,
            "cost_rmb": 0.0,
            "cache_hit_tokens": 0,
            "cache_miss_tokens": 0,
            "output_tokens": 0,
            "calls": 0,
            "off_peak_calls": 0,
            "cache_hit_rate": 0.0,
        }

    for row in ledger_rows:
        ts = row.created_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        day_str = ts.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
        if day_str in daily_buckets:
            b = daily_buckets[day_str]
            b["cost_rmb"] = round(b["cost_rmb"] + float(row.cost_rmb or 0.0), 8)
            b["cache_hit_tokens"] += int(row.input_cache_hit or 0)
            b["cache_miss_tokens"] += int(row.input_cache_miss or 0)
            b["output_tokens"] += int(row.output_tokens or 0)
            b["calls"] += 1
            if row.is_off_peak:
                b["off_peak_calls"] += 1

    daily_cost_trend: list[dict[str, Any]] = []
    for b in daily_buckets.values():
        total_in = b["cache_hit_tokens"] + b["cache_miss_tokens"]
        b["cache_hit_rate"] = round(b["cache_hit_tokens"] / total_in, 4) if total_in > 0 else 0.0
        daily_cost_trend.append(b)

    budget_guard = BudgetGuard(daily_budget_rmb=daily_budget_rmb)
    today_llm = await budget_guard.get_today_summary(session, daily_budget_rmb=daily_budget_rmb)
    all_ledger_cost = round(float(await session.scalar(
        select(func.sum(LlmUsageLedger.cost_rmb)).where(
            LlmUsageLedger.reasoning_effort.notin_(UNSETTLED)
        )
    ) or 0), 8)
    responded_count = sum(
        1 for a in apps if a.stage_normalized not in ("applied",)
    )
    response_rate = round(responded_count / total_apps, 4) if total_apps > 0 else 0.0

    return {
        "summary": {
            "total_applications": total_apps,
            "unverified_boss_history": len(stored) - total_apps,
            "total_leads": len(leads),
            "pending_leads": sum(1 for l in leads if l.approval_status == "discovered"),
            "active_interviews": active_interviews,
            "written_tests": written_tests,
            "offers": offers,
            "rejected": rejected,
            "response_rate": response_rate,
            "total_cost_rmb": all_ledger_cost,
            "boss_attention_count": boss_attention,
            "pending_hitl_count": pending_hitl,
            **today_llm,
        },
        "by_industry": by_industry,
        "by_company": by_company,
        "by_channel": by_channel,
        "funnel": funnel,
        "daily_cost": daily_cost_trend,
        "daily_cost_trend": daily_cost_trend,
    }


async def get_llm_usage_report(
    session: AsyncSession,
    *,
    limit: int = 100,
    daily_budget_rmb: float = 10.0,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Return detailed DeepSeek usage ledger, cache hit stats, and off-peak savings."""
    usage = LlmUsageLedger
    filters = [usage.task_id == task_id] if task_id else []
    rows = (await session.scalars(
        select(usage).where(*filters)
        .order_by(desc(usage.created_at), desc(usage.id)).limit(limit)
        .execution_options(populate_existing=True)
    )).all()

    # Limit affects the activity feed only. Totals and breakdowns always
    # reflect the complete matching ledger, including historical campaigns.
    groups = (await session.execute(
        select(
            usage.purpose, func.count(usage.id).label("calls"),
            func.sum(usage.cost_rmb).label("cost"),
            func.sum(usage.input_cache_hit).label("hits"),
            func.sum(usage.input_cache_miss).label("misses"),
            func.sum(usage.output_tokens).label("outputs"),
            func.sum(case((usage.is_off_peak, usage.cost_rmb), else_=0)).label("savings"),
        )
        .where(*filters, usage.reasoning_effort.notin_(UNSETTLED))
        .group_by(usage.purpose)
    )).all()
    reserved = await session.scalar(
        select(func.sum(usage.cost_rmb)).where(*filters, usage.reasoning_effort.in_(UNSETTLED))
    )
    total_cost = round(sum(g.cost for g in groups), 8)
    total_hit = sum(g.hits for g in groups)
    total_miss = sum(g.misses for g in groups)
    total_out = sum(g.outputs for g in groups)
    estimated_off_peak_savings_rmb = round(sum(g.savings for g in groups), 8)
    total_in = total_hit + total_miss
    overall_cache_hit_rate = round(total_hit / total_in, 4) if total_in > 0 else 0.0
    by_purpose = [
        {"purpose": g.purpose, "calls": g.calls, "cost_rmb": round(g.cost, 8),
         "tokens": g.hits + g.misses + g.outputs}
        for g in groups
    ]

    budget_guard = BudgetGuard(daily_budget_rmb=daily_budget_rmb)
    today_summary = await budget_guard.get_today_summary(session, daily_budget_rmb=daily_budget_rmb)

    serialized_items = [
        {
            "id": r.id,
            "task_id": r.task_id,
            "model": r.model,
            "purpose": r.purpose,
            "reasoning_effort": r.reasoning_effort,
            "input_cache_hit": r.input_cache_hit,
            "input_cache_miss": r.input_cache_miss,
            "output_tokens": r.output_tokens,
            "is_off_peak": r.is_off_peak,
            "billing_status": r.reasoning_effort if r.reasoning_effort in UNSETTLED else "settled",
            "reserved_rmb": r.cost_rmb if r.reasoning_effort in UNSETTLED else 0,
            "cost_rmb": 0 if r.reasoning_effort in UNSETTLED else round(r.cost_rmb, 8),
            "latency_ms": r.latency_ms,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]

    return {
        "today": today_summary,
        "totals": {
            "total_calls": sum(g.calls for g in groups),
            "reserved_rmb": round(float(reserved or 0), 8),
            "total_cost_rmb": total_cost,
            "total_cache_hit_tokens": total_hit,
            "total_cache_miss_tokens": total_miss,
            "total_output_tokens": total_out,
            "overall_cache_hit_rate": overall_cache_hit_rate,
            "estimated_off_peak_savings_rmb": estimated_off_peak_savings_rmb,
        },
        "by_purpose": sorted(by_purpose, key=lambda x: x["cost_rmb"], reverse=True),
        "records": serialized_items,
        "items": serialized_items,
    }
