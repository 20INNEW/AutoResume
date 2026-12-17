"""Standalone, printable comparison of historical first contacts and unsent drafts."""
from __future__ import annotations

from decimal import Decimal
from html import escape


_PURPOSE = {
    "boss_cu_prepare_opening": "底稿生成",
    "boss_cu_match": "岗位匹配",
    "boss_cu_rewrite": "文案纠错",
}
_STATUS = {"settled": "已结算", "reserved": "预留", "unconfirmed": "待核对"}
_PARTS = ("introduction", "experience", "match_sentence", "closing")


def _text(value: object) -> str:
    return escape(str(value)) if value not in (None, "") else "—"


def _money(value: object) -> str:
    if value in (None, ""):
        return "—"
    whole, fraction = f"{Decimal(str(value)):.8f}".split(".")
    return f"¥{whole}." + fraction.rstrip("0").ljust(2, "0")


def _total(rows: list[dict]) -> str:
    if any(row.get("cost_rmb") is None for row in rows):
        return "—"
    return _money(sum(Decimal(str(row["cost_rmb"])) for row in rows))


def _has_parts(job: dict) -> bool:
    return job.get("complete") is True and all((job.get(k) or "").strip() for k in _PARTS)


def _passed(job: dict) -> bool:
    return (job.get("valid") is True and _has_parts(job) and job.get("identity_ok") is True
            and job.get("unsupported") is False and 100 <= (job.get("length") or 0) <= 120)


def _job(index: int, job: dict) -> str:
    passed = _passed(job)
    old = job.get("old") or ""
    parts = [escape(job.get(key) or "") for key in _PARTS]
    if parts[2]:
        parts[2] = f"<mark>{parts[2]}</mark>"
    draft = "".join(parts) or "未生成文案"
    note = ""
    if job.get("correction_reason"):
        note += f'<p class="note">纠错原因：{_text(job["correction_reason"])}</p>'
    if not passed:
        note += f'<p class="warning">未通过：{_text(job.get("issue") or "缺少完整、有效的校验结果")}</p>'
    evidence = "".join(
        f"<div><b>{label}</b>{_text(job[key])}</div>"
        for key, label in (("jd_quote", "职位依据"), ("resume_quote", "简历依据")) if job.get(key)
    )
    return f"""
<article id="job-{index}">
  <div class="line">
    <h3><span class="index">{index:02}</span>{_text(job.get('company'))} · {_text(job.get('title'))}</h3>
    <strong class="{'ok' if passed else 'warning'}">{'通过' if passed else '已拦截'}</strong>
  </div>
  <div class="compare">
    <section><h4>历史原文 · {len(old) if old else '—'} 字</h4><p>{_text(old)}</p></section>
    <section><h4>试跑稿 · {_text(job.get('length'))} 字</h4><p>{draft}</p></section>
  </div>
  {note}
  <div class="sources">{evidence}</div>
  <div class="meta">纠错 {_text(job.get('rewrites'))} 次　·　岗位费用 {_money(job.get('decision_cost_rmb'))}</div>
</article>"""


def _ledger(rows: list[dict]) -> str:
    if not rows:
        return "<p>本次未记录费用流水。</p>"
    groups = {purpose: [] for purpose in _PURPOSE}
    entries = []
    for i, row in enumerate(rows, 1):
        purpose = row.get("purpose")
        groups.setdefault(purpose, []).append(row)
        status = row.get("status")
        cells = (i, _PURPOSE.get(purpose, purpose), row.get("model"), row.get("input_cache_hit"),
                 row.get("input_cache_miss"), row.get("output_tokens"), row.get("latency_ms"),
                 _STATUS.get(status, status), _money(row.get("cost_rmb")))
        entries.append("<tr>" + "".join(f"<td>{_text(c)}</td>" for c in cells) + "</tr>")
    summary = "".join(
        f"<span>{_text(_PURPOSE.get(purpose, purpose))} · {len(group)} 笔 <b>{_total(group)}</b></span>"
        for purpose, group in groups.items()
    )
    return f"""
<div class="stats">{summary}</div>
<p class="note">金额按本次模型流水汇总，含预留和待核对金额。输入、输出按 token 计。</p>
<div class="scroll"><table aria-label="逐笔模型用量及费用">
  <thead><tr><th>序号</th><th>用途</th><th>模型</th><th>输入命中</th><th>输入未命中</th>
  <th>输出</th><th>耗时 ms</th><th>状态</th><th>金额</th></tr></thead>
  <tbody>{''.join(entries)}</tbody>
</table></div>"""


