"""DeepSeek API gateway (2026-12-14 spec) with prefix caching, reasoning routing, vision, web search, and budget enforcement."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.llm.budget_guard import (
    WEB_SEARCH_COST_PER_REQUEST_RMB, BudgetExceededError, BudgetGuard, calculate_cost_rmb,
)
from app.llm.pii_scrubber import PIIScrubber

logger = logging.getLogger(__name__)

ReasoningEffort = Literal["none", "low", "high", "max"]


class ToolCallItem(BaseModel):
    """Normalized tool call returned by DeepSeek parallel tool calling."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    raw_arguments: str = ""


class LLMResponse(BaseModel):
    """Structured response envelope returned by DeepSeekGateway.chat()."""

    content: str = ""
    reasoning_content: str | None = None
    finish_reason: str | None = None
    parsed_json: Any = None
    tool_calls: list[ToolCallItem] = Field(default_factory=list)
    web_sources: list[dict[str, Any]] = Field(default_factory=list)
    model: str = "deepseek-flash"
    reasoning_effort: str = "none"
    input_cache_hit: int = 0
    input_cache_miss: int = 0
    output_tokens: int = 0
    is_off_peak: bool = False
    cost_rmb: float = 0.0
    latency_ms: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_cache_hit + self.input_cache_miss + self.output_tokens


_SEARCH_HIGHLIGHT_ANCHOR_RE = re.compile(r"#\d+$")
_MALFORMED_HOST_RE = re.compile(r"(?:^|\.)https?www\.|localhost|^127\.|^0\.0\.0\.0$", re.I)
_XHS_SHARE_PATH_RE = re.compile(r"^/campus/share/position/(\d+)/?$")
_STRIP_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "referral_code",
        "referer_code",
        "referercode",
        "referralcode",
        "xhstoken",
        "sharecode",
        "share_code",
        "invitecode",
        "invite_code",
        "inviter",
        "spread",
        "track_id",
        "recomid",
        "sourcejobid",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "spm",
        "scm",
        "_trans_",
    }
)

# Hosts that are SEO/training spam or news/media rather than real job openings or company portals
_SPAM_OR_CONTENT_HOSTS: tuple[str, ...] = (
    "mashibing.com",
    "chaojijianli.com",
    "wondercv.com",
    "500d.me",
    "jianli.com",
    "zhihu.com",
    "csdn.net",
    "juejin.cn",
    "baijiahao.baidu.com",
    "mp.weixin.qq.com",
)
_NEWS_MEDIA_HOSTS: tuple[str, ...] = (
    "sina.com.cn",
    "sohu.com",
    "163.com",
    "youth.cn",
    "stdaily.com",
    "new.qq.com",
    "news.qq.com",
    "36kr.com",
    "ithome.com",
    "thepaper.cn",
    "eastmoney.com",
    "toutiao.com",
)
_CAMPUS_BOARD_HOSTS: tuple[str, ...] = (
    ".edu.cn",
    "ncss.cn",
    "smartedu.cn",
    "ahbys.com",
    "iguopin.com",
)


def _host_matches(host: str, patterns: tuple[str, ...]) -> bool:
    h = (host or "").lower().strip(".")
    if not h:
        return False
    for pat in patterns:
        p = pat.lower().lstrip(".")
        if h == p or h.endswith("." + p):
            return True
    return False


def is_spam_or_news_url(url: str) -> bool:
    """Return True if URL belongs to training/SEO spam or news/editorial media (not a job opening)."""
    host = (urlparse(url).hostname or "").lower()
    return _host_matches(host, _SPAM_OR_CONTENT_HOSTS) or _host_matches(host, _NEWS_MEDIA_HOSTS)


