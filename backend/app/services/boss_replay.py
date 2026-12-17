"""Browser-free replay. Writes reports, a reusable opening and DeepSeek's usage ledger."""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.browser.ego_runner import mask_sensitive_text
from app.channels.boss_opening import VERSION, OpeningSpec, OpeningWriter
from app.channels.boss_tools import BossTools, InvalidDecision, InvalidToolOutput
from app.config import get_settings
from app.db.init_db import load_all_settings
from app.db.models import ApplyCampaign, JobLead, LlmUsageLedger, Resume
from app.db.session import create_db_engine
from app.llm.budget_guard import UNSETTLED, BudgetExceededError
from app.llm.deepseek_gateway import DeepSeekGateway
from app.services.boss_replay_recheck import review_candidates
from app.services.boss_replay_report import render_report
from app.services.resume_service import build_scrubber_from_db, opening_spec_for, scrubbed_resume_context

LIMIT = 0.20
_SHANGHAI = timezone(timedelta(hours=8))


def sample(rows: list[JobLead]) -> list[JobLead]:
    """Freeze ten distinct historical contacts before generating any text, failures included."""
    def missing(r):
        return not re.search(r"大学|本科|硕士|博士|软件工程|\d{2}\s*届", r.custom_greeting)

    def promise(r):
        return re.search(r"每周|个月", r.custom_greeting)

    def role(key):
        return lambda r: re.search(key, r.job_title + "\n" + r.jd_text, re.I)

    selectors = [
        lambda r: not re.search(r"[。！？.!?]$", r.custom_greeting),
        missing, promise, lambda r: "个月" in r.custom_greeting,
        role("检索|RAG"), role("评测"), role("后端"), role("智能体|agent"), role("数据平台|数据基础"),
        lambda r: len(r.custom_greeting) >= 110,
    ]
    ordered = sorted(rows, key=lambda r: (len(r.custom_greeting), r.id))
    chosen = []
    companies = set()
    for predicate in selectors + [lambda _: True] * 10:
        if len(chosen) == 10:
            break
        pick = next((r for r in ordered if r.company_name not in companies and predicate(r)), None)
        if pick is not None:
            chosen.append(pick)
            companies.add(pick.company_name)
    if len(chosen) != 10:
        raise ValueError("不同公司的有回执历史样本不足 10 个，未调用模型")
    return chosen


async def ledger_rows(db: AsyncSession, task_id: str) -> list[dict]:
    entries = (await db.scalars(select(LlmUsageLedger).where(
        LlmUsageLedger.task_id == task_id).order_by(LlmUsageLedger.created_at))).all()
    return [{
        "time_utc": row.created_at.isoformat(), "purpose": row.purpose, "model": row.model,
        "input_cache_hit": row.input_cache_hit, "input_cache_miss": row.input_cache_miss,
        "output_tokens": row.output_tokens, "cost_rmb": row.cost_rmb, "latency_ms": row.latency_ms,
        "status": row.reasoning_effort if row.reasoning_effort in UNSETTLED else "settled",
    } for row in entries]


def write_report(folder: Path, data: dict) -> None:
    """No model input, account identifiers, conversation IDs or contact links are exported."""
    def save(name, value):
        tmp = folder / (name + ".tmp")
        tmp.write_text(value, encoding="utf-8")
        tmp.replace(folder / name)

    save("replay.json", json.dumps(data, ensure_ascii=False, indent=2))
    save("report.html", render_report(data))
    if d := data.get("opening"):
        save("opening.md", f"# BOSS 首次招呼 · 统一底稿 {VERSION}\n\n"
             f"**自我介绍**\n\n{d['introduction']}\n\n**简历经历**\n\n{d['experience']}\n\n"
             f"**岗位匹配**\n\n每岗仅生成这一句，最多 {d['room']} 字。此说明不发送。\n\n"
             f"**固定结束语**\n\n{d['closing']}\n")
    if data["ledger"]:
        with (folder / "ledger.csv").open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(data["ledger"][0]))
            writer.writeheader()
            writer.writerows(data["ledger"])


