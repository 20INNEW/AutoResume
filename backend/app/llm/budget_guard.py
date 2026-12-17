"""DeepSeek RMB peak/off-peak pricing ledger and budget circuit breaker.

Pricing specification (2026-12-14, RMB per 1M tokens):
- Peak hours: Asia/Shanghai Mon-Fri 09:00-12:00 & 14:00-18:00, excluding CN statutory holidays
  - deepseek-flash (DeepSeek-V4.1-Flash-1214): hit=0.04, miss=2.00, output=8.00
  - deepseek-v4-pro:                           hit=0.30, miss=9.00, output=27.00
- Off-peak hours: all other hours (50% off)
  - deepseek-flash:                            hit=0.02, miss=1.00, output=4.00
  - deepseek-v4-pro:                           hit=0.15, miss=4.50, output=13.50
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LlmUsageLedger

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# Official CN statutory public holidays (2025-2027) excluded from peak billing.
CN_STATUTORY_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 28),
        date(2025, 1, 29),
        date(2025, 1, 30),
        date(2025, 1, 31),
        date(2025, 2, 1),
        date(2025, 2, 2),
        date(2025, 2, 3),
        date(2025, 2, 4),
        date(2025, 4, 4),
        date(2025, 4, 5),
        date(2025, 4, 6),
        date(2025, 5, 1),
        date(2025, 5, 2),
        date(2025, 5, 3),
        date(2025, 5, 4),
        date(2025, 5, 5),
        date(2025, 5, 31),
        date(2025, 6, 1),
        date(2025, 6, 2),
        date(2025, 10, 1),
        date(2025, 10, 2),
        date(2025, 10, 3),
        date(2025, 10, 4),
        date(2025, 10, 5),
        date(2025, 10, 6),
        date(2025, 10, 7),
        date(2025, 10, 8),
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
        date(2026, 2, 15),
        date(2026, 2, 16),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 2, 20),
        date(2026, 2, 21),
        date(2026, 2, 22),
        date(2026, 2, 23),
        date(2026, 4, 4),
        date(2026, 4, 5),
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 5, 2),
        date(2026, 5, 3),
        date(2026, 5, 4),
        date(2026, 5, 5),
        date(2026, 6, 19),
        date(2026, 6, 20),
        date(2026, 6, 21),
        date(2026, 9, 25),
        date(2026, 9, 26),
        date(2026, 9, 27),
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 3),
        date(2026, 10, 4),
        date(2026, 10, 5),
        date(2026, 10, 6),
        date(2026, 10, 7),
        # 2027
        date(2027, 1, 1),
        date(2027, 2, 5),
        date(2027, 2, 6),
        date(2027, 2, 7),
        date(2027, 2, 8),
        date(2027, 2, 9),
        date(2027, 2, 10),
        date(2027, 2, 11),
        date(2027, 4, 5),
        date(2027, 5, 1),
        date(2027, 5, 2),
        date(2027, 5, 3),
        date(2027, 6, 9),
        date(2027, 9, 15),
        date(2027, 10, 1),
        date(2027, 10, 2),
        date(2027, 10, 3),
        date(2027, 10, 4),
        date(2027, 10, 5),
        date(2027, 10, 6),
        date(2027, 10, 7),
    }
)


@dataclass(frozen=True)
class ModelPricing:
    """Peak RMB per 1M tokens (off-peak is exactly 50% of these rates)."""

    cache_hit_peak: float
    cache_miss_peak: float
    output_peak: float

    @property
    def cache_hit_off_peak(self) -> float:
        return round(self.cache_hit_peak * 0.5, 6)

    @property
    def cache_miss_off_peak(self) -> float:
        return round(self.cache_miss_peak * 0.5, 6)

    @property
    def output_off_peak(self) -> float:
        return round(self.output_peak * 0.5, 6)


MODEL_PRICING_TABLE: dict[str, ModelPricing] = {
    "deepseek-flash": ModelPricing(cache_hit_peak=0.04, cache_miss_peak=2.00, output_peak=8.00),
    "deepseek-v4.1-flash-1214": ModelPricing(
        cache_hit_peak=0.04, cache_miss_peak=2.00, output_peak=8.00
    ),
    "deepseek-v4-pro": ModelPricing(cache_hit_peak=0.30, cache_miss_peak=9.00, output_peak=27.00),
}

# DeepSeek Standalone Web Search API (/v1/tools/search): $0.75 per 1,000 non-empty 200 responses ≈ ¥0.0054/req
WEB_SEARCH_COST_PER_REQUEST_RMB = 0.0054
# Reserved rows are never counted as settled spend. If a transport error or
# interrupted process leaves billing uncertain, the hold stays visible.
UNSETTLED = ("reserved", "unconfirmed")


class BudgetExceededError(RuntimeError):
    """Raised by BudgetGuard when daily or per-task RMB budget limit is reached."""

    def __init__(
        self,
        *,
        scope: str,
        current_rmb: float,
        limit_rmb: float,
        task_id: str | None = None,
        requested_rmb: float = 0.0,
    ) -> None:
        self.scope = scope
        self.current_rmb = round(current_rmb, 6)
        self.limit_rmb = round(limit_rmb, 6)
        self.task_id = task_id
        self.requested_rmb = requested_rmb
        scope_label = "每日预算" if scope == "daily" else f"单任务预算({task_id})"
        super().__init__(
            f"DeepSeek 费用熔断：{scope_label}不足 "
            f"(已用及预留 ¥{self.current_rmb:.6f}，本次需预留 ¥{requested_rmb:.6f}，上限 ¥{self.limit_rmb:.6f})"
        )


def resolve_model_pricing(model: str) -> ModelPricing:
    """Resolve pricing rates for a DeepSeek model identifier."""
    norm = (model or "deepseek-flash").strip().lower()
    if norm in MODEL_PRICING_TABLE:
        return MODEL_PRICING_TABLE[norm]
    raise ValueError("DeepSeek 模型未配置计价规则，已阻止调用。")


def is_off_peak_time(
    dt: datetime | None = None,
    *,
    holidays: frozenset[date] | set[date] = CN_STATUTORY_HOLIDAYS,
) -> bool:
    """Return True when the timestamp falls in DeepSeek's 50%-off off-peak window.

    Peak windows (Asia/Shanghai): Mon-Fri 09:00-12:00 and 14:00-18:00, excluding CN holidays.
    """
    now = dt or datetime.now(timezone.utc)
    if now.tzinfo is None:
        shanghai_dt = now.replace(tzinfo=SHANGHAI_TZ)
    else:
        shanghai_dt = now.astimezone(SHANGHAI_TZ)

    # Weekends (Saturday=5, Sunday=6) are always off-peak
    if shanghai_dt.weekday() >= 5:
        return True

    # China statutory public holidays are always off-peak
    if shanghai_dt.date() in holidays:
        return True

    t = shanghai_dt.time()
    in_morning_peak = time(9, 0) <= t < time(12, 0)
    in_afternoon_peak = time(14, 0) <= t < time(18, 0)
    return not (in_morning_peak or in_afternoon_peak)


def calculate_cost_rmb(
    *,
    model: str,
    input_cache_hit: int,
    input_cache_miss: int,
    output_tokens: int,
    dt: datetime | None = None,
    off_peak_override: bool | None = None,
    holidays: frozenset[date] | set[date] = CN_STATUTORY_HOLIDAYS,
) -> tuple[float, bool]:
    """Calculate exact RMB cost and off-peak flag for a single DeepSeek request."""
    pricing = resolve_model_pricing(model)
    off_peak = off_peak_override if off_peak_override is not None else is_off_peak_time(
        dt, holidays=holidays
    )

    hit_rate = pricing.cache_hit_off_peak if off_peak else pricing.cache_hit_peak
    miss_rate = pricing.cache_miss_off_peak if off_peak else pricing.cache_miss_peak
    out_rate = pricing.output_off_peak if off_peak else pricing.output_peak

    cost = (
        max(0, input_cache_hit) * hit_rate
        + max(0, input_cache_miss) * miss_rate
        + max(0, output_tokens) * out_rate
    ) / 1_000_000.0
    return round(cost, 8), off_peak


def shanghai_day_bounds_utc(dt: datetime | None = None) -> tuple[datetime, datetime]:
    """Return UTC start/end timestamps corresponding to the Asia/Shanghai calendar day."""
    now = dt or datetime.now(timezone.utc)
    shanghai_now = now.astimezone(SHANGHAI_TZ) if now.tzinfo else now.replace(tzinfo=SHANGHAI_TZ)
    start_local = datetime.combine(shanghai_now.date(), time(0, 0), tzinfo=SHANGHAI_TZ)
    end_local = datetime.combine(shanghai_now.date(), time(23, 59, 59, 999999), tzinfo=SHANGHAI_TZ)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _utc(dt: datetime | None) -> datetime:
    when = dt or datetime.now(timezone.utc)
    if not when.tzinfo:
        when = when.replace(tzinfo=SHANGHAI_TZ)
    return when.astimezone(timezone.utc)


class BudgetGuard:
    """Enforces daily and per-task RMB ceilings and records every LLM call to SQLite."""

    def __init__(
        self,
        *,
        daily_budget_rmb: float = 10.0,
        per_task_budget_rmb: float = 2.0,
    ) -> None:
        self.daily_budget_rmb = daily_budget_rmb
        self.per_task_budget_rmb = per_task_budget_rmb

    async def get_today_cost(self, session: AsyncSession, *, dt: datetime | None = None) -> float:
        start_utc, end_utc = shanghai_day_bounds_utc(dt)
        stmt = select(func.coalesce(func.sum(LlmUsageLedger.cost_rmb), 0.0)).where(
            LlmUsageLedger.created_at >= start_utc,
            LlmUsageLedger.created_at <= end_utc,
        )
        result = await session.execute(stmt)
        return float(result.scalar_one() or 0.0)

    async def get_task_cost(self, session: AsyncSession, task_id: str) -> float:
        stmt = select(func.coalesce(func.sum(LlmUsageLedger.cost_rmb), 0.0)).where(
            LlmUsageLedger.task_id == task_id
        )
        result = await session.execute(stmt)
        return float(result.scalar_one() or 0.0)

    async def check_budget(
        self,
        session: AsyncSession,
        *,
        task_id: str | None = None,
        daily_budget_rmb: float | None = None,
        per_task_budget_rmb: float | None = None,
        dt: datetime | None = None,
        requested_rmb: float = 0.0,
    ) -> None:
        """Raise BudgetExceededError if daily or per-task spending reached limit."""
        daily_limit = daily_budget_rmb if daily_budget_rmb is not None else self.daily_budget_rmb
        task_limit = (
            per_task_budget_rmb if per_task_budget_rmb is not None else self.per_task_budget_rmb
        )

        if not (0 <= daily_limit < float("inf") and 0 <= task_limit < float("inf")):
            raise ValueError("DeepSeek 预算必须为非负有限数。")

        today_cost = await self.get_today_cost(session, dt=dt)
        if round(today_cost, 8) >= daily_limit or round(today_cost + requested_rmb, 8) > daily_limit:
            raise BudgetExceededError(
                scope="daily",
                current_rmb=today_cost,
                limit_rmb=daily_limit,
                task_id=task_id,
                requested_rmb=requested_rmb,
            )

        if task_id:
            task_cost = await self.get_task_cost(session, task_id)
            if round(task_cost, 8) >= task_limit or round(task_cost + requested_rmb, 8) > task_limit:
                raise BudgetExceededError(
                    scope="per_task",
                    current_rmb=task_cost,
                    limit_rmb=task_limit,
                    task_id=task_id,
                    requested_rmb=requested_rmb,
                )

    async def reserve(
        self,
        session: AsyncSession,
        *,
        model: str,
        purpose: str,
        amount: float,
        task_id: str | None,
        daily_budget_rmb: float | None = None,
        per_task_budget_rmb: float | None = None,
    ) -> LlmUsageLedger:
        """Atomically claim budget across workers before dispatching a paid request.

        An independent, short SQLite transaction avoids committing caller state,
        holds no write lock during I/O and survives cancellation or caller rollback.
        """
        if session is None or session.bind is None:
            raise ValueError("缺少用量账本会话，已阻止 DeepSeek 调用。")
        async with AsyncSession(bind=session.bind, expire_on_commit=False) as ledger:
            await ledger.execute(text("BEGIN IMMEDIATE"))
            now = datetime.now(timezone.utc)
            task_id = (task_id or "").strip() or f"{purpose}:{now.astimezone(SHANGHAI_TZ):%Y%m%d}"
            await self.check_budget(
                ledger, task_id=task_id, dt=now, requested_rmb=amount,
                daily_budget_rmb=daily_budget_rmb, per_task_budget_rmb=per_task_budget_rmb,
            )
            row = LlmUsageLedger(
                model=model, purpose=purpose, task_id=task_id, reasoning_effort="reserved",
                cost_rmb=amount, created_at=now,
            )
            ledger.add(row)
            await ledger.commit()
            return row

    async def settle(
        self,
        session: AsyncSession,
        hold: LlmUsageLedger,
        *,
        reasoning_effort: str,
        latency_ms: int,
        tokens: tuple[int, int, int] = (0, 0, 0),
        unbilled: bool = False,
    ) -> None:
        """Replace the hold exactly once, before processing untrusted model output."""
        async with AsyncSession(bind=session.bind, expire_on_commit=False) as ledger:
            ledger.add(hold)
            if unbilled:
                await ledger.delete(hold)
            else:
                hold.reasoning_effort = reasoning_effort
                hold.latency_ms = latency_ms
                if reasoning_effort != "unconfirmed" and hold.model != "deepseek-search":
                    hold.input_cache_hit, hold.input_cache_miss, hold.output_tokens = tokens
                    hold.cost_rmb, hold.is_off_peak = calculate_cost_rmb(
                        model=hold.model, input_cache_hit=tokens[0], input_cache_miss=tokens[1],
                        output_tokens=tokens[2], dt=hold.created_at,
                    )
            await ledger.commit()

    async def record_usage(
        self,
        session: AsyncSession,
        *,
        model: str,
        purpose: str,
        reasoning_effort: str,
        input_cache_hit: int,
        input_cache_miss: int,
        output_tokens: int,
        latency_ms: int,
        task_id: str | None = None,
        dt: datetime | None = None,
    ) -> LlmUsageLedger:
        """Compute cost and insert a ledger record."""
        cost_rmb, off_peak = calculate_cost_rmb(
            model=model,
            input_cache_hit=input_cache_hit,
            input_cache_miss=input_cache_miss,
            output_tokens=output_tokens,
            dt=dt,
        )
        entry = LlmUsageLedger(
            task_id=task_id,
            model=model,
            purpose=purpose,
            reasoning_effort=reasoning_effort,
            input_cache_hit=input_cache_hit,
            input_cache_miss=input_cache_miss,
            output_tokens=output_tokens,
            is_off_peak=off_peak,
            cost_rmb=cost_rmb,
            latency_ms=latency_ms,
            created_at=_utc(dt),
        )
        session.add(entry)
        await session.commit()
        await session.refresh(entry)
        return entry

    async def record_search_usage(
        self,
        session: AsyncSession,
        *,
        successful_queries: int,
        latency_ms: int,
        purpose: str = "web_search",
        task_id: str | None = None,
        dt: datetime | None = None,
    ) -> LlmUsageLedger | None:
        """Record billable DeepSeek /v1/tools/search calls (only non-empty HTTP 200 responses are billed)."""
        if successful_queries <= 0:
            return None
        cost_rmb = round(successful_queries * WEB_SEARCH_COST_PER_REQUEST_RMB, 6)
        entry = LlmUsageLedger(
            task_id=task_id,
            model="deepseek-search",
            purpose=purpose,
            reasoning_effort="none",
            input_cache_hit=0,
            input_cache_miss=0,
            output_tokens=0,
            # DeepSeek /v1/tools/search is flat-rate ($0.75/1000) with no off-peak 50% discount.
            is_off_peak=False,
            cost_rmb=cost_rmb,
            latency_ms=latency_ms,
            created_at=_utc(dt),
        )
        session.add(entry)
        await session.commit()
        await session.refresh(entry)
        return entry

    async def get_today_summary(
        self,
        session: AsyncSession,
        *,
        daily_budget_rmb: float | None = None,
        dt: datetime | None = None,
    ) -> dict[str, object]:
        """Return live top-bar summary metrics (cost, cache hit rate, off-peak tier)."""
        start_utc, end_utc = shanghai_day_bounds_utc(dt)
        stmt = select(
            func.coalesce(func.sum(LlmUsageLedger.cost_rmb), 0.0),
            func.coalesce(func.sum(LlmUsageLedger.input_cache_hit), 0),
            func.coalesce(func.sum(LlmUsageLedger.input_cache_miss), 0),
            func.coalesce(func.sum(LlmUsageLedger.output_tokens), 0),
            func.count(LlmUsageLedger.id),
        ).where(
            LlmUsageLedger.reasoning_effort.notin_(UNSETTLED),
            LlmUsageLedger.created_at >= start_utc,
            LlmUsageLedger.created_at <= end_utc,
        )
        row = (await session.execute(stmt)).one()
        cost_rmb = round(float(row[0] or 0.0), 8)
        pending = await session.scalar(
            select(func.sum(LlmUsageLedger.cost_rmb)).where(
                LlmUsageLedger.reasoning_effort.in_(UNSETTLED),
                LlmUsageLedger.created_at.between(start_utc, end_utc),
            )
        )
        cache_hit = int(row[1] or 0)
        cache_miss = int(row[2] or 0)
        output_tokens = int(row[3] or 0)
        call_count = int(row[4] or 0)

        total_input = cache_hit + cache_miss
        cache_hit_rate = round(cache_hit / total_input, 4) if total_input > 0 else 0.0
        off_peak = is_off_peak_time(dt)
        limit = daily_budget_rmb if daily_budget_rmb is not None else self.daily_budget_rmb

        return {
            "today_cost_rmb": cost_rmb,
            "daily_budget_rmb": limit,
            "reserved_rmb": round(float(pending or 0), 8),
            "budget_utilization": round((cost_rmb + (pending or 0)) / limit, 4) if limit > 0 else 1.0,
            "cache_hit_tokens": cache_hit,
            "cache_miss_tokens": cache_miss,
            "output_tokens": output_tokens,
            "cache_hit_rate": cache_hit_rate,
            "calls_today": call_count,
            "is_off_peak": off_peak,
            "pricing_tier": "off_peak_50pct" if off_peak else "peak",
            "pricing_label": "空闲时段 (5折)" if off_peak else "高峰时段 (标准价)",
        }
