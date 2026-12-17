"""Hybrid progress pipeline normalization, per-company template cache, and strict sandbox HTML widget validator."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Application, ProgressTemplate
from app.llm.deepseek_gateway import DeepSeekGateway

logger = logging.getLogger(__name__)

MAX_WIDGET_HTML_BYTES = 65_536

STANDARD_STAGE_ORDER: list[tuple[str, str]] = [
    ("applied", "已投递"),
    ("viewed", "已查看"),
    ("screening", "简历初筛"),
    ("written_test", "笔试/测评"),
    ("interview_1", "业务一面"),
    ("interview_2", "业务二面"),
    ("hr_interview", "HR 面试"),
    ("offer", "Offer / OC"),
]

STAGE_LABEL_MAP: dict[str, str] = {
    **dict(STANDARD_STAGE_ORDER),
    "rejected": "流程结束",
}

_FORBIDDEN_WIDGET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("external_url_attr", re.compile(r"""(?:src|href|action)\s*=\s*["']\s*(?:https?:|//)""", re.I)),
    ("external_css_url", re.compile(r"""url\(\s*["']?\s*(?:https?:|//)""", re.I)),
    ("fetch_api", re.compile(r"\bfetch\s*\(", re.I)),
    ("xhr_api", re.compile(r"\bXMLHttpRequest\b", re.I)),
    ("websocket_api", re.compile(r"\bWebSocket\b", re.I)),
    ("eventsource_api", re.compile(r"\bEventSource\b", re.I)),
    ("send_beacon", re.compile(r"\bsendBeacon\s*\(", re.I)),
    ("dynamic_import", re.compile(r"\bimport\s*\(", re.I)),
    ("eval_call", re.compile(r"\beval\s*\(", re.I)),
    ("function_ctor", re.compile(r"\b(?:new\s+)?Function\s*\(")),
    ("cookie_access", re.compile(r"\bdocument\.cookie\b", re.I)),
    ("window_open", re.compile(r"\bwindow\.open\s*\(", re.I)),
    ("frame_navigation", re.compile(r"\b(?:top|parent)\.location\b", re.I)),
    ("nested_iframe", re.compile(r"<\s*(?:iframe|object|embed|applet)\b", re.I)),
    ("meta_refresh", re.compile(r"""<\s*meta[^>]+http-equiv\s*=\s*["']?refresh""", re.I)),
    ("form_submit", re.compile(r"<\s*form\b", re.I)),
]


def normalize_stage(raw_label: str) -> str:
    """Normalize arbitrary Chinese/English career portal stage labels to canonical enum."""
    text = (raw_label or "").strip().lower()
    if any(k in text for k in ("拒绝", "淘汰", "不合适", "感谢信", "已终止", "未通过", "reject", "declined")):
        return "rejected"
    if any(k in text for k in ("offer", "录用", "意向", "oc", "发offer")):
        return "offer"
    if any(k in text for k in ("hr面", "hr 面试", "终面", "综合面", "谈薪", "hrbp")):
        return "hr_interview"
    if any(k in text for k in ("二面", "复试", "2面", "三面", "交叉面", "总监面", "second")):
        return "interview_2"
    if any(k in text for k in ("一面", "初面", "1面", "技术面", "面试", "约面", "interview")):
        return "interview_1"
    if any(k in text for k in ("笔试", "测评", "机考", "在线测试", "coding test", "assessment")):
        return "written_test"
    if any(k in text for k in ("初筛", "筛选", "评估中", "简历评估", "review", "screening")):
        return "screening"
    if any(k in text for k in ("已查看", "已读", "viewed")):
        return "viewed"
    return "applied"


