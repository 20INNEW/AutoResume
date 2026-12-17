"""Offline review of frozen copy, never an application decision or a receipt."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html import escape

from pydantic import ValidationError

from app.channels.boss_opening import VERSION, Match, Opening, OpeningWriter, document_path, units
from app.db.models import JobLead
from app.services.boss_replay_report import _passed


def _bound_opening(report: dict, writer: OpeningWriter) -> Opening:
    # The published draft omits the source anchor. Read it only from the matching
    # versioned document; prepare() would allow regeneration and cache writes.
    try:
        doc = json.loads(document_path(writer.spec.resume_id).read_text(encoding="utf-8"))
        draft = Opening.model_validate(doc["opening"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("缺少原始底稿及简历依据，不能复核") from exc
    published = {"version": VERSION, "room": draft.room, **draft.model_dump(exclude={"anchor"})}
    if doc.get("binding") != writer.spec.binding or report.get("opening") != published:
        raise ValueError("简历版本、相关偏好或统一底稿已变化，不能复核")
    if set(writer.facts) != {"school", "cohort", "major", "degree"} or not writer.source.strip():
        raise ValueError("简历或四项教育信息不完整，不能复核")
    return draft


def _md(value: str) -> str:
    # Untrusted job text must not turn into embedded HTML, links or image requests.
    value = escape(value, quote=False).replace("\n", "↵").replace("\r", "↵")
    return re.sub(r"([\\`*_|\[\]])", r"\\\1", value)


def _metric(lengths: list[int], count: int) -> str:
    if not lengths:
        return f"0 / {count} | — | —"
    target = sum(n >= 110 for n in lengths)
    return (f"{len(lengths)} / {count} | {min(lengths)}–{max(lengths)} 字 | "
            f"{target} / {len(lengths)}（{target / len(lengths):.0%}）")


def review_candidates(report: dict, writer: OpeningWriter, cases: list[JobLead]) -> str:
    matches = [row for row in report["ledger"] if row["purpose"] == "boss_cu_match"]
    if len(matches) != len(cases) or any(row["status"] != "settled" for row in report["ledger"]):
        raise ValueError("需已完成的 10 岗回放及结算流水，不能复核")
    # Original reports intentionally exclude full JDs. Refuse changed historical rows.
    first_call = datetime.fromisoformat(matches[0]["time_utc"]).replace(tzinfo=timezone.utc)
    if any(row.updated_at.replace(tzinfo=timezone.utc) > first_call for row in cases):
        raise ValueError("历史岗位记录在回放后发生变化，不能复核")

    draft = writer.opening = _bound_opening(report, writer)
    fixed_issue = writer.draft_issue(draft)
    fixed = draft.model_dump(exclude={"anchor"})
    safe = writer.tools.safe
    original, current, rows, details = [], [], [], []
    for index, (job, case) in enumerate(zip(report["jobs"], cases, strict=True), 1):
        if any(job.get(k) != value for k, value in fixed.items()):
            raise ValueError(f"第 {index} 岗的固定正文与统一底稿不一致，不能复核")
        jd = safe(case.jd_text)
        sentence = job.get("match_sentence") or ""
        full = draft.assemble(sentence) if sentence else ""
        length = units(full)
        changes = []
        try:
            candidate = Match(match_sentence=sentence, jd_quote=job.get("jd_quote"),
                              resume_quote=job.get("resume_quote")).restore_quotes(jd, writer.source)
        except ValidationError:
            issue = "缺少可核对的最终候选或原文引证"
        else:
            if candidate.match_sentence != sentence or length != job.get("length"):
                issue = "留存正文与原回放记录不一致"
            else:
                issue = fixed_issue or writer.match_issue(candidate, jd)
            for key, label in (("resume_quote", "简历"), ("jd_quote", "岗位")):
                after = getattr(candidate, key)
                if after != job[key]:
                    changes.append(f"- {label}引证：{_md(safe(job[key]))} → {_md(safe(after))}")

        passed = _passed(job)
        if passed:
            original.append(job["length"])
        if not issue:
            current.append(length)
        title = f"{index:02} · {_md(job['company'])} · {_md(job['title'])}"
        rows.append(f"| {title} | {length} | {'通过' if passed else '拦截'} | "
                    f"{'拦截' if issue else '通过'} | {'已复原' if changes else '未变'} |")
        if not passed or issue or changes:
            reason = "通过" if passed else "拦截：" + (job.get("issue") or "原校验未通过")
            details.extend([f"### {title}", "", f"- 首次回放：{_md(safe(reason))}"])
            if job.get("correction_reason"):
                details.append(f"- 首次回放的纠错原因：{_md(safe(job['correction_reason']))}")
            details.extend(changes)
            details.extend([f"- 离线复核：{'拦截：' + _md(issue) if issue else '通过'}",
                            f"- 原候选正文：{_md(safe(full)) or '无'}", ""])
    return "\n".join([
        "# BOSS 首条招呼 · 离线复核", "",
        f"原回放：{_md(report['task_id'])} · {_md(report['run_at'])}（上海时间）", "",
        "只核验原回放的最终候选。未重写正文，未调用模型或浏览器，新增费用 ¥0.00。"
        "本表不是发送记录或投递回执。", "",
        "| 阶段 | 合格数 | 合格稿字数 | 合格稿中 ≥110 字 |",
        "| --- | ---: | ---: | ---: |",
        f"| 首次回放 | {_metric(original, len(cases))} |",
        f"| 离线复核 | {_metric(current, len(cases))} |", "",
        "全文按 UTF-16 计数，合格范围 100–120 字，目标为至少 80% 的合格稿达到 110 字。", "",
        "## 逐岗对照", "", "| 公司与岗位 | 字数 | 首次回放 | 离线复核 | 引证 |",
        "| --- | ---: | --- | --- | --- |", *rows, "",
        "## 拦截与引证变化", "",
        "仅当差异限于同一位置的空白形式或康熙部首字形时，才复原简历或岗位原文。↵ 表示原文换行。", "",
        *(details or ["无拦截或引证变化。", ""]),
    ])