def render_report(data: dict) -> str:
    """Render the supplied snapshot without loading a model, network or local state."""
    jobs = data.get("jobs") or []
    ledger = data.get("ledger") or []
    opening = data.get("opening") or {}
    passed = [job for job in jobs if _passed(job)]
    count, good = len(jobs), len(passed)
    target = sum(job["length"] >= 110 for job in passed)
    percent = f"{target / good:.0%}" if good else "—"
    promises = sum(job.get("unsupported") is True for job in jobs)
    unknown = sum(job.get("unsupported") is None for job in jobs)
    promises_label = f"{promises} 条" + (f" · {unknown} 待核对" if unknown else "")
    blocked = "、".join(
        f'<a href="#job-{i}">{i:02}</a>' for i, job in enumerate(jobs, 1) if not _passed(job)
    )
    notice = f'<p class="warning">未通过的岗位：{blocked}</p>' if blocked else ""
    comparisons = "".join(_job(i, job) for i, job in enumerate(jobs, 1)) or "<p>暂无岗位样本。</p>"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>BOSS 首条招呼回放 · AutoResume V1.1</title>
<style>{_STYLE}</style></head>
<body><main id="top">
<header>
  <div class="line"><strong class="brand">AutoResume　/　V1.1</strong>
    <span class="meta">上海时间　{_text(data.get('run_at'))}</span></div>
  <h1>BOSS 首条招呼回放</h1>
  <div class="line"><span>复用 {count} 个历史岗位，仅生成对照稿，未向 HR 发送。</span>
    <nav><a href="#jobs">查看新旧对照 ↓</a><a href="#ledger">费用流水 ↓</a></nav></div>
  <div class="metrics">
    <div>合格文案<strong>{good} / {count}</strong>完整长度 100–120 字</div>
    <div>合格稿中达到 110 字<strong class="{'warning' if target * 5 < good * 4 else ''}">{percent}</strong>
      {target} / {good} 条 · 目标 ≥ 80%</div>
    <div>回放费用<strong>{_total(ledger) if ledger else '—'}</strong>本轮上限 ¥0.20</div>
  </div>
  <div class="stats">
    <span>四段完整 <b>{sum(map(_has_parts, jobs))} / {count}</b></span>
    <span>身份齐全 <b>{sum(j.get('identity_ok') is True for j in jobs)} / {count}</b></span>
    <span>未经确认的承诺 <b>{promises_label}</b></span>
    <span>逐岗纠错 <b>{sum(j.get('rewrites') or 0 for j in jobs)} 次</b></span>
  </div>{notice}
</header>
<section class="base">
  <div class="line"><h2>统一底稿</h2><span class="meta">版本　{_text(opening.get('version'))}</span></div>
  <dl>
    <dt>自我介绍</dt><dd>{_text(opening.get('introduction'))}</dd>
    <dt>项目经历</dt><dd>{_text(opening.get('experience'))}</dd>
    <dt>岗位匹配</dt><dd><mark>AI 根据本岗职责和简历单独撰写</mark></dd>
    <dt>结束语</dt><dd>{_text(opening.get('closing'))}</dd>
  </dl>
</section>
<section id="jobs">
  <div class="line"><h2>新旧全文对照</h2><span class="meta"><mark>高亮</mark> 为逐岗生成的匹配句</span></div>
  {comparisons}
</section>
<section id="ledger">
  <div class="line"><h2>费用流水</h2><a href="#top">回到顶部 ↑</a></div>
  {_ledger(ledger)}
  <footer>任务编号　{_text(data.get('task_id'))}</footer>