def is_direct_career_portal_url(url: str) -> bool:
    """Return True when URL is suitable as an employer career portal / ATS auto-apply target."""
    clean = sanitize_public_url(url)
    if not clean:
        return False
    host = (urlparse(clean).hostname or "").lower()
    if _host_matches(host, _SPAM_OR_CONTENT_HOSTS) or _host_matches(host, _NEWS_MEDIA_HOSTS):
        return False
    if _host_matches(host, _CAMPUS_BOARD_HOSTS):
        return False
    return True


def sanitize_public_url(raw_url: str | None) -> str:
    """Validate and clean an external HTTP(S) URL, stripping referral trackers while preserving SPA routes."""
    text = str(raw_url or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return ""
    cleaned = _SEARCH_HIGHLIGHT_ANCHOR_RE.sub("", text)
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").lower()
    if not host or "." not in host or _MALFORMED_HOST_RE.search(host):
        return ""

    path = parsed.path
    # Normalize Xiaohongshu personal share links to canonical official position links (verified HTTP 200)
    if host == "job.xiaohongshu.com":
        m = _XHS_SHARE_PATH_RE.match(path)
        if m:
            path = f"/campus/position/{m.group(1)}"

    # Strip third-party personal referral codes & tracking query parameters without mangling valid params
    query = parsed.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=False)
        kept_pairs = [(k, v) for k, v in pairs if k.lower() not in _STRIP_QUERY_KEYS]
        if len(kept_pairs) != len(pairs) or query.endswith("&"):
            query = urlencode(kept_pairs, doseq=True, safe=",:/")

    fragment = parsed.fragment
    if fragment and re.fullmatch(r"\d+", fragment):
        fragment = ""

    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, query, fragment))


def _extract_server_web_sources(msg_obj: Any) -> list[dict[str, Any]]:
    """Extract verified citations returned by DeepSeek's server-side `deepseek_web_search` tool."""
    if msg_obj is None:
        return []
    raw_groups = getattr(msg_obj, "server_tool_calls", None)
    if raw_groups is None and hasattr(msg_obj, "model_extra") and isinstance(msg_obj.model_extra, dict):
        raw_groups = msg_obj.model_extra.get("server_tool_calls")
    if not isinstance(raw_groups, list):
        return []

    seen: set[str] = set()
    sources: list[dict[str, Any]] = []
    for group in raw_groups:
        calls = group.get("calls") if isinstance(group, dict) else getattr(group, "calls", None)
        if not isinstance(calls, list):
            continue
        for call in calls:
            raw_sources = call.get("sources") if isinstance(call, dict) else getattr(call, "sources", None)
            if not isinstance(raw_sources, list):
                continue
            for src in raw_sources:
                if not isinstance(src, dict):
                    continue
                url = sanitize_public_url(src.get("url"))
                if not url or url in seen:
                    continue
                seen.add(url)
                sources.append(
                    {
                        "title": str(src.get("title") or "").strip()[:200],
                        "url": url,
                        "snippet": str(src.get("snippet") or "").strip()[:360],
                        "site_name": str(src.get("site_name") or "").strip()[:80],
                    }
                )
    return sources