def _original_report(folder: Path, data: dict) -> dict:
    ledger = data["ledger"]
    try:
        previous = json.loads((folder / "replay.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("原回放报告缺失或损坏，不能续跑或复核") from exc
    if (not isinstance(previous, dict)
            or any(previous.get(k) != data[k] for k in ("task_id", "mode", "sent", "limit_rmb", "ledger"))
            or previous.get("total_rmb") != round(sum(r["cost_rmb"] for r in ledger), 8)):
        raise ValueError("原回放任务、预算或流水不一致，不能续跑或复核")
    jobs = previous.get("jobs")
    if (not isinstance(jobs, list) or len(jobs) != 10
            or any(not isinstance(job, dict) or any(job.get(k) != expected[k] for k in ("company", "title", "old"))
                   for job, expected in zip(jobs, data["jobs"], strict=True))):
        raise ValueError("原回放 10 岗顺序或历史原文不一致，不能续跑或复核")
    return previous


def _snapshot_failed_preparation(folder: Path, data: dict) -> None:
    """Require the original, finalized pre-job report and its exact settled ledger."""
    ledger = data["ledger"]
    if not ledger or any(row["purpose"] != "boss_cu_prepare_opening" or row["status"] != "settled"
                         for row in ledger):
        raise ValueError("只能续跑已有且全部结算的底稿流水，不得有岗位调用")
    previous = _original_report(folder, data)
    if previous.get("opening") != {} or (folder / "opening.md").exists():
        raise ValueError("原回放已有底稿或底稿状态不明，不能续跑")
    # A failed preparation changes only the issue text on each untouched historical row.
    if any(not job.get("issue") or {**job, "issue": "尚未回放"} != expected
           for job, expected in zip(previous["jobs"], data["jobs"], strict=True)):
        raise ValueError("原回放已进入岗位阶段，不能续跑")
    snapshot = folder / f"before-retry-{len(ledger)}"
    if snapshot.exists():  # An earlier reservation may have failed without adding a charge.
        snapshot = folder / f"{snapshot.name}-{datetime.now(_SHANGHAI):%Y%m%d-%H%M%S-%f}"
    snapshot.mkdir()
    shutil.copyfile(folder / "replay.json", snapshot / "replay.json")
    for name in ("report.html", "ledger.csv"):
        if (folder / name).is_file():
            shutil.copyfile(folder / name, snapshot / name)


def _folder(label: str) -> Path:
    if not re.fullmatch("[A-Za-z0-9_-]{1,48}", label):
        raise ValueError("回放编号仅允许字母、数字、下划线和短横线")
    return get_settings().resolved_runtime_dir / "boss_replays" / label


async def replay(db: AsyncSession, gateway: DeepSeekGateway, label: str, *,
                 paid: bool = False, retry_preparation: bool = False) -> dict:
    folder = _folder(label)
    if retry_preparation and not paid:
        raise ValueError("续跑底稿须同时指定 --paid 和 --retry-preparation")
    if not paid:
        return await _replay(db, gateway, folder, paid=False, retry_preparation=False)

    # One process owns this label from verification through final report publication.
    lock = folder.with_name(f".{label}.lock")
    try:
        lock.mkdir(parents=True)
    except FileExistsError as exc:
        raise ValueError("此编号正在回放或异常中断，禁止重复计费") from exc
    try:
        return await _replay(db, gateway, folder, paid=True, retry_preparation=retry_preparation)
    finally:
        lock.rmdir()


@dataclass
class _History:
    campaign_id: str
    spec: OpeningSpec
    safe: Callable[[str], str]
    source: str
    cases: list[JobLead]
    data: dict


async def _history(db: AsyncSession, folder: Path) -> _History:
    campaign = (await db.scalars(select(ApplyCampaign).where(
        ApplyCampaign.authorization_status == "paused", ApplyCampaign.status == "paused",
        ApplyCampaign.dry_run.is_(False)))).one_or_none()
    if not campaign:
        raise ValueError("需有一份暂停中的正式方案")
    cid = campaign.id
    resume = await db.get(Resume, campaign.resume_id)
    if not resume:
        raise ValueError("缺少授权简历")
    scrubber = await build_scrubber_from_db(db)
    safe = lambda text: mask_sensitive_text(scrubber.scrub_text(text))
    source = safe(scrubbed_resume_context(resume, scrubber)["raw_text"])
    intern = set(json.loads(campaign.strategy_json)["recruitment_types"]) == {"intern"}
    spec = await opening_spec_for(db, resume, intern=intern)
    leads = (await db.scalars(select(JobLead).where(
        JobLead.campaign_id == cid, JobLead.channel == "boss", JobLead.account_key == campaign.account_key,
        JobLead.delivery_stage.in_(("greeted", "resume_sent")), JobLead.dry_run.is_(False),
        JobLead.custom_greeting != "", JobLead.jd_text != "",
    ))).all()
    cases = sample([r for r in leads if json.loads(r.evidence_json).get("greeted", {}).get("content_verified") is True])
    task_id = f"boss:replay:{cid}:{folder.name}"
    data = {
        "task_id": task_id, "run_at": datetime.now(_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "historical_copy_only", "sent": 0, "limit_rmb": LIMIT, "ledger": [], "opening": {},
        "jobs": [{"company": safe(r.company_name), "title": safe(r.job_title), "old": safe(r.custom_greeting),
                  "valid": False, "issue": "尚未回放", "rewrites": 0, "length": 0, "complete": False,
                  "identity_ok": False, "decision_cost_rmb": 0.0} for r in cases],
    }
    return _History(cid, spec, safe, source, cases, data)


async def recheck(db: AsyncSession, label: str) -> Path:
    """Read the same historical inputs and final candidates. Never create a model client."""
    folder = _folder(label)
    if folder.with_name(f".{label}.lock").exists():
        raise ValueError("回放进行中或异常中断，不能复核")
    history = await _history(db, folder)
    history.data["ledger"] = await ledger_rows(db, history.data["task_id"])
    report = _original_report(folder, history.data)

    async def offline():
        raise RuntimeError("复核禁止调用模型")

    writer = OpeningWriter(BossTools(None, None, None, offline, history.safe), history.spec, history.source)
    text = review_candidates(report, writer, history.cases)
    result = folder / "recheck.md"
    result.write_text(text, encoding="utf-8")
    return result


async def _replay(db: AsyncSession, gateway: DeepSeekGateway, folder: Path, *,
                  paid: bool, retry_preparation: bool) -> dict:
    history = await _history(db, folder)
    cid, spec, safe = history.campaign_id, history.spec, history.safe
    cases, source, data = history.cases, history.source, history.data
    task_id = data["task_id"]
    gateway.apply_workbench_settings(await load_all_settings(db))
    guard = gateway.budget_guard
    guard.per_task_budget_rmb = min(guard.per_task_budget_rmb, LIMIT)
    if guard.per_task_budget_rmb < 0 or not gateway.is_configured:
        raise ValueError("请在工作台核实 DeepSeek 配置和预算")

    async def check():
        # No grant mutations. Before each billed call re-read the paused state and budget.
        status = (await db.execute(select(ApplyCampaign.status, ApplyCampaign.authorization_status,
                                          ApplyCampaign.resume_id).where(ApplyCampaign.id == cid))).one()
        if tuple(status) != ("paused", "paused", spec.resume_id):
            raise InvalidDecision("方案或暂停状态已变化，停止回放")
        await guard.check_budget(db, task_id=task_id)

    tools = BossTools(gateway, db, task_id, check, safe)
    writer = OpeningWriter(tools, spec, source)
    if not source.strip() or set(writer.facts) != {"school", "cohort", "major", "degree"}:
        raise ValueError("四项教育信息不完整，未开始回放")
    await check()
    if not paid:
        return data
    data["ledger"] = await ledger_rows(db, task_id)
    if retry_preparation:
        _snapshot_failed_preparation(folder, data)
    else:
        if data["ledger"] or folder.exists():
            raise ValueError("此编号已有回放或流水，禁止重复计费")
        folder.mkdir()
    write_report(folder, data)
    stopped = ""
    try:
        draft = await writer.prepare()
        data["opening"] = {"version": VERSION, "room": draft.room, **draft.model_dump(exclude={"anchor"})}
        for i, (row, job) in enumerate(zip(cases, data["jobs"]), 1):
            try:
                await writer.assess({"job_title": job["title"], "jd_text": safe(row.jd_text)}, ref=i)
            except InvalidToolOutput as exc:
                writer.audit.update(valid=False, issue=str(exc))
            job.update(writer.audit)
            job.update(
                identity_ok=all(v in re.sub(r"\s+", "", draft.introduction) for v in writer.facts.values()),
                complete=bool(job.get("match_sentence")) and all(
                    job.get(key, "").endswith(("。", "？", "！", "!", "?"))
                    for key in ("introduction", "experience", "match_sentence", "closing")),
                unsupported="未确认" in job["issue"],
            )
            data["ledger"] = await ledger_rows(db, task_id)
            write_report(folder, data)
    except BudgetExceededError:
        stopped = "已达费用或预留上限，未继续调用"
    except InvalidDecision as exc:
        stopped = str(exc)
    finally:
        if stopped:
            for job in data["jobs"]:
                if job["issue"] == "尚未回放":
                    job["issue"] = stopped
        data["ledger"] = await ledger_rows(db, task_id)
        data["total_rmb"] = round(sum(r["cost_rmb"] for r in data["ledger"]), 8)
        write_report(folder, data)
    return data


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--paid", action="store_true", help="允许调用已配置的 DeepSeek，最高 ¥0.20")
    parser.add_argument("--retry-preparation", action="store_true",
                        help="与 --paid 同用，仅从未进入岗位阶段的失败底稿续跑，沿用原编号及累计预算")
    parser.add_argument("--recheck", action="store_true",
                        help="只读复核已有回放的最终稿，只输出 recheck.md，不调用模型或浏览器")
    args = parser.parse_args()
    if args.recheck and (args.paid or args.retry_preparation):
        parser.error("--recheck 不能与 --paid 或 --retry-preparation 同用")
    runtime = args.runtime.resolve(strict=True)
    if not (runtime / "autoresume.db").is_file():
        parser.error("指定运行目录无既有工作台数据库")
    os.environ["AUTORESUME_RUNTIME_DIR"] = str(runtime)
    get_settings.cache_clear()
    path = runtime / "autoresume.db"
    if args.recheck:
        # The ordinary engine configures WAL. Open a read-only URI instead, without any write pragmas.
        engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_uri()}?mode=ro&uri=true")
    else:
        engine = create_db_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    try:
        async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as db:
            if args.recheck:
                print("仅离线复核，新增费用 ¥0.00：", await recheck(db, args.label))
                return
            data = await replay(db, DeepSeekGateway(), args.label, paid=args.paid,
                                retry_preparation=args.retry_preparation)
        print("历史回放" if args.paid else "仅预检：未调用模型")
        for j in data["jobs"]:
            print(j["company"], j["title"], len(j["old"]), "→", j["length"], j["issue"] or "通过")
        if args.paid:
            print(runtime / "boss_replays" / args.label, "合计 ¥", data["total_rmb"])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