def build_standard_progress_data(
    *,
    stage_normalized: str,
    stage_raw_label: str,
    note: str = "",
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Construct standard linear timeline JSON for StandardPipeline.tsx."""
    now_str = updated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    stage_keys = [k for k, _ in STANDARD_STAGE_ORDER]
    is_rejected = stage_normalized == "rejected"
    current_idx = stage_keys.index(stage_normalized) if stage_normalized in stage_keys else 2

    stages: list[dict[str, Any]] = []
    for idx, (key, label) in enumerate(STANDARD_STAGE_ORDER):
        if is_rejected:
            status = "completed" if idx < 2 else ("rejected" if idx == 2 else "pending")
        elif idx < current_idx:
            status = "completed"
        elif idx == current_idx:
            status = "completed" if stage_normalized == "offer" else "current"
        else:
            status = "pending"
        stages.append(
            {
                "key": key,
                "label": label,
                "status": status,
                "timestamp": now_str if status in ("completed", "current", "rejected") else "",
                "detail": stage_raw_label if (idx == current_idx or status == "rejected") else "",
            }
        )

    return {
        "is_complex_layout": False,
        "current_stage": stage_normalized,
        "stage_normalized": stage_normalized,
        "stage_label": STAGE_LABEL_MAP.get(stage_normalized, stage_raw_label),
        "stage_raw_label": stage_raw_label,
        "summary": note or f"当前进度：{stage_raw_label}",
        "steps": stages,
        "stages": stages,
        "updated_at": now_str,
    }


def strip_code_fences(raw_html: str) -> str:
    """Remove accidental markdown fences around LLM-generated HTML."""
    text = (raw_html or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def validate_and_sanitize_widget_html(raw_html: str) -> tuple[bool, str, list[str]]:
    """Strictly validate self-contained sandbox iframe widget HTML.

    Enforces zero external requests, zero dynamic eval/breakout primitives, size cap,
    and presence of the postMessage RENDER_PROGRESS protocol handler.
    """
    cleaned = strip_code_fences(raw_html)
    violations: list[str] = []

    if not cleaned:
        return False, "", ["empty_html"]

    if len(cleaned.encode("utf-8")) > MAX_WIDGET_HTML_BYTES:
        violations.append("exceeds_max_size_64kb")

    lower = cleaned.lower()
    if "<html" not in lower and "<!doctype html" not in lower:
        violations.append("missing_html_document_root")

    if "addeventlistener" not in lower or "message" not in lower:
        violations.append("missing_postmessage_listener")

    if "render_progress" not in lower:
        violations.append("missing_render_progress_handler")

    for rule_name, pattern in _FORBIDDEN_WIDGET_PATTERNS:
        if pattern.search(cleaned):
            violations.append(f"forbidden:{rule_name}")

    return len(violations) == 0, cleaned, violations


def build_multi_track_sandbox_widget_html(company_name: str, accent_color: str = "#818cf8") -> str:
    """Build a polished, self-contained HTML/CSS/SVG/JS multi-track sandbox widget.

    Theme-aware: responds to `payload.theme` ("dark" | "light", default "dark") inside
    `RENDER_PROGRESS` messages so it blends seamlessly into both Obsidian Dark (`#0A0B0E`)
    and Warm Ivory Light (`#FFFFFF`) canvases.
    """
    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{company_name} 动态进度视图</title>
<style>
  :root, :root[data-theme="dark"] {{
    --accent: {accent_color};
    --accent-soft: rgba(129, 140, 248, 0.14);
    --bg: #111318;
    --surface: #161922;
    --header-bg: rgba(255, 255, 255, 0.03);
    --border: rgba(255, 255, 255, 0.08);
    --text: #f3f4f6;
    --muted: #8b929e;
    --node-bg: #0a0b0e;
    --ok: #34d399;
    --ok-soft: rgba(52, 211, 153, 0.14);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.14);
    --err: #f87171;
    --err-soft: rgba(248, 113, 113, 0.14);
  }}
  :root[data-theme="light"] {{
    --accent: #4f46e5;
    --accent-soft: rgba(79, 70, 229, 0.08);
    --bg: #ffffff;
    --surface: #fafaf9;
    --header-bg: #fafaf9;
    --border: #e7e5e4;
    --text: #18181b;
    --muted: #63636b;
    --node-bg: #ffffff;
    --ok: #047857;
    --ok-soft: #ecfdf5;
    --warn: #b45309;
    --warn-soft: #fffbeb;
    --err: #dc2626;
    --err-soft: #fef2f2;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
    background: transparent;
    color: var(--text);
    font-size: 13px;
    line-height: 1.5;
    padding: 4px 2px 8px;
  }}
  .wrap {{
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .header-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    background: var(--header-bg);
    border: 1px solid var(--border);
    border-radius: 10px;
  }}
  .brand-pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-weight: 600;
    color: var(--text);
    font-size: 12px;
  }}
  .dot {{
    width: 7px;
    height: 7px;
    border-radius: 999px;
    background: var(--accent);
  }}
  .meta-note {{
    font-size: 12px;
    color: var(--muted);
  }}
  .tracks {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 10px;
  }}
  .track-card {{
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px;
  }}
  .track-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 10px;
  }}
  .track-title {{
    font-weight: 600;
    font-size: 13px;
    color: var(--text);
  }}
  .track-sub {{
    font-size: 12px;
    color: var(--muted);
    margin-top: 2px;
  }}
  .badge {{
    font-size: 12px;
    font-weight: 500;
    padding: 2px 8px;
    border-radius: 999px;
    white-space: nowrap;
    border: 1px solid transparent;
  }}
  .badge-current {{ background: var(--accent-soft); color: var(--accent); }}
  .badge-completed {{ background: var(--ok-soft); color: var(--ok); }}
  .badge-pending {{ background: var(--surface); color: var(--muted); border-color: var(--border); }}
  .badge-warning {{ background: var(--warn-soft); color: var(--warn); }}
  .badge-rejected {{ background: var(--err-soft); color: var(--err); }}
  .steps {{
    display: flex;
    align-items: flex-start;
    gap: 4px;
    overflow-x: auto;
    padding-bottom: 2px;
  }}
  .step {{
    flex: 1;
    min-width: 56px;
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    position: relative;
  }}
  .node {{
    width: 22px;
    height: 22px;
    border-radius: 999px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 11px;
    font-weight: 600;
    border: 1.5px solid var(--border);
    background: var(--node-bg);
    color: var(--muted);
    z-index: 1;
  }}
  .step.completed .node {{ background: var(--ok); border-color: var(--ok); color: #0a0b0e; }}
  .step.current .node {{ background: var(--accent); border-color: var(--accent); color: #ffffff; box-shadow: 0 0 0 3px var(--accent-soft); }}
  .step.rejected .node {{ background: var(--err); border-color: var(--err); color: #ffffff; }}
  .step-label {{
    margin-top: 5px;
    font-size: 12px;
    color: var(--text);
    font-weight: 500;
  }}
  .step.pending .step-label {{ color: var(--muted); font-weight: 400; }}
  .step-time {{
    font-size: 12px;
    color: var(--muted);
    margin-top: 1px;
  }}
  .metrics {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
    padding-top: 8px;
    border-top: 1px solid var(--border);
  }}
  .chip {{
    font-size: 12px;
    padding: 2px 8px;
    border-radius: 6px;
    background: var(--surface);
    color: var(--muted);
    border: 1px solid var(--border);
  }}
</style>
</head>
<body>
<div id="root" class="wrap">
  <div class="header-row">
    <span class="brand-pill"><span class="dot"></span>{company_name}</span>
    <span class="meta-note">加载中...</span>
  </div>
</div>
<script>
(function() {{
  function esc(v) {{
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }}

  var lastPostedHeight = 0;

  function applyTheme(theme) {{
    var t = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
  }}

  function postHeight() {{
    var root = document.getElementById('root');
    var contentHeight = root ? root.getBoundingClientRect().height : 120;
    var h = Math.max(Math.ceil(contentHeight) + 12, 110);
    if (h === lastPostedHeight) return;
    lastPostedHeight = h;
    window.parent.postMessage({{ type: 'WIDGET_HEIGHT', height: h }}, '*');
  }}

  function badgeClass(status) {{
    if (status === 'completed' || status === 'offer') return 'badge-completed';
    if (status === 'rejected') return 'badge-rejected';
    if (status === 'warning' || status === 'action_needed') return 'badge-warning';
    if (status === 'pending') return 'badge-pending';
    return 'badge-current';
  }}

  function render(payload) {{
    var root = document.getElementById('root');
    if (!root || !payload) return;

    if (payload.theme) {{
      applyTheme(payload.theme);
    }}

    var company = payload.company_name || '{company_name}';
    var layoutLabel = payload.layout_label || '多轨专属进度视图';
    var summary = payload.summary || '';
    var tracks = Array.isArray(payload.tracks) && payload.tracks.length > 0
      ? payload.tracks
      : [{{
          title: payload.job_title || '主投志愿',
          subtitle: payload.stage_raw_label || '',
          status: payload.stage_normalized === 'rejected' ? 'rejected' : 'current',
          badge: payload.stage_raw_label || '进行中',
          steps: Array.isArray(payload.stages) ? payload.stages : [],
          chips: []
        }}];

    var html = '<div class="header-row">'
      + '<span class="brand-pill"><span class="dot"></span>' + esc(company) + ' · ' + esc(layoutLabel) + '</span>'
      + '<span class="meta-note">' + esc(summary || payload.updated_at || '') + '</span>'
      + '</div><div class="tracks">';

    tracks.forEach(function(track) {{
      html += '<div class="track-card">'
        + '<div class="track-head"><div>'
        + '<div class="track-title">' + esc(track.title || track.name || '志愿轨道') + '</div>'
        + (track.subtitle ? '<div class="track-sub">' + esc(track.subtitle) + '</div>' : '')
        + '</div>'
        + '<span class="badge ' + badgeClass(track.status) + '">' + esc(track.badge || track.status || '进行中') + '</span>'
        + '</div><div class="steps">';

      var steps = Array.isArray(track.steps) ? track.steps : [];
      steps.forEach(function(st, idx) {{
        var stClass = st.status || 'pending';
        var icon = stClass === 'completed' ? '✓' : (stClass === 'rejected' ? '×' : String(idx + 1));
        html += '<div class="step ' + esc(stClass) + '">'
          + '<div class="node">' + icon + '</div>'
          + '<div class="step-label">' + esc(st.label || st.key || '') + '</div>'
          + (st.timestamp ? '<div class="step-time">' + esc(st.timestamp) + '</div>' : '')
          + '</div>';
      }});
      html += '</div>';

      if (Array.isArray(track.chips) && track.chips.length > 0) {{
        html += '<div class="metrics">';
        track.chips.forEach(function(c) {{
          html += '<span class="chip">' + esc(c) + '</span>';
        }});
        html += '</div>';
      }}
      html += '</div>';
    }});

    html += '</div>';
    root.innerHTML = html;
    requestAnimationFrame(postHeight);
  }}

  window.addEventListener('message', function(event) {{
    var msg = event && event.data;
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'RENDER_PROGRESS') {{
      render(msg.payload);
    }} else if (msg.type === 'SET_THEME' && msg.theme) {{
      applyTheme(msg.theme);
    }}
  }});

  window.addEventListener('resize', postHeight);
  window.parent.postMessage({{ type: 'WIDGET_READY' }}, '*');
  postHeight();
}})();
</script>
</body>
</html>
"""


async def generate_or_get_progress_template(
    session: AsyncSession,
    *,
    company_domain: str,
    company_name: str,
    progress_data: dict[str, Any],
    gateway: DeepSeekGateway | None = None,
    force_regenerate: bool = False,
) -> ProgressTemplate:
    """Implement Hybrid + Per-Company Cached Sandbox Progress Bar Protocol.

    - Standard linear pipelines (`is_complex_layout=False` and not forced) use `schema` mode (0 LLM cost).
    - Complex layouts check `progress_templates` by `company_domain`; cache hits cost 0 LLM tokens.
    - Cache misses or explicit `force_regenerate` call DeepSeek (`reasoning_effort='high'`),
      validate strictly with `validate_and_sanitize_widget_html`, and cache the verified HTML.
    """
    domain = (company_domain or "unknown.portal").strip().lower()
    existing = await session.get(ProgressTemplate, domain)
    is_complex = bool(progress_data.get("is_complex_layout", False))

    if not is_complex and not force_regenerate:
        if existing is None:
            existing = ProgressTemplate(
                company_domain=domain,
                company_name=company_name,
                render_mode="schema",
                widget_html=None,
                data_schema_json=json.dumps({"mode": "standard_pipeline"}, ensure_ascii=False),
                version=1,
            )
            session.add(existing)
            await session.commit()
            await session.refresh(existing)
        return existing

    # Cache hit: reuse existing validated sandbox widget (0 tokens)
    if (
        existing is not None
        and existing.render_mode == "sandbox_html"
        and existing.widget_html
        and not force_regenerate
    ):
        return existing

    widget_html: str | None = None
    if gateway and gateway.is_configured:
        try:
            resp = await gateway.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是前端沙箱可视化组件生成专家。请输出一份完全自包含的单文件 HTML5（内联 CSS + SVG + 原生 JS），"
                            "用于在 `<iframe sandbox='allow-scripts'>` 中渲染企业专属招聘进度组件。\n"
                            "硬性安全规则：\n"
                            "1. 严禁任何外链 URL（禁止 http://、https://、// 外部脚本/字体/图片/样式）；\n"
                            "2. 严禁 fetch、XMLHttpRequest、WebSocket、eval、new Function、document.cookie、window.open、iframe；\n"
                            "3. 必须监听 `window.addEventListener('message', ...)`，收到 `{type:'RENDER_PROGRESS', payload}` 后渲染，"
                            "并读取 `payload.theme`（`\"dark\"` 或 `\"light\"`，默认 `\"dark\"`）动态适配暗色（`#0A0B0E`/`#111318` 背景、`rgba(255,255,255,0.08)` 细边框、`#F3F4F6` 主文字）与浅色（`#FFFFFF`/`#FAFAF9` 背景、`#E7E5E4` 细边框、`#18181B` 主文字）双主题；"
                            "渲染后测量内容容器（如 `#root` 的 `getBoundingClientRect().height` + padding，严禁使用 `documentElement.scrollHeight` 以防循环增高），"
                            "仅当高度发生变化时调用 `window.parent.postMessage({type:'WIDGET_HEIGHT', height: h}, '*')`；\n"
                            "4. 风格：极简克制的 Linear × Claude 质感，高对比度清晰排版，禁止霓虹/花哨阴影。\n"
                            "只输出完整 HTML 代码，不要解释。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"企业：{company_name} ({domain})\n"
                            f"数据结构示例：{json.dumps(progress_data, ensure_ascii=False)[:4000]}"
                        ),
                    },
                ],
                reasoning_effort="high",
                purpose="widget_generation",
                task_id=f"progress:{domain}",
                session=session,
            )
            is_valid, cleaned, violations = validate_and_sanitize_widget_html(resp.content)
            if is_valid:
                widget_html = cleaned
            else:
                logger.warning("LLM widget HTML rejected by sanitizer (%s): %s", domain, violations)
        except Exception as exc:
            logger.warning("LLM widget generation failed for %s: %s", domain, exc)

    if widget_html is None:
        # Built-in validated multi-track sandbox widget fallback so complex companies always render richly
        accent = "#2563eb" if "bytedance" in domain else ("#7c3aed" if "mihoyo" in domain else "#0f766e")
        widget_html = build_multi_track_sandbox_widget_html(company_name, accent_color=accent)
        ok, widget_html, _ = validate_and_sanitize_widget_html(widget_html)
        if not ok:
            widget_html = None

    render_mode = "sandbox_html" if widget_html else "schema"
    schema_json = json.dumps(
        {"company_domain": domain, "keys": list(progress_data.keys())},
        ensure_ascii=False,
    )

    if existing is None:
        tpl = ProgressTemplate(
            company_domain=domain,
            company_name=company_name,
            render_mode=render_mode,
            widget_html=widget_html,
            data_schema_json=schema_json,
            version=1,
        )
        session.add(tpl)
    else:
        existing.company_name = company_name
        existing.render_mode = render_mode
        existing.widget_html = widget_html
        existing.data_schema_json = schema_json
        existing.version = (existing.version or 1) + 1
        tpl = existing

    await session.commit()
    await session.refresh(tpl)
    return tpl