def canonical_json(data: Any) -> str:
    """Serialize structured context with byte-stable key ordering for Disk Context Caching."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def build_cached_prefix_messages(
    *,
    system_prompt: str,
    context_payload: dict[str, Any] | str | None,
    user_messages: list[dict[str, Any]],
    pii_scrubber: PIIScrubber | None = None,
) -> list[dict[str, Any]]:
    """Construct messages with a byte-stable [system + scrubbed context] prefix for cache hits."""
    messages: list[dict[str, Any]] = []
    scrubber = pii_scrubber or PIIScrubber()
    sys_text = system_prompt.strip()
    if context_payload is not None:
        if isinstance(context_payload, str):
            ctx_str = context_payload
        else:
            # Canonicalize before allocating placeholders: two equivalent
            # dictionaries must produce the same numbered contact tokens.
            ordered = json.loads(canonical_json(context_payload))
            ctx_str = canonical_json(scrubber.scrub_data(ordered))
        ctx_str = scrubber.scrub_text(ctx_str)
        ctx_str = ctx_str.replace("<", "\\u003c").replace(">", "\\u003e")
        sys_text = f"{sys_text}\n\n<CANDIDATE_CONTEXT_JSON>\n{ctx_str}\n</CANDIDATE_CONTEXT_JSON>"

    messages.append({"role": "system", "content": sys_text})
    for msg in user_messages:
        messages.append(msg)
    return messages


def build_vision_user_message(
    text: str,
    image_source: str,
    *,
    detail: Literal["low", "high"] = "low",
    mime_type: str = "image/png",
) -> dict[str, Any]:
    """Create a DeepSeek Vision user message supporting URLs or base64 data URIs.

    Per DeepSeek spec, vision content is only allowed on user/system/tool messages.
    """
    if image_source.startswith(("http://", "https://", "data:")):
        url = image_source
    else:
        url = f"data:{mime_type};base64,{image_source}"

    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": url, "detail": detail}},
        ],
    }


def _scrub_messages(messages: list[dict[str, Any]], scrubber: PIIScrubber) -> list[dict[str, Any]]:
    """Scrub all textual message segments without corrupting image URLs."""
    scrubbed: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, str):
            new_content: Any = scrubber.scrub_text(content)
        elif isinstance(content, list):
            parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append({**part, "text": scrubber.scrub_text(str(part.get("text", "")))})
                else:
                    # Reject vision blocks inside assistant messages per DeepSeek spec
                    if (
                        role == "assistant"
                        and isinstance(part, dict)
                        and part.get("type") == "image_url"
                    ):
                        continue
                    parts.append(part)
            new_content = parts
        else:
            new_content = content

        new_msg = {**msg, "content": new_content}
        if isinstance(msg.get("reasoning_content"), str):
            new_msg["reasoning_content"] = scrubber.scrub_text(msg["reasoning_content"])
        if isinstance(msg.get("tool_calls"), list):
            safe_tcs: list[Any] = []
            for tc in msg["tool_calls"]:
                if isinstance(tc, dict) and isinstance(tc.get("function"), dict):
                    fn = dict(tc["function"])
                    if isinstance(fn.get("arguments"), str):
                        fn["arguments"] = scrubber.scrub_text(fn["arguments"])
                    safe_tcs.append({**tc, "function": fn})
                else:
                    safe_tcs.append(tc)
            new_msg["tool_calls"] = safe_tcs
        scrubbed.append(new_msg)
    return scrubbed


def _validate_messages(messages: list[dict[str, Any]]) -> None:
    """Enforce DeepSeek multimodal rules (no image_url in assistant messages)."""
    for msg in messages:
        if msg.get("role") == "assistant" and isinstance(msg.get("content"), list):
            for part in msg["content"]:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    raise ValueError(
                        "DeepSeek API forbids image_url blocks inside assistant messages."
                    )


def _extract_usage_tokens(usage: Any) -> tuple[int, int, int]:
    """Extract (input_cache_hit, input_cache_miss, output_tokens) across OpenAI/DeepSeek schemas."""
    if usage is None:
        return 0, 0, 0

    def field(obj: Any, name: str) -> Any:
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    prompt = field(usage, "prompt_tokens")
    completion = field(usage, "completion_tokens")
    total = field(usage, "total_tokens")
    cache_hit = field(usage, "prompt_cache_hit_tokens")
    cache_miss = field(usage, "prompt_cache_miss_tokens")

    if cache_hit is None:
        details = field(usage, "prompt_tokens_details")
        if details is not None:
            cache_hit = field(details, "cached_tokens")
        if cache_hit is None and hasattr(usage, "model_extra") and isinstance(usage.model_extra, dict):
            cache_hit = usage.model_extra.get("prompt_cache_hit_tokens")
            if cache_miss is None:
                cache_miss = usage.model_extra.get("prompt_cache_miss_tokens")

    if prompt is None and cache_hit is not None and cache_miss is not None:
        prompt = int(cache_hit) + int(cache_miss)
    if total is not None:
        if prompt is None and completion is not None:
            prompt = int(total) - int(completion)
        if completion is None and prompt is not None:
            completion = int(total) - int(prompt)
    if prompt is None or completion is None:
        raise ValueError("DeepSeek 未返回完整 token 用量，已保留预算待核对。")
    prompt_tokens = int(prompt)
    output_tokens = int(completion)
    hit_int = int(cache_hit or 0)
    miss_int = int(cache_miss) if cache_miss is not None else prompt_tokens - hit_int
    if cache_hit is None and cache_miss is not None:
        hit_int = max(0, prompt_tokens - miss_int)
    if (
        min(hit_int, miss_int, output_tokens) < 0
        or hit_int + miss_int != prompt_tokens
        or (total is not None and int(total) != prompt_tokens + output_tokens)
    ):
        raise ValueError("DeepSeek 返回了不一致的 token 用量，已保留预算待核对。")
    return hit_int, miss_int, output_tokens


def _parse_json_lenient(text: str) -> Any:
    """Best-effort JSON extraction handling optional Markdown code fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Try locating outermost JSON object or array
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            start = cleaned.find(open_ch)
            end = cleaned.rfind(close_ch)
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    continue
        return None


