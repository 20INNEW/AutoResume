"""Local text extraction and privacy-preserving context for BOSS decisions."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.boss_opening import OpeningSpec
from app.config import get_settings
from app.db.models import CandidateProfile, Resume
from app.llm.deepseek_gateway import DeepSeekGateway
from app.llm.pii_scrubber import PIIScrubber
from app.services.boss_policy import ensure_editable


def extract_text_from_pdf(file_path: Path) -> tuple[str, list[str]]:
    """Keep image-only pages local. Never render a resume page for cloud OCR."""
    import pymupdf

    texts: list[str] = []
    with pymupdf.open(file_path) as doc:
        for page in doc:
            texts.append(page.get_text("text") or "")
        joined = "\n".join(texts).strip()
    return joined, []


def extract_text_from_docx(file_path: Path) -> str:
    """Extract paragraph and table text from DOCX via python-docx."""
    from docx import Document

    doc = Document(str(file_path))
    chunks: list[str] = []
    for para in doc.paragraphs:
        if para.text.strip():
            chunks.append(para.text.strip())
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                chunks.append(" | ".join(cells))
    return "\n".join(chunks).strip()


def extract_text_from_file(file_path: Path, file_type: str) -> tuple[str, list[str]]:
    """Extract text from PDF, DOCX, or UTF-8 plain text without modifying the file."""
    ext = file_type.lower().lstrip(".")
    if ext == "pdf":
        return extract_text_from_pdf(file_path)
    if ext in ("docx", "doc"):
        return extract_text_from_docx(file_path), []
    raw = file_path.read_text(encoding="utf-8", errors="ignore")
    return raw.strip(), []


_CONTACT_RE = re.compile(
    r"(?i)(?:姓名|全名|真实姓名|(?:full\s*)?name|微信(?:号|ID)?|WeChat|WX|VX|"
    r"家庭住址|居住地址|通讯地址|现住址|详细地址|家庭地址|住址|地址|address|学号|身份证号?|护照号?|QQ号?|"
    r"联系电话|电话|手机(?:号码?|号)?|Tel|Phone|Mobile|邮(?:件|箱)|Email)"
    r"[ \t]*[:：=][ \t]*[^\r\n|｜,，;；]{1,160}"
)


def _redact_resume_text(text: str, scrubber: PIIScrubber) -> str:
    """Remove contact lines unknown to the candidate profile, including legacy text."""
    cleaned = scrubber.scrub_text(text)
    # A short Chinese name on its own line immediately above contacts
    # is common in PDF extraction even when no 姓名 label survives.
    cleaned = re.sub(
        r"^\s*[\u4e00-\u9fff]{2,4}(?=\s*(?:[|｜]?\s*)(?:手机|电话|邮箱|微信|\{\{PHONE|\{\{EMAIL))",
        "[姓名已隐藏]", cleaned,
    )
    return _CONTACT_RE.sub(
        lambda m: " ".join(re.findall(r"\{\{[A-Z0-9_]+\}\}", m[0])) or "[联系方式已隐藏]",
        cleaned,
    )


def scrubbed_resume_context(resume: Resume | None, scrubber: PIIScrubber) -> dict[str, Any]:
    """Stable, complete resume for reuse as the cacheable prefix across BOSS decisions.

    Never export filename, local path, title, profile identifiers or arbitrary
    parser metadata. Re-scrub old uploads against the *current* profile.
    """
    if resume is None:
        return {}
    try:
        structured = json.loads(resume.structured_json or "{}")
    except (ValueError, TypeError):
        structured = {}
    if not isinstance(structured, dict):
        structured = {}

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return _redact_resume_text(value, scrubber)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {
                scrubber.scrub_text(k): clean(v) for k, v in value.items()
                if k.casefold() not in {
                    "phone", "email", "wechat", "id_card", "full_name", "home_address",
                    "address", "student_id", "emergency_phone", "file_path", "file_name",
                }
            }
        return value

    fields = ("summary", "skills", "experience_years", "education", "experiences",
              "projects", "highlights", "certifications", "languages", "awards")
    payload = {key: structured[key] for key in fields if structured.get(key) is not None}
    if resume.raw_text and structured.get("parsed_by"):
        # The original text is authoritative; model-added summaries are not
        # independent evidence of skills and must not enter later HR decisions.
        payload = {}
    payload["target_role"] = resume.target_role or structured.get("target_role", "")
    payload["raw_text"] = resume.raw_text or ""
    return clean(payload)


async def opening_spec_for(session: AsyncSession, resume: Resume, *, intern: bool) -> OpeningSpec:
    """Bind copy to the uploaded version and confirmed, non-PII preferences, not a job page."""
    rows = (await session.scalars(select(CandidateProfile).where(
        CandidateProfile.category == "preference", CandidateProfile.is_pii.is_(False),
        CandidateProfile.key.in_(("earliest_start_date", "reply_style_notes")),
    ).order_by(CandidateProfile.key))).all()
    revision = "|".join([resume.updated_at.isoformat(), *(f"{p.key}:{p.updated_at.isoformat()}" for p in rows)])
    early = intern and any(re.search(r"希望尽快(?:开始)?实习", p.value) for p in rows)
    return OpeningSpec(resume.id, revision, intern, early)


async def build_scrubber_from_db(session: AsyncSession) -> PIIScrubber:
    """Load current candidate_profile PII records into a PIIScrubber."""
    rows = (await session.execute(select(CandidateProfile))).scalars().all()
    return PIIScrubber.from_profile_rows(rows, auto_detect_regex=True)


async def sync_detected_pii_to_profile(session: AsyncSession, raw_text: str) -> None:
    """Auto-populate empty PII profile fields (phone/email/id_card) from uploaded resume."""
    phone_m = re.search(r"(?<!\d)(1[3-9]\d{9})(?!\d)", raw_text)
    email_m = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", raw_text)
    id_m = re.search(
        r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)",
        raw_text,
    )
    discovered = {
        "phone": phone_m.group(1) if phone_m else "",
        "email": email_m.group(1) if email_m else "",
        "id_card": id_m.group(1) if id_m else "",
    }
    changed = False
    for key, val in discovered.items():
        if not val:
            continue
        row = await session.get(CandidateProfile, key)
        if row is not None and not row.value.strip():
            row.value = val
            changed = True
    if changed:
        await session.flush()


async def parse_and_store_resume(
    session: AsyncSession,
    *,
    filename: str,
    content_bytes: bytes,
    title: str | None = None,
    target_role: str = "",
    set_as_default: bool = False,
    gateway: DeepSeekGateway | None = None,
) -> Resume:
    """Save uploaded resume untouched, extract text, scrub PII, and parse structure."""
    cfg = get_settings()
    suffix = Path(filename).suffix.lower() or ".pdf"
    file_type = suffix.lstrip(".")
    resume_id = str(uuid.uuid4())
    safe_disk_name = f"{resume_id}{suffix}"
    disk_path = cfg.uploads_dir / safe_disk_name
    disk_path.write_bytes(content_bytes)

    try:
        raw_text, _ = extract_text_from_file(disk_path, file_type)
    except Exception:
        # Corrupt, encrypted or unsupported originals remain available locally.
        raw_text = ""
    await sync_detected_pii_to_profile(session, raw_text)
    scrubber = await build_scrubber_from_db(session)
    scrubbed_text = _redact_resume_text(raw_text, scrubber)

    # Save before any paid work. Onboarding requests extraction AND role
    # recommendations in one model pass, including on explicit re-analysis.
    structured = {
        "parsed_by": "pending_ai",
        "summary": scrubbed_text[:260],
        "target_role": scrubber.scrub_text(target_role.strip()),
    }
    if not scrubbed_text or (file_type == "pdf" and len(scrubbed_text) < 40):
        scrubbed_text = structured["summary"] = ""
        structured["requires_text"] = True
        structured["pending_reason"] = "已保留原文件。请上传可复制文字的 PDF、DOCX 或 TXT，扫描件不会发往云端。"

    existing_count = len((await session.execute(select(Resume.id))).scalars().all())
    should_default = set_as_default or existing_count == 0
    if should_default:
        await session.execute(update(Resume).values(is_default=False))

    final_title = (title or Path(filename).stem or "未命名简历").strip()
    final_role = structured["target_role"]

    resume = Resume(
        id=resume_id,
        title=final_title,
        target_role=final_role,
        file_path=disk_path.resolve().as_posix(),
        file_name=filename,
        file_type=file_type,
        raw_text=scrubbed_text,
        structured_json=json.dumps(structured, ensure_ascii=False),
        is_default=should_default,
    )
    session.add(resume)
    await session.flush()
    await ensure_editable(session)
    await session.commit()
    await session.refresh(resume)
    return resume


def serialize_resume(resume: Resume) -> dict[str, Any]:
    """Serialize ORM Resume into frontend-friendly API JSON."""
    try:
        structured = json.loads(resume.structured_json or "{}")
    except json.JSONDecodeError:
        structured = {}
    return {
        "id": resume.id,
        "title": resume.title,
        "target_role": resume.target_role,
        "file_name": resume.file_name,
        "file_type": resume.file_type,
        "file_path": resume.file_path,
        "raw_text_preview": (resume.raw_text or "")[:600],
        "structured": structured,
        "is_default": resume.is_default,
        "created_at": resume.created_at.isoformat() if resume.created_at else None,
        "updated_at": resume.updated_at.isoformat() if resume.updated_at else None,
    }