async def serialize_application_with_template(
    session: AsyncSession,
    app_row: Application,
    templates_map: dict[str, ProgressTemplate] | None = None,
) -> dict[str, Any]:
    """Serialize Application joined with its cached ProgressTemplate."""
    try:
        progress_data = json.loads(app_row.progress_data_json or "{}")
    except json.JSONDecodeError:
        progress_data = {}

    if not progress_data:
        progress_data = build_standard_progress_data(
            stage_normalized=app_row.stage_normalized,
            stage_raw_label=app_row.stage_raw_label,
        )

    domain = (app_row.company_domain or "").lower()
    tpl = templates_map.get(domain) if templates_map is not None else await session.get(ProgressTemplate, domain)
    render_mode = tpl.render_mode if (tpl and tpl.widget_html) else "schema"
    template_dict: dict[str, Any] | None = None
    if tpl is not None:
        try:
            schema_parsed = json.loads(tpl.data_schema_json or "null")
        except json.JSONDecodeError:
            schema_parsed = None
        template_dict = {
            "company_domain": tpl.company_domain,
            "company_name": tpl.company_name,
            "render_mode": render_mode,
            "widget_html": tpl.widget_html if render_mode == "sandbox_html" else None,
            "data_schema_json": schema_parsed,
            "version": tpl.version,
            "updated_at": tpl.updated_at.isoformat() if tpl.updated_at else None,
        }

    legacy = app_row.channel == "boss" and not app_row.account_key
    return {
        "id": app_row.id,
        "job_lead_id": app_row.job_lead_id,
        "channel": app_row.channel,
        "company_name": app_row.company_name,
        "company_domain": app_row.company_domain,
        "industry": app_row.industry,
        "job_title": app_row.job_title,
        "city": app_row.city,
        "salary_range": app_row.salary_range,
        "portal_url": app_row.portal_url,
        "progress_url": app_row.progress_url,
        "resume_id": app_row.resume_id,
        "stage_normalized": app_row.stage_normalized,
        "stage_label": "历史记录 · 发送未核实" if legacy else (
            app_row.stage_raw_label if app_row.channel == "boss" and app_row.stage_normalized == "applied"
            else STAGE_LABEL_MAP.get(app_row.stage_normalized, app_row.stage_raw_label)
        ),
        "stage_raw_label": "历史记录 · 发送未核实" if legacy else app_row.stage_raw_label,
        "progress_data": progress_data,
        "render_mode": render_mode,
        "widget_html": tpl.widget_html if render_mode == "sandbox_html" and tpl else None,
        "template_version": tpl.version if tpl else 0,
        "progress_template": template_dict,
        "last_dom_hash": app_row.last_dom_hash,
        "needs_submit_confirm": app_row.needs_submit_confirm,
        "applied_at": app_row.applied_at.isoformat() if app_row.applied_at else None,
        "last_scanned_at": app_row.last_scanned_at.isoformat() if app_row.last_scanned_at else None,
        "updated_at": app_row.updated_at.isoformat() if app_row.updated_at else None,
    }


async def load_templates_map(session: AsyncSession) -> dict[str, ProgressTemplate]:
    rows = (await session.execute(select(ProgressTemplate))).scalars().all()
    return {row.company_domain.lower(): row for row in rows}