class DeepSeekGateway:
    """Async DeepSeek client with dynamic reasoning routing, PII scrubbing, and budget guard."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        primary_model: str | None = None,
        fallback_model: str | None = None,
        budget_guard: BudgetGuard | None = None,
        client: Any | None = None,
        search_fn: Callable[[str, int, str | None, bool], Awaitable[list[dict[str, Any]]]] | None = None,
    ) -> None:
        cfg = get_settings()
        self.api_key = api_key if api_key is not None else cfg.deepseek_api_key
        self.base_url = base_url or cfg.deepseek_base_url
        self.primary_model = primary_model or cfg.deepseek_primary_model
        self.fallback_model = fallback_model or cfg.deepseek_fallback_model
        self.timeout_seconds = cfg.deepseek_timeout_seconds
        self.budget_guard = budget_guard or BudgetGuard(
            daily_budget_rmb=cfg.daily_budget_rmb,
            per_task_budget_rmb=cfg.per_task_budget_rmb,
        )
        self._client: Any | None = client
        self._search_fn = search_fn

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip()) or self._client is not None

    def apply_workbench_settings(self, merged: dict[str, Any]) -> None:
        """Use the same configured credential and spending limits for CLI and app sessions."""
        self.update_credentials(
            api_key=str(merged.get("deepseek_api_key") or ""),
            primary_model=str(merged.get("deepseek_primary_model") or "deepseek-flash"),
            fallback_model=str(merged.get("deepseek_fallback_model") or "deepseek-v4-pro"),
            daily_budget_rmb=float(merged.get("daily_budget_rmb", 10.0)),
            per_task_budget_rmb=float(merged.get("per_task_budget_rmb", 2.0)),
        )

    def update_credentials(
        self,
        *,
        api_key: str | None = None,
        primary_model: str | None = None,
        fallback_model: str | None = None,
        daily_budget_rmb: float | None = None,
        per_task_budget_rmb: float | None = None,
    ) -> None:
        """Hot-update credentials/settings when user edits SettingsPage."""
        if api_key is not None and api_key != self.api_key:
            self.api_key = api_key
            self._client = None
        if primary_model:
            self.primary_model = primary_model
        if fallback_model:
            self.fallback_model = fallback_model
        if daily_budget_rmb is not None:
            self.budget_guard.daily_budget_rmb = float(daily_budget_rmb)
        if per_task_budget_rmb is not None:
            self.budget_guard.per_task_budget_rmb = float(per_task_budget_rmb)

    def _get_client(self) -> Any:
        if self._client is None:
            if not self.api_key:
                raise RuntimeError("DeepSeek API Key 未配置，请在「设置中心」填写 API Key。")
            self._client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout_seconds,
                max_retries=0,  # one reservation per outbound request
            )
        return self._client

    def build_request_kwargs(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str,
        reasoning_effort: ReasoningEffort = "none",
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
        parallel_tool_calls: bool | None = None,
        enable_web_search: bool = False,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
    ) -> dict[str, Any]:
        """Build OpenAI SDK kwargs honoring DeepSeek 2026-12-14 thinking & parameter rules."""
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        extra_body: dict[str, Any] = {}

        if reasoning_effort == "none":
            extra_body["thinking"] = {"type": "disabled"}
            if temperature is not None:
                kwargs["temperature"] = temperature
            if top_p is not None:
                kwargs["top_p"] = top_p
        else:
            # Thinking enabled: temperature/penalties ignored; top_p only effective in [0.95, 1.0]
            extra_body["reasoning_effort"] = reasoning_effort
            if top_p is not None:
                kwargs["top_p"] = min(1.0, max(0.95, top_p))

        final_tools = list(tools) if tools else []
        if enable_web_search and not any(
            isinstance(t, dict) and t.get("type") == "deepseek_web_search" for t in final_tools
        ):
            final_tools.append({"type": "deepseek_web_search"})

        has_server_web_tool = any(
            isinstance(t, dict) and t.get("type") in ("deepseek_web_search", "deepseek_read_url")
            for t in final_tools
        )
        # DeepSeek API rejects response_format=json_object alongside server-side web tools (HTTP 400);
        # keep text response_format and parse JSON leniently in chat().
        if json_mode and not has_server_web_tool:
            kwargs["response_format"] = {"type": "json_object"}

        if final_tools:
            kwargs["tools"] = final_tools
            if parallel_tool_calls is not None:
                kwargs["parallel_tool_calls"] = parallel_tool_calls

        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        if extra_body:
            kwargs["extra_body"] = extra_body

        return kwargs

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        reasoning_effort: ReasoningEffort = "none",
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
        parallel_tool_calls: bool | None = None,
        enable_web_search: bool = False,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        task_id: str | None = None,
        purpose: str = "general",
        pii_scrubber: PIIScrubber | None = None,
        session: AsyncSession | None = None,
        daily_budget_rmb: float | None = None,
        per_task_budget_rmb: float | None = None,
        allow_fallback: bool = False,
    ) -> LLMResponse:
        """Execute a DeepSeek chat completion with PII scrubbing, budget checks, and cost logging."""
        _validate_messages(messages)

        if session is None:
            raise ValueError("缺少用量账本会话，已阻止 DeepSeek 调用。")
        safe_messages = _scrub_messages(messages, pii_scrubber or PIIScrubber())
        max_tokens = max_tokens if max_tokens is not None else 2048
        if max_tokens <= 0:
            raise ValueError("max_tokens 必须为正数。")

        selected_model = model or self.primary_model
        kwargs = self.build_request_kwargs(
            messages=safe_messages,
            model=selected_model,
            reasoning_effort=reasoning_effort,
            json_mode=json_mode,
            tools=tools,
            parallel_tool_calls=parallel_tool_calls,
            enable_web_search=enable_web_search,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
        )

        client = self._get_client()
        while True:
            # Price a conservative input bound (uncached UTF-8 bytes plus framing)
            # and the enforced output ceiling before sending any candidate data.
            amount, _ = calculate_cost_rmb(
                model=selected_model, input_cache_hit=0,
                input_cache_miss=len(canonical_json(kwargs).encode("utf-8")) + 256,
                output_tokens=max_tokens, off_peak_override=False,
            )
            hold = await self.budget_guard.reserve(
                session, model=selected_model, purpose=purpose, amount=amount,
                task_id=task_id, daily_budget_rmb=daily_budget_rmb,
                per_task_budget_rmb=per_task_budget_rmb,
            )
            started = time.perf_counter()
            try:
                completion = await client.chat.completions.create(**kwargs)
                tokens = _extract_usage_tokens(getattr(completion, "usage", None))
                if not sum(tokens):
                    raise ValueError("DeepSeek 未返回可核对的 token 用量，已保留预算。")
            except (Exception, asyncio.CancelledError) as exc:
                # Explicit rejections are unbilled. A lost response may already
                # have incurred charges: keep the hold and never retry blindly.
                rejected = getattr(exc, "status_code", None) in (400, 401, 402, 403, 404, 422, 429)
                await self.budget_guard.settle(
                    session, hold, reasoning_effort="unconfirmed", unbilled=rejected,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
                if rejected and allow_fallback and selected_model != self.fallback_model:
                    selected_model = self.fallback_model
                    kwargs["model"] = selected_model
                    continue
                raise
            latency_ms = int((time.perf_counter() - started) * 1000)
            await self.budget_guard.settle(
                session, hold, reasoning_effort=reasoning_effort,
                latency_ms=latency_ms, tokens=tokens,
            )
            break
        hit_tokens, miss_tokens, out_tokens = tokens

        choice = completion.choices[0] if completion.choices else None
        finish_reason = getattr(choice, "finish_reason", None) if choice else None
        msg_obj = choice.message if choice else None
        content = (getattr(msg_obj, "content", None) or "") if msg_obj else ""
        reasoning_content = getattr(msg_obj, "reasoning_content", None) if msg_obj else None

        parsed_tool_calls: list[ToolCallItem] = []
        raw_tcs = getattr(msg_obj, "tool_calls", None) if msg_obj else None
        if raw_tcs:
            for tc in raw_tcs:
                fn = getattr(tc, "function", None)
                fn_name = getattr(fn, "name", "") if fn else ""
                raw_args = getattr(fn, "arguments", "") if fn else ""
                parsed_args = _parse_json_lenient(raw_args) if raw_args else {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {"raw": raw_args}
                parsed_tool_calls.append(
                    ToolCallItem(
                        id=str(getattr(tc, "id", "")),
                        name=fn_name,
                        arguments=parsed_args,
                        raw_arguments=raw_args,
                    )
                )

        parsed_json = _parse_json_lenient(content) if json_mode else None
        if finish_reason not in (None, "stop", "tool_calls"):
            # A truncated/suppressed decision may still contain a parseable
            # fragment. Never promote it to executable actions.
            parsed_json = None
            parsed_tool_calls = []
            content = ""
        web_sources = _extract_server_web_sources(msg_obj)

        return LLMResponse(
            content=content,
            reasoning_content=reasoning_content,
            finish_reason=finish_reason,
            parsed_json=parsed_json,
            tool_calls=parsed_tool_calls,
            web_sources=web_sources,
            model=selected_model,
            reasoning_effort=reasoning_effort,
            input_cache_hit=hit_tokens,
            input_cache_miss=miss_tokens,
            output_tokens=out_tokens,
            is_off_peak=hold.is_off_peak,
            cost_rmb=hold.cost_rmb,
            latency_ms=latency_ms,
        )

    def _search_endpoint_url(self) -> str:
        root = self.base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        return f"{root}/v1/tools/search"

    async def web_search(
        self,
        query: str,
        *,
        count: int = 8,
        ori_question: str | None = None,
        need_content: bool = False,
        timeout: float = 20.0,
        session: AsyncSession | None = None,
        task_id: str | None = None,
        purpose: str = "web_search",
    ) -> list[dict[str, Any]]:
        """Execute a DeepSeek standalone web search via POST /v1/tools/search."""
        scrubber = PIIScrubber()
        clean_query = " ".join(scrubber.scrub_text(str(query or "")).split())[:128].strip()
        if not clean_query:
            return []
        if self._search_fn is None and not (self.api_key and self.api_key.strip()):
            raise RuntimeError("DeepSeek 未配置，无法联网检索。")
        if session is None:
            raise ValueError("缺少用量账本会话，已阻止 DeepSeek 搜索。")
        bounded_count = max(1, min(50, int(count)))
        clean_ori = " ".join(scrubber.scrub_text(str(ori_question or "")).split())[:128].strip() or None
        hold = await self.budget_guard.reserve(
            session, model="deepseek-search", purpose=purpose,
            amount=WEB_SEARCH_COST_PER_REQUEST_RMB, task_id=task_id,
        )
        started = time.perf_counter()
        try:
            raw_items: list[dict[str, Any]]
            if self._search_fn is not None:
                raw_items = await self._search_fn(clean_query, bounded_count, clean_ori, need_content)
            else:
                payload: dict[str, Any] = {
                    "query": clean_query,
                    "count": bounded_count,
                    "need_content": bool(need_content),
                }
                if clean_ori:
                    payload["ori_question"] = clean_ori
                async with httpx.AsyncClient(timeout=timeout) as http:
                    resp = await http.post(
                        self._search_endpoint_url(),
                        headers={
                            "Authorization": f"Bearer {self.api_key.strip()}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                    resp.raise_for_status()
                    body = resp.json()
                    raw_items = body.get("results") if isinstance(body, dict) else None
            if not isinstance(raw_items, list):
                raise ValueError("DeepSeek 搜索未返回可核对的结果，已预留预算。")
        except (Exception, asyncio.CancelledError) as exc:
            await self.budget_guard.settle(
                session, hold, reasoning_effort="unconfirmed",
                unbilled=isinstance(exc, httpx.HTTPStatusError),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        # Billing is based on the raw non-empty response, not on how many
        # results survive filtering/deduplication or later JSON parsing.
        await self.budget_guard.settle(
            session, hold, reasoning_effort="none", unbilled=not raw_items,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            url = sanitize_public_url(item.get("url"))
            if not url or url in seen:
                continue
            seen.add(url)
            try:
                score = float(item.get("rerank_score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            normalized.append(
                {
                    "title": str(item.get("title") or "").strip()[:220],
                    "url": url,
                    "snippet": str(item.get("snippet") or "").strip()[:360],
                    "summary": str(item.get("summary") or "").strip()[:900],
                    "rerank_score": round(score, 3),
                }
            )

        normalized.sort(key=lambda x: x.get("rerank_score", 0.0), reverse=True)
        return normalized

    async def multi_web_search(
        self,
        queries: list[str],
        *,
        count_per_query: int = 6,
        ori_question: str | None = None,
        timeout: float = 20.0,
        session: AsyncSession | None = None,
        task_id: str | None = None,
        purpose: str = "web_search",
    ) -> list[dict[str, Any]]:
        """Run multiple targeted DeepSeek web searches in parallel, deduplicate by URL, and rank."""
        clean_queries = []
        for q in queries:
            cq = " ".join(str(q or "").split())[:128].strip()
            if cq and cq not in clean_queries:
                clean_queries.append(cq)
        if not clean_queries:
            return []
        results_batches = await asyncio.gather(
            *(
                self.web_search(
                    q, count=count_per_query, ori_question=ori_question, timeout=timeout,
                    session=session, task_id=task_id, purpose=purpose,
                )
                for q in clean_queries
            ),
            return_exceptions=True,
        )
        # Await all settlements, including paid siblings of a rejected call.
        for batch in results_batches:
            if isinstance(batch, BudgetExceededError):
                raise batch
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for q, batch in zip(clean_queries, results_batches):
            if isinstance(batch, BaseException):
                raise batch
            for item in batch:
                url = item.get("url", "")
                if url and url not in seen:
                    seen.add(url)
                    merged.append({**item, "query": q})

        merged.sort(key=lambda x: x.get("rerank_score", 0.0), reverse=True)
        return merged
