"""Single-call, strict tool dispatch shared by BOSS outreach and browser-free replay."""
from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from openai import APIConnectionError, APIResponseValidationError, APIStatusError, APITimeoutError
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.llm.budget_guard import BudgetExceededError


class InvalidDecision(Exception):
    pass


class InvalidToolOutput(InvalidDecision):
    """A response arrived, but it cannot authorize any action."""


_STEPS = {
    "boss_cu_prepare_opening": "预写底稿",
    "boss_cu_search_jobs": "选择搜索方向",
    "boss_cu_read_details": "确认岗位列表",
    "boss_cu_decide_job": "评估岗位",
    "boss_cu_match": "匹配岗位",
    "boss_cu_rewrite": "修正文案",
}


def _gateway_issue(exc: Exception) -> str:
    """Only expose known categories, never request text or provider error bodies."""
    if isinstance(exc, (APITimeoutError, httpx.TimeoutException, TimeoutError)):
        return "DeepSeek 请求超时，请稍后恢复"
    if isinstance(exc, (APIConnectionError, httpx.TransportError, ConnectionError)):
        return "无法连接 DeepSeek，请检查网络或代理后恢复"
    if isinstance(exc, (APIStatusError, httpx.HTTPStatusError)):
        code = exc.response.status_code
        hint = {
            401: "身份验证失败，请检查 API 密钥",
            402: "计费受限，请检查账户余额",
            403: "访问被拒绝，请检查账号权限",
            404: "接口或模型不存在，请检查配置",
            408: "请求超时，请稍后恢复",
            429: "请求被限流，请稍后恢复",
            504: "网关超时，请稍后恢复",
        }.get(code, "服务异常，请稍后恢复" if code >= 500 else "请求被拒绝，请检查模型和参数")
        return f"DeepSeek HTTP {code}：{hint}"
    if isinstance(exc, APIResponseValidationError):
        return "DeepSeek 响应格式异常，请稍后恢复"
    if isinstance(exc, SQLAlchemyError):
        return "本地费用账本读写失败，请核对流水"
    message = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
    if isinstance(exc, ValueError):
        if message.startswith("DeepSeek ") and "token 用量" in message:
            return "DeepSeek 用量无法核对，已保留预算，请查看费用流水"
        if "用量账本" in message or "计价规则" in message:
            return "本地计费配置异常，请检查用量账本及模型计价"
    if isinstance(exc, RuntimeError) and message.startswith("DeepSeek API Key 未配置"):
        return "请先在设置中配置 DeepSeek API 密钥"
    return "DeepSeek 暂不可用，无法确定原因，请检查连接和费用流水"


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InvalidToolOutput("模型参数包含重复字段，无法确认操作")
    return fields


class BossTools:
    def __init__(self, gateway: Any, session: Any, task_id: str | None,
                 check: Callable[[], Awaitable[None]], safe: Callable[[str], str]):
        self.gateway, self.session, self.task_id = gateway, session, task_id
        self.check, self.safe = check, safe
        self.cost = 0.0

    async def call(self, prefix: list[dict[str, str]], observation: dict[str, Any],
                   definitions: dict[str, tuple[type[BaseModel], str]], purpose: str) -> BaseModel:
        await self.check()
        tools = [{"type": "function", "function": {
            "name": name, "description": desc, "parameters": schema.model_json_schema(),
        }} for name, (schema, desc) in definitions.items()]
        # Scope only this request's schema, never the shared model or another campaign.
        for tool in tools:
            fn = tool["function"]
            if fn["name"] == "search_jobs" and observation.get("allowed_cities"):
                fn["parameters"]["properties"]["city"]["enum"] = observation["allowed_cities"]
        content = self.safe(json.dumps(observation, ensure_ascii=False))
        try:
            response = await self.gateway.chat(
                [*prefix, {"role": "user", "content": content}],
                tools=tools, parallel_tool_calls=False, reasoning_effort="none",
                model="deepseek-flash", max_tokens=1000, allow_fallback=False,
                session=self.session, task_id=self.task_id, purpose=purpose,
            )
        except BudgetExceededError:
            raise
        except Exception as exc:
            step = _STEPS.get(purpose, "模型调用")
            raise InvalidDecision(f"{step}时已停止：{_gateway_issue(exc)}。未用本地规则代投。") from None
        cost = getattr(response, "cost_rmb", 0.0)
        if isinstance(cost, (int, float)) and math.isfinite(cost) and cost >= 0:
            self.cost += cost
        calls = getattr(response, "tool_calls", None)
        if (not isinstance(calls, list) or len(calls) != 1
                or getattr(response, "finish_reason", None) not in (None, "tool_calls")
                or getattr(calls[0], "name", "") not in definitions):
            raise InvalidToolOutput("DeepSeek 未返回本步唯一有效的工具调用")
        call = calls[0]
        schema = definitions[call.name][0]
        try:
            # Re-parse the wire payload, never the gateway's best-effort repaired JSON.
            if getattr(call, "raw_arguments", ""):
                return schema.model_validate(json.loads(call.raw_arguments, object_pairs_hook=_unique_fields))
            return schema.model_validate(call.arguments)
        except (ValidationError, AttributeError, json.JSONDecodeError) as exc:
            raise InvalidToolOutput("DeepSeek 工具参数不完整或格式异常") from exc
