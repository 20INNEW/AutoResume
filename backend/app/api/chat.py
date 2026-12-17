"""Conversational AI job-search copilot REST endpoints (/api/chat/*)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import asc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.db.models import ChatMessage, Resume
from app.db.session import get_session
from app.services.chat_service import (
    get_active_campaign,
    process_user_chat_message,
    reset_chat_and_drafts,
    serialize_campaign,
    serialize_chat_message,
)

router = APIRouter(tags=["chat"])


class SendChatMessageRequest(BaseModel):
    content: str
    resume_id: str | int | None = None


@router.get("/chat/history")
async def get_chat_history(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    rows = (
        await session.execute(select(ChatMessage).order_by(asc(ChatMessage.created_at)))
    ).scalars().all()
    campaign = await get_active_campaign(session)
    resume_cnt = int((await session.execute(select(func.count(Resume.id)))).scalar_one() or 0)
    return {
        "messages": [serialize_chat_message(m) for m in rows],
        "active_campaign": serialize_campaign(campaign) if campaign is not None else None,
        "has_resume": resume_cnt > 0,
        "deepseek_configured": container.gateway.is_configured,
    }


@router.post("/chat/messages")
async def post_chat_message(
    payload: SendChatMessageRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    text = (payload.content or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="消息内容不能为空。")

    # The service handles stop/pause first; a chat response is never a launch grant.
    return await process_user_chat_message(
        session,
        content=text,
        resume_id=str(payload.resume_id) if payload.resume_id is not None else None,
        gateway=container.gateway,
        notifier=container.notifier,
        container=container,
    )


@router.post("/chat/reset")
async def reset_chat(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    res = await reset_chat_and_drafts(session)
    await container.notifier.emit(
        event_type="chat.reset",
        title="已开启新对话",
        message="已清空历史对话与未启动的草稿策略。",
        level="info",
    )
    return res
