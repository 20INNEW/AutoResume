"""Extended candidate profile & local PII scrubbing preview endpoints."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.db.models import CandidateProfile
from app.db.session import get_session
from app.llm.pii_scrubber import PIIScrubber, STANDARD_PII_PLACEHOLDERS, mask_value

router = APIRouter(tags=["profile"])


class ProfileEntryIn(BaseModel):
    key: str
    category: str = "basic"
    label: str | None = None
    value: str = ""
    is_pii: bool = False
    pii_placeholder: str | None = None


def _serialize_profile_row(row: CandidateProfile) -> dict[str, Any]:
    return {
        "key": row.key,
        "category": row.category,
        "label": row.label or row.key,
        "value": row.value,
        "is_pii": row.is_pii,
        "pii_placeholder": row.pii_placeholder,
        "masked_value": mask_value(row.key, row.value) if (row.is_pii and row.value) else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/profile")
async def get_profile(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(CandidateProfile).order_by(CandidateProfile.category, CandidateProfile.key)
        )
    ).scalars().all()
    items = [_serialize_profile_row(r) for r in rows]
    return {"profile": items, "fields": items, "entries": items, "items": items}


@router.put("/profile")
async def update_profile(
    body: Any = Body(...),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Upsert extended candidate profile entries (accepts dict wrapper or raw list)."""
    raw_entries: list[dict[str, Any]] = []
    if isinstance(body, list):
        raw_entries = body
    elif isinstance(body, dict):
        for candidate_key in ("items", "fields", "entries", "profile"):
            if isinstance(body.get(candidate_key), list):
                raw_entries = body[candidate_key]
                break
        if not raw_entries and "key" in body:
            raw_entries = [body]

    for item in raw_entries:
        entry = ProfileEntryIn.model_validate(item)
        key = entry.key.strip()
        if not key:
            continue
        is_pii = entry.is_pii or (key in STANDARD_PII_PLACEHOLDERS)
        placeholder = entry.pii_placeholder
        if is_pii and not placeholder:
            placeholder = STANDARD_PII_PLACEHOLDERS.get(key, f"{{{{{key.upper()}}}}}")

        existing = await session.get(CandidateProfile, key)
        if existing is None:
            session.add(
                CandidateProfile(
                    key=key,
                    category=entry.category or "custom_qa",
                    label=entry.label or key,
                    value=entry.value,
                    is_pii=is_pii,
                    pii_placeholder=placeholder,
                )
            )
        else:
            existing.category = entry.category or existing.category
            if entry.label:
                existing.label = entry.label
            existing.value = entry.value
            existing.is_pii = is_pii
            existing.pii_placeholder = placeholder

    await session.commit()
    rows = (
        await session.execute(
            select(CandidateProfile).order_by(CandidateProfile.category, CandidateProfile.key)
        )
    ).scalars().all()
    items = [_serialize_profile_row(r) for r in rows]

    await container.notifier.emit(
        event_type="profile.updated",
        title="求职扩展档案已保存",
        message=f"已更新 {len(raw_entries)} 项本地求职档案配置（敏感字段自动启用本地脱敏占位符）。",
        level="success",
    )
    return {"profile": items, "fields": items, "entries": items, "items": items}


@router.get("/profile/pii-preview")
async def get_pii_preview(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Preview exactly what DeepSeek sees (placeholders) vs masked local values (never raw PII)."""
    rows = (await session.execute(select(CandidateProfile))).scalars().all()
    scrubber = PIIScrubber.from_profile_rows(rows, auto_detect_regex=True)

    raw_sample: dict[str, Any] = {}
    for row in rows:
        if row.value and row.value.strip():
            raw_sample[row.key] = row.value.strip()

    if not raw_sample:
        raw_sample = {
            "full_name": "张三",
            "phone": "00000000003",
            "email": "sample@example.invalid",
            "university": "示例大学",
            "gpa": "3.85 / 4.0",
        }
        scrubber = PIIScrubber(
            {
                "full_name": "张三",
                "phone": "00000000003",
                "email": "sample@example.invalid",
            }
        )

    scrubbed_payload = scrubber.scrub_data(raw_sample)
    masked_payload = scrubber.mask_data(raw_sample)

    preview_items = [
        {
            "key": entry["key"],
            "label": entry["label"],
            "placeholder": entry["placeholder"],
            "masked_local_value": entry["masked_value"],
            "masked_value": entry["masked_value"],
            "is_pii": True,
        }
        for entry in scrubber.preview_entries()
    ]

    return {
        "items": preview_items,
        "mappings": preview_items,
        "protected_count": len(preview_items),
        "sample_llm_payload": json.dumps(scrubbed_payload, ensure_ascii=False, indent=2),
        "sample_local_masked": json.dumps(masked_payload, ensure_ascii=False, indent=2),
        "scrubbed_preview": scrubbed_payload,
        "masked_preview": masked_payload,
    }
