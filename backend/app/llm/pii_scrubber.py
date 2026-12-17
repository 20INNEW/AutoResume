"""Deterministic bi-directional local PII scrubber and display masker.

Raw PII (phone, email, ID card, address, name, WeChat, student ID, etc.) is replaced
with semantic placeholders before leaving the machine for DeepSeek, and restored locally
only immediately prior to transient ego-browser form-fill script generation.
Logs, WebSocket events, and SQLite task_events must only ever store masked or scrubbed text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

STANDARD_PII_PLACEHOLDERS: dict[str, str] = {
    "full_name": "{{FULL_NAME}}",
    "phone": "{{PHONE}}",
    "email": "{{EMAIL}}",
    "id_card": "{{ID_CARD}}",
    "wechat": "{{WECHAT}}",
    "home_address": "{{HOME_ADDRESS}}",
    "emergency_phone": "{{EMERGENCY_PHONE}}",
    "student_id": "{{STUDENT_ID}}",
}

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?(1[3-9]\d[- ]?\d{4}[- ]?\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z])")
# Do not insert third-party contacts or secrets into the reversible local
# profile. Only the registered candidate values above can be restored.
_SOCIAL_RE = re.compile(
    r"((?:微信(?:号|ID)?|wechat|(?<![a-z])(?:wx|vx|qq))\s*(?:是|为|[:：=])?\s*)"
    r"[a-z0-9_][a-z0-9_.-]{4,}(?![a-z0-9_])", re.I,
)
_SECRET_RE = re.compile(r"(?<![a-z0-9])sk-[a-z0-9_-]{16,}", re.I)
_ID_CARD_RE = re.compile(
    r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)"
)


@dataclass(frozen=True)
class PIIEntry:
    """Single registered sensitive attribute."""

    key: str
    label: str
    placeholder: str
    raw_value: str


def mask_value(key_or_placeholder: str, raw_value: str) -> str:
    """Return a privacy-safe masked display string (e.g., 138****5678)."""
    val = (raw_value or "").strip()
    if not val:
        return ""

    norm = key_or_placeholder.lower().strip("{} ")
    if "phone" in norm:
        digits = re.sub(r"\D", "", val)
        if len(digits) >= 7:
            return f"{digits[:3]}****{digits[-4:]}"
        return "****"

    if "email" in norm and "@" in val:
        local, domain = val.split("@", 1)
        prefix = local[:2] if len(local) > 2 else local[:1]
        return f"{prefix}***@{domain}"

    if "id_card" in norm or "idcard" in norm:
        if len(val) >= 10:
            return f"{val[:6]}********{val[-4:]}"
        return "********"

    if "name" in norm:
        if len(val) <= 1:
            return "*"
        if len(val) == 2:
            return f"{val[0]}*"
        return f"{val[0]}{'*' * (len(val) - 2)}{val[-1]}"

    if "address" in norm:
        if len(val) > 6:
            return f"{val[:6]}****"
        return "****"

    if len(val) <= 4:
        return "*" * len(val)
    return f"{val[:2]}****{val[-2:]}"


class PIIScrubber:
    """Bi-directional deterministic PII scrubber compatible with PIIScrubberProtocol."""

    def __init__(
        self,
        pii_values: Mapping[str, str] | None = None,
        *,
        custom_placeholders: Mapping[str, str] | None = None,
        labels: Mapping[str, str] | None = None,
        auto_detect_regex: bool = True,
    ) -> None:
        self._auto_detect_regex = auto_detect_regex
        self._placeholder_to_raw: dict[str, str] = {}
        self._raw_to_placeholder: dict[str, str] = {}
        self._entries: dict[str, PIIEntry] = {}

        placeholders = dict(STANDARD_PII_PLACEHOLDERS)
        if custom_placeholders:
            placeholders.update(custom_placeholders)

        if pii_values:
            for key, raw_val in pii_values.items():
                if raw_val and raw_val.strip():
                    ph = placeholders.get(key) or f"{{{{{key.upper()}}}}}"
                    label = (labels or {}).get(key, key)
                    self.register(key=key, raw_value=raw_val.strip(), placeholder=ph, label=label)

    def register(
        self,
        *,
        key: str,
        raw_value: str,
        placeholder: str | None = None,
        label: str | None = None,
    ) -> str:
        """Register a sensitive value and return its canonical placeholder."""
        cleaned = (raw_value or "").strip()
        if not cleaned:
            return placeholder or STANDARD_PII_PLACEHOLDERS.get(key, f"{{{{{key.upper()}}}}}")

        ph = placeholder or STANDARD_PII_PLACEHOLDERS.get(key) or f"{{{{{key.upper()}}}}}"
        if not (ph.startswith("{{") and ph.endswith("}}")):
            ph = f"{{{{{ph.strip('{}').upper()}}}}}"

        self._placeholder_to_raw[ph] = cleaned
        self._raw_to_placeholder[cleaned] = ph
        self._entries[key] = PIIEntry(
            key=key,
            label=label or key,
            placeholder=ph,
            raw_value=cleaned,
        )
        return ph

    @classmethod
    def from_profile_rows(cls, rows: Sequence[Any], *, auto_detect_regex: bool = True) -> "PIIScrubber":
        """Build a scrubber from ORM CandidateProfile rows or dicts."""
        scrubber = cls(auto_detect_regex=auto_detect_regex)
        for row in rows:
            is_pii = row.get("is_pii", False) if isinstance(row, Mapping) else getattr(row, "is_pii", False)
            if not is_pii:
                continue
            key = row.get("key", "") if isinstance(row, Mapping) else getattr(row, "key", "")
            val = row.get("value", "") if isinstance(row, Mapping) else getattr(row, "value", "")
            ph = (
                row.get("pii_placeholder")
                if isinstance(row, Mapping)
                else getattr(row, "pii_placeholder", None)
            )
            label = row.get("label", key) if isinstance(row, Mapping) else getattr(row, "label", key)
            if val and str(val).strip():
                scrubber.register(key=key, raw_value=str(val).strip(), placeholder=ph, label=label)
        return scrubber

    def _register_detected(self, base_key: str, raw_value: str) -> str:
        if raw_value in self._raw_to_placeholder:
            return self._raw_to_placeholder[raw_value]

        base_ph = STANDARD_PII_PLACEHOLDERS.get(base_key, f"{{{{{base_key.upper()}}}}}")
        if base_ph not in self._placeholder_to_raw:
            return self.register(key=base_key, raw_value=raw_value, placeholder=base_ph)

        idx = 2
        while True:
            candidate_key = f"{base_key}_{idx}"
            candidate_ph = f"{{{{{base_key.upper()}_{idx}}}}}"
            if candidate_ph not in self._placeholder_to_raw:
                return self.register(
                    key=candidate_key,
                    raw_value=raw_value,
                    placeholder=candidate_ph,
                )
            idx += 1

    def scrub_text(self, text: str) -> str:
        """Replace known and regex-detected PII with deterministic placeholders."""
        if not text:
            return text

        result = text
        # Longest raw values first to prevent partial substring collisions
        for raw_val, placeholder in sorted(
            self._raw_to_placeholder.items(),
            key=lambda kv: len(kv[0]),
            reverse=True,
        ):
            if raw_val in result:
                result = result.replace(raw_val, placeholder)

        if self._auto_detect_regex:
            result = _SECRET_RE.sub("[密钥已隐藏]", result)
            result = _SOCIAL_RE.sub(r"\1[账号已隐藏]", result)
            # Order matters: ID cards (18 digits) before phones (11 digits)
            result = _ID_CARD_RE.sub(
                lambda m: self._register_detected("id_card", m.group(1)),
                result,
            )
            result = _EMAIL_RE.sub(
                lambda m: self._register_detected("email", m.group(0)),
                result,
            )
            result = _PHONE_RE.sub(
                lambda m: self._register_detected("phone", m.group(1)),
                result,
            )

        return result

    def restore_text(self, text: str) -> str:
        """Restore placeholders back to real local values (for local browser fill only)."""
        if not text:
            return text

        result = text
        for placeholder, raw_val in sorted(
            self._placeholder_to_raw.items(),
            key=lambda kv: len(kv[0]),
            reverse=True,
        ):
            if placeholder in result:
                result = result.replace(placeholder, raw_val)
        return result

    def scrub_data(self, obj: Any) -> Any:
        """Recursively scrub strings inside nested dicts/lists."""
        if isinstance(obj, str):
            return self.scrub_text(obj)
        if isinstance(obj, list):
            return [self.scrub_data(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.scrub_data(item) for item in obj)
        if isinstance(obj, dict):
            return {k: self.scrub_data(v) for k, v in obj.items()}
        return obj

    def restore_data(self, obj: Any) -> Any:
        """Recursively restore placeholders inside nested dicts/lists."""
        if isinstance(obj, str):
            return self.restore_text(obj)
        if isinstance(obj, list):
            return [self.restore_data(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.restore_data(item) for item in obj)
        if isinstance(obj, dict):
            return {k: self.restore_data(v) for k, v in obj.items()}
        return obj

    def mask_text(self, text: str) -> str:
        """Mask all raw PII in text so logs / WebSocket / DB events never expose secrets."""
        if not text:
            return text

        result = text
        for entry in sorted(
            self._entries.values(),
            key=lambda e: len(e.raw_value),
            reverse=True,
        ):
            if entry.raw_value in result:
                result = result.replace(entry.raw_value, mask_value(entry.key, entry.raw_value))

        # Also catch any unregistered phone/email/ID patterns in arbitrary log lines
        result = _SECRET_RE.sub("[密钥已隐藏]", result)
        result = _SOCIAL_RE.sub(r"\1[账号已隐藏]", result)
        result = _ID_CARD_RE.sub(lambda m: mask_value("id_card", m.group(1)), result)
        result = _EMAIL_RE.sub(lambda m: mask_value("email", m.group(0)), result)
        result = _PHONE_RE.sub(lambda m: mask_value("phone", m.group(1)), result)
        return result

    def mask_data(self, obj: Any) -> Any:
        """Recursively mask raw PII in structured event payloads."""
        if isinstance(obj, str):
            return self.mask_text(obj)
        if isinstance(obj, list):
            return [self.mask_data(item) for item in obj]
        if isinstance(obj, dict):
            return {k: self.mask_data(v) for k, v in obj.items()}
        return obj

    def contains_raw_pii(self, text: str) -> bool:
        """Return True if any registered raw PII value is still present in text."""
        if not text:
            return False
        return any(raw in text for raw in self._raw_to_placeholder)

    def preview_entries(self) -> list[dict[str, str]]:
        """Return UI-safe preview mappings showing masked local values vs LLM placeholders."""
        return [
            {
                "key": entry.key,
                "label": entry.label,
                "placeholder": entry.placeholder,
                "masked_value": mask_value(entry.key, entry.raw_value),
            }
            for entry in self._entries.values()
        ]