</section>
</main></body></html>"""


_STYLE = """
:root{--ink:#18213a;--sub:#53617b;--line:#e3e6ef;--accent:#5146d6;--tint:#efeeff}
*{box-sizing:border-box}
body{margin:0;background:#f5f6fa;color:var(--ink);font:16px/1.75 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
     font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:1100px;margin:32px auto;background:#fff;padding:36px clamp(18px,5vw,64px);border-top:5px solid var(--accent)}
h1,h2,h3,h4,p,dl,dd{margin:0}
h1{font-size:clamp(28px,4vw,40px);margin:24px 0 6px;line-height:1.3;letter-spacing:-.04em}
h2{font-size:22px}h3{font-size:18px;line-height:1.5}h4,.meta,.note,.stats,footer{font-size:14px;color:var(--sub)}
a,.brand,.index{color:var(--accent)}a{text-underline-offset:4px}a+a{margin-left:20px}
.line,.stats{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px 18px}
.brand{letter-spacing:.04em}.metrics{display:grid;grid-template-columns:1fr 1fr 1.2fr;
  margin-top:28px;border-block:1px solid var(--line);padding:20px 0;color:var(--sub);font-size:14px}
.metrics>div+div{border-left:1px solid var(--line);padding-left:10%}
.metrics strong{display:block;font-size:clamp(23px,3vw,34px);line-height:1.45;color:var(--ink)}
.stats{padding-top:14px}.stats b{margin-left:6px;color:var(--ink)}
.ok{color:#08745b}.warning,.metrics .warning{color:#a4400b}
p.warning{margin-top:12px;padding:8px 14px;background:#fff6ee;border-left:3px solid #a4400b}
.base{margin:26px 0 32px;background:#f7f8fd;padding:20px 24px}
dl{display:grid;grid-template-columns:auto 1fr;gap:8px 24px;margin-top:12px}dt{color:var(--sub)}
mark{color:#3c32b6;background:var(--tint);font-weight:600}
article{border-top:1px solid var(--line);padding:24px 0}article:first-of-type{margin-top:12px}
article:target{border-top:3px solid var(--accent)}.index{margin-right:12px}
.compare{display:grid;grid-template-columns:2fr 3fr;gap:24px;margin:14px 0}
.compare section:first-child{color:var(--sub)}h4{margin-bottom:4px}.compare p{white-space:pre-wrap}
.compare section+section{border-left:1px solid var(--line);padding-left:24px}
.sources{font-size:14px;color:var(--sub);margin:12px 0 4px}.sources b{margin-right:12px}
#ledger{border-top:2px solid var(--ink);padding-top:20px}#ledger .note,footer{margin-top:16px}
.scroll{overflow-x:auto}table{width:100%;font-size:14px;border-collapse:collapse;white-space:nowrap;text-align:right}
td,th{padding:9px 6px;border-bottom:1px solid var(--line)}th{color:var(--sub)}
:is(td,th):nth-child(-n+3){text-align:left}
@media screen and (max-width:700px){
  main{margin:0;padding-top:20px}.metrics,.compare{grid-template-columns:1fr;gap:12px}
  .metrics>div+div,.compare section+section{border:0;padding:0}
  .metrics>div{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0 8px}
  .metrics strong{order:1;width:100%}.base{padding:14px}dl{gap:8px 12px;font-size:15px}
}
@media print{
  @page{margin:14mm}
  main{margin:0;padding:0;border:0}body{background:white;font-size:10pt;line-height:1.5}
  h1{font-size:21pt}h2{font-size:15pt}h3{font-size:12pt}h4,.meta,.note,.sources,.stats,footer{font-size:9pt}
  .metrics strong{font-size:16pt}.line,header,.base,article,tr{break-inside:avoid}
  .line{break-after:avoid}article{padding:12px 0}.base{margin:12px 0}
  .scroll{overflow:visible}table{white-space:normal;font-size:8pt}td,th{padding:5px 2px}
  mark{text-decoration:underline}nav,#ledger a{display:none}
}
"""
