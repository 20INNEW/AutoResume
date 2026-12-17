"""3-tier Hybrid Browser Execution Engine (L1 Deterministic -> L2 Semantic DOM -> L3 Visual CUA).

Implements docs/design.md Section 5.2 and ego-browser v2.2.1 safety rules:
- L1: `page.evaluate()` / `page.fetch()` bulk extraction + normalized SHA-256 DOM diff hash
  (0 LLM tokens when unchanged).
- L2: `page.snapshot()` (including `full_page` & `iframe` subtrees) -> DeepSeek (`deepseek-flash`,
  `reasoning_effort="low"`, `parallel_tool_calls=True`) with PII-scrubbed profile -> missing field
  detection (`MissingFieldPrompt`) -> local PII restoration ONLY inside transient `.mjs` ->
  parallel batch execution of `fill` / `selectOption` / `setInputFiles` / `click`.
- L3: `page.screenshot()` -> `deepseek-flash` Vision (`detail="high"`) -> `page.mouse.click` /
  `mouse.wheel` / `keyboard.paste`.
- Built-in CAPTCHA / Login / 2FA detector: immediately calls `task.handOff()` and returns
  `HitlRequest` — NEVER attempts to solve, click through, or bypass CAPTCHAs or anti-bot gates.
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.browser.contracts import (
    BrowserActionResult,
    FormFillAction,
    FormFillOutcome,
    HitlReason,
    HitlRequest,
    LLMGatewayProtocol,
    MissingFieldPrompt,
    PIIScrubberProtocol,
)
from app.browser.ego_runner import (
    EgoBrowserRunner,
    default_runtime_dir,
    mask_sensitive_text,
    normalize_dom_hash,
)
from app.browser.space_manager import RESOLVE_OWNED_SCAN_JS, RESOLVE_SPACE_AND_PAGE_JS, TaskSpaceManager

logger = logging.getLogger(__name__)

# Byte-stable system prompt prefix for L2 form planning (maximizes DeepSeek Disk Context Caching)
L2_FORM_SYSTEM_PROMPT = (
    "You are AutoResume's precision web form-filling planner. "
    "You receive a candidate's PII-scrubbed profile (placeholders like {{FULL_NAME}}, {{PHONE}}, "
    "{{EMAIL}}, {{ID_CARD}}, {{HOME_ADDRESS}} MUST be preserved verbatim in fill values—never invent "
    "real personal info) and an ego-browser accessibility snapshot containing @ref targets.\n"
    "Rules:\n"
    "1. Batch all visible form controls in a single parallel tool-call round whenever possible.\n"
    "2. Use fill_field for text/textarea/date/number inputs, select_option for dropdowns/selects, "
    "upload_file for resume file inputs, and click_element for radios/checkboxes/step tabs.\n"
    "3. If a REQUIRED form field is missing from the candidate profile, call report_missing_field "
    "with a clean snake_case field_key and do NOT guess its value.\n"
    "4. Do NOT click the final submit button yourself; when all required fields are filled and "
    "only final submission remains, call mark_ready_to_submit with the submit button's @ref or selector.\n"
    "5. If the form relies on canvas or non-semantic custom widgets with no usable @ref controls, "
    "call request_visual_fallback.\n"
    "6. Never attempt to solve or interact with CAPTCHAs, sliders, or login QR codes."
)

L3_VISION_SYSTEM_PROMPT = (
    "You are AutoResume's visual Computer Use fallback planner. "
    "Given a screenshot of a web page and a specific UI goal, return strict JSON with an array "
    "`actions` of coordinate/keyboard steps using CSS pixel coordinates matching the screenshot. "
    "Allowed action types: `mouse_click` ({action, x, y, label}), "
    "`mouse_wheel` ({action, x, y, delta_x, delta_y, label}), "
    "`keyboard_paste` ({action, value}). "
    "Preserve any {{PLACEHOLDER}} tokens verbatim. "
    "If you see a CAPTCHA, slider verification, or login QR wall, return "
    '{"hitl_reason": "captcha"|"login"|"2fa", "hitl_message": "...", "actions": []} '
    "and NEVER attempt to click or solve the CAPTCHA."
)

L2_FORM_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fill_field",
            "description": "Fill a text, email, phone, number, date, or textarea input using its @ref or selector.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string", "description": "Snapshot @ref (e.g. @14) or CSS/loc selector"},
                    "value": {"type": "string", "description": "Text value or PII placeholder like {{PHONE}}"},
                    "field_label": {"type": "string", "description": "Human-readable form label"},
                },
                "required": ["selector", "value", "field_label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "select_option",
            "description": "Select an option from a native <select> control by visible label or value.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "value": {"type": "string", "description": "Visible label or option value"},
                    "field_label": {"type": "string"},
                },
                "required": ["selector", "value", "field_label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "upload_file",
            "description": "Attach the candidate's resume file to a file input or upload button.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "field_label": {"type": "string"},
                },
                "required": ["selector", "field_label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_element",
            "description": "Click a radio, checkbox, custom dropdown option, or Next Step button (NOT final Submit).",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "label": {"type": "string", "description": "3-6 word pointer cursor description"},
                    "field_label": {"type": "string"},
                },
                "required": ["selector", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "report_missing_field",
            "description": "Report a required form field whose answer is missing from the candidate profile.",
            "parameters": {
                "type": "object",
                "properties": {
                    "field_key": {"type": "string", "description": "Normalized snake_case profile key"},
                    "label": {"type": "string", "description": "Visible Chinese/English field label"},
                    "category": {
                        "type": "string",
                        "enum": ["basic", "education", "preference", "custom_qa"],
                    },
                    "field_type": {
                        "type": "string",
                        "enum": ["text", "number", "date", "select", "textarea", "file", "checkbox", "radio"],
                    },
                    "required": {"type": "boolean"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "placeholder_hint": {"type": "string"},
                    "is_pii": {"type": "boolean"},
                    "selector": {"type": "string"},
                },
                "required": ["field_key", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_ready_to_submit",
            "description": "Signal that all form fields are filled and only final submission remains.",
            "parameters": {
                "type": "object",
                "properties": {
                    "submit_selector": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["submit_selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_visual_fallback",
            "description": "Escalate to L3 visual CUA when controls lack usable DOM @refs (canvas/custom widgets).",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "goal": {"type": "string"},
                },
                "required": ["reason", "goal"],
            },
        },
    },
]

# In-page JavaScript detector for CAPTCHA / human verification / 2FA / login walls.
# Strictly read-only detection: NEVER clicks, solves, or bypasses any verification widget.
IN_PAGE_HITL_DETECTOR_JS = r"""
async function detectHitlGateInPage(page) {
  const url = await page.url();
  const title = await page.title();
  const signals = await page.evaluate(() => {
    const bodyText = (document.body?.innerText || "").slice(0, 4000);
    const lowerText = bodyText.toLowerCase();
    const captchaSelectors = [
      ".geetest_holder",
      ".geetest_panel",
      ".nc_wrapper",
      "#nc_1_n1z",
      "#tcaptcha_transform",
      "iframe[src*='captcha']",
      "iframe[src*='geetest']",
      "iframe[src*='recaptcha']",
      "iframe[src*='hcaptcha']",
      "iframe[src*='turnstile']",
      "iframe[src*='verify']",
      "[class*='captcha-modal']",
      "[class*='verify-slider']",
      "#verify-slider",
    ];
    const matchedSelectors = captchaSelectors.filter((sel) => {
      try {
        const el = document.querySelector(sel);
        if (!el) return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
      } catch {
        return false;
      }
    });
    const isVisibleEl = (el) => {
      if (!el) return false;
      try {
        const st = getComputedStyle(el);
        if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") === 0) {
          return false;
        }
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
      } catch {
        return false;
      }
    };
    const hasPasswordInput = [...document.querySelectorAll("input[type='password']")].some(isVisibleEl);
    const hasQrLogin = [...document.querySelectorAll("[class*='qrcode-login'], .scan-login, .login-qrcode, .sign-form img[src*='qrcode'], .login-dialog img[src*='qrcode'], .login-wrap img[src*='qrcode'], .login-wrap canvas[class*='qr']")].some(isVisibleEl);
    const hasLoginModal = [...document.querySelectorAll(".login-dialog, .sign-dialog, .boss-login-dialog, [class*='login-modal']")].some(isVisibleEl);
    const hasVerificationControl = bodyText.includes("、安全验证平台、") &&
      [...document.querySelectorAll("button, [role='button'], dialog, [role='dialog'], [role='alertdialog'], [aria-modal='true'], [class*='modal'], [class*='dialog']")]
        .some(el => isVisibleEl(el) && (el.innerText || el.getAttribute?.("aria-label") || "").includes("安全验证"));
    return {
      textSample: bodyText.slice(0, 1500),
      hasVerificationControl,
      lowerText,
      matchedSelectors,
      hasOtpInput: [...document.querySelectorAll("input[autocomplete='one-time-code']")].some(isVisibleEl),
      hasPasswordInput,
      hasQrLogin,
      hasLoginModal,
    };
  });

  // BOSS company product lists can name a verification platform. Never edit the URL or title.
  const bossJob = /^https:\/\/(?:www\.)?zhipin\.com\/job_detail\/[\w~-]+\.html(?:[?#]|$)/.test(url);
  const body = bossJob && !signals.hasVerificationControl
    ? signals.textSample.replaceAll("、安全验证平台、", "、") : signals.textSample;
  const combined = `${url} ${title} ${body}`.toLowerCase();
  const detected = [];

  const captchaKeywords = [
    "verify-slider",
    "geetest",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "安全验证",
    "人机验证",
    "滑动验证",
    "拖动滑块",
    "图形验证码",
    "点击图中",
    "请完成安全验证",
    "访问频率过高",
    "verify you are human",
  ];
  for (const kw of captchaKeywords) {
    if (combined.includes(kw)) detected.push(`captcha:${kw}`);
  }
  for (const sel of signals.matchedSelectors) {
    detected.push(`captcha_dom:${sel}`);
  }
  if (detected.length > 0) {
    return {
      reason: "captcha",
      message: "检测到验证码或人机安全校验，已自动移交 Ego Lite 浏览器，请手动完成验证后点击「继续」。",
      signals: detected,
      url,
    };
  }

  // "2fa" can occur by chance in a BOSS recruiter or job ID. Inspect a
  // separate URL for this short marker only; never change the navigation URL.
  const onlyInBossIds = () => {
    if (signals.hasOtpInput || /2fa/i.test(title) || /2fa/i.test(signals.textSample) ||
        !/^https:\/\/(?:www\.)?zhipin\.com\//i.test(url)) return false;
    const probe = new URL(url);
    const job = probe.pathname.match(/^\/job_detail\/([\w~-]+)\.html$/);
    if (!job && !/^\/web\/geek\/chat\/?$/.test(probe.pathname)) return false;
    const opaque = value => /^[\w~-]+$/.test(value) && !/(^|[^a-z0-9])2fa($|[^a-z0-9])/i.test(value);
    if (job && opaque(job[1])) probe.pathname = "/job_detail/";
    for (const key of ["id", "jobId", "securityId", "lid"]) {
      const values = probe.searchParams.getAll(key);
      if (values.length === 1 && opaque(values[0])) probe.searchParams.delete(key);
    }
    return !/2fa/i.test(probe.href);
  };
  const twoFaKeywords = [
    "二次验证",
    "两步验证",
    "动态口令",
    "two-factor",
    "2fa",
    "authenticator",
    "身份二次确认",
  ];
  for (const kw of twoFaKeywords) {
    if (!combined.includes(kw)) continue;
    if (kw === "2fa" && onlyInBossIds()) continue;
    detected.push(`2fa:${kw}`);
  }
  if (detected.length > 0) {
    return {
      reason: "2fa",
      message: "检测到二次身份验证（2FA），请在 Ego Lite 浏览器完成验证后点击「继续」。",
      signals: detected,
      url,
    };
  }

  const loginUrlHints = [
    "/login",
    "/signin",
    "/passport",
    "/sso/",
    "web/user/?ka=header-login",
    "login.zhipin.com",
    "passport.",
  ];
  const loginTextHints = [
    "扫码登录",
    "微信扫码登录",
    "app扫码登录",
    "手机号登录",
    "请先登录",
    "登录后查看",
    "账号密码登录",
  ];
  const isLoginUrl = loginUrlHints.some((h) => url.toLowerCase().includes(h));
  const matchedLoginText = loginTextHints.filter((kw) => combined.includes(kw));
  if (
    isLoginUrl ||
    (signals.hasLoginModal && matchedLoginText.length > 0) ||
    (signals.hasQrLogin && matchedLoginText.length > 0) ||
    (signals.hasPasswordInput && matchedLoginText.length >= 2)
  ) {
    const loginSignals = [
      ...(isLoginUrl ? [`login_url:${url}`] : []),
      ...matchedLoginText.map((kw) => `login_text:${kw}`),
      ...(signals.hasQrLogin ? ["login_dom:qr"] : []),
    ];
    return {
      reason: "login",
      message: "当前页面需要登录或扫码认证，请在 Ego Lite 浏览器中完成登录后点击「继续」。",
      signals: loginSignals,
      url,
    };
  }

  return null;
}
"""

# Python-side detector for snapshot / text inspection (belt-and-suspenders safety)
_CAPTCHA_PATTERNS: tuple[str, ...] = (
    "安全验证",
    "人机验证",
    "滑动验证",
    "拖动滑块",
    "图形验证码",
    "verify-slider",
    "geetest",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "verify you are human",
)
_TWO_FA_PATTERNS: tuple[str, ...] = (
    "二次验证",
    "两步验证",
    "动态口令",
    "two-factor",
    "authenticator",
)
_LOGIN_URL_PATTERNS: tuple[str, ...] = (
    "/login",
    "/signin",
    "/passport",
    "/sso/",
    "web/user/?ka=header-login",
)
_LOGIN_TEXT_PATTERNS: tuple[str, ...] = (
    "扫码登录",
    "微信扫码登录",
    "请先登录",
    "登录后查看",
    "账号密码登录",
)

_IFRAME_REF_RE = re.compile(r"iframe[^\n]*?(@\d+)", re.IGNORECASE)
_ACTIONABLE_REF_RE = re.compile(
    r"(textbox|combobox|listbox|button|checkbox|radio|spinbutton|searchbox|input|select)[^\n]*?@\d+",
    re.IGNORECASE,
)


_BOSS_JOB_DETAIL = re.compile(r"^https://(?:www\.)?zhipin\.com/job_detail/[\w~-]+\.html(?:[?#]|$)", re.ASCII)
_SNAPSHOT_CONTROL = re.compile(r"\b(?:button|dialog|alertdialog|title|heading)\b", re.IGNORECASE)


def detect_hitl_from_text(url: str, text: str) -> tuple[HitlReason, str, list[str]] | None:
    """Detect CAPTCHA, 2FA, or blocking login walls from URL and snapshot/page text."""
    if "、安全验证平台、" in text and _BOSS_JOB_DETAIL.match(url):
        text = "\n".join(
            line if _SNAPSHOT_CONTROL.search(line) else line.replace("、安全验证平台、", "、")
            for line in text.splitlines()
        )
    combined = f"{url}\n{text}".lower()

    captcha_hits = [p for p in _CAPTCHA_PATTERNS if p in combined]
    if captcha_hits:
        return (
            "captcha",
            "检测到验证码或人机安全校验，已自动移交 Ego Lite 浏览器，请手动完成验证后点击「继续」。",
            [f"captcha:{h}" for h in captcha_hits],
        )

    two_fa_hits = [p for p in _TWO_FA_PATTERNS if p in combined]
    if two_fa_hits:
        return (
            "2fa",
            "检测到二次身份验证（2FA），请在 Ego Lite 浏览器完成验证后点击「继续」。",
            [f"2fa:{h}" for h in two_fa_hits],
        )

    url_lower = url.lower()
    login_url_hits = [p for p in _LOGIN_URL_PATTERNS if p in url_lower]
    login_text_hits = [p for p in _LOGIN_TEXT_PATTERNS if p in combined]
    if login_url_hits or len(login_text_hits) >= 2:
        signals = [f"login_url:{h}" for h in login_url_hits] + [
            f"login_text:{h}" for h in login_text_hits
        ]
        return (
            "login",
            "当前页面需要登录或扫码认证，请在 Ego Lite 浏览器中完成登录后点击「继续」。",
            signals,
        )

    return None


def detect_ats_vendor(url: str, snapshot_or_text: str = "") -> str:
    """Identify common Chinese/global recruitment ATS platforms from URL or page text."""
    combined = f"{url} {snapshot_or_text}".lower()
    if "mokahr.com" in combined or "app.mokahr" in combined or "moka" in urlparse(url).netloc.lower():
        return "moka"
    if "italent.cn" in combined or "beisen.com" in combined or "zhiye.com" in combined:
        return "beisen"
    if "jobs.feishu.cn" in combined or "jobs.bytedance.com" in combined or "feishu.cn/hire" in combined:
        return "feishu"
    if "workday" in combined or "myworkdayjobs.com" in combined:
        return "workday"
    if "greenhouse.io" in combined:
        return "greenhouse"
    if "lever.co" in combined:
        return "lever"
    if "nowcoder.com" in combined:
        return "nowcoder"
    return "generic"


def scrub_profile_for_llm(profile: dict[str, Any], pii_scrubber: Any | None) -> dict[str, Any]:
    """Return a deep copy of the candidate profile safe to transmit to DeepSeek (zero raw PII)."""
    copied = copy.deepcopy(profile)

    def _scrub_val(val: Any) -> Any:
        if isinstance(val, str):
            if pii_scrubber is not None:
                if hasattr(pii_scrubber, "scrub_text"):
                    return pii_scrubber.scrub_text(val)
                if hasattr(pii_scrubber, "scrub"):
                    return pii_scrubber.scrub(val)
            return val
        if isinstance(val, list):
            return [_scrub_val(v) for v in val]
        if isinstance(val, dict):
            return {k: _scrub_val(v) for k, v in val.items()}
        return val

    if pii_scrubber is not None:
        for method_name in ("scrub_data", "scrub_dict"):
            if hasattr(pii_scrubber, method_name):
                try:
                    return getattr(pii_scrubber, method_name)(copied)
                except Exception:
                    pass
    return _scrub_val(copied)


def extract_llm_response(response: Any) -> tuple[str, list[dict[str, Any]], int]:
    """Normalize responses from DeepSeekGateway, OpenAI ChatCompletion, or test mocks."""
    if response is None:
        return "", [], 0

    content = ""
    raw_tool_calls: list[Any] = []
    tokens = 0

    if isinstance(response, dict):
        content = str(response.get("content") or "")
        raw_tool_calls = list(response.get("tool_calls") or [])
        usage = response.get("usage")
        if isinstance(usage, dict):
            tokens = int(
                usage.get("total_tokens")
                or (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0))
                or (int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0))
            )
        elif "total_tokens" in response:
            tokens = int(response["total_tokens"] or 0)
    else:
        # OpenAI ChatCompletion shape
        choices = getattr(response, "choices", None)
        if choices:
            msg = getattr(choices[0], "message", None)
            if msg is not None:
                content = str(getattr(msg, "content", "") or "")
                raw_tool_calls = list(getattr(msg, "tool_calls", None) or [])
        else:
            content = str(getattr(response, "content", "") or "")
            raw_tool_calls = list(getattr(response, "tool_calls", None) or [])

        usage = getattr(response, "usage", None)
        if usage is not None:
            if isinstance(usage, dict):
                tokens = int(usage.get("total_tokens") or 0)
            else:
                tokens = int(
                    getattr(usage, "total_tokens", 0)
                    or (
                        int(getattr(usage, "prompt_tokens", 0) or 0)
                        + int(getattr(usage, "completion_tokens", 0) or 0)
                    )
                    or (
                        int(getattr(usage, "input_tokens", 0) or 0)
                        + int(getattr(usage, "output_tokens", 0) or 0)
                    )
                )
        else:
            tokens = int(
                getattr(response, "total_tokens", 0)
                or (
                    int(getattr(response, "input_cache_hit", 0) or 0)
                    + int(getattr(response, "input_cache_miss", 0) or 0)
                    + int(getattr(response, "output_tokens", 0) or 0)
                )
            )

    normalized_calls: list[dict[str, Any]] = []
    for tc in raw_tool_calls:
        if isinstance(tc, dict):
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
            name = str(fn.get("name") or tc.get("name") or "")
            args = fn.get("arguments") if "arguments" in fn else tc.get("arguments", {})
        else:
            fn = getattr(tc, "function", tc)
            name = str(getattr(fn, "name", "") or "")
            args = getattr(fn, "arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        if name:
            normalized_calls.append({"name": name, "arguments": args})

    return content, normalized_calls, tokens


def _parse_json_from_content(content: str) -> dict[str, Any] | None:
    if not content:
        return None
    stripped = content.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", stripped)
        if match:
            try:
                obj = json.loads(match.group(0))
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
    return None


class HybridBrowserExecutor:
    """Orchestrates L1 deterministic extraction, L2 semantic batch form fill, L3 visual CUA, and HITL."""

    def __init__(
        self,
        runner: EgoBrowserRunner,
        space_manager: TaskSpaceManager,
        *,
        llm_gateway: LLMGatewayProtocol | None = None,
        pii_scrubber: PIIScrubberProtocol | None = None,
        screenshots_dir: Path | str | None = None,
        control_state: Any | None = None,
    ) -> None:
        self.runner = runner
        self.space_manager = space_manager
        self.llm_gateway = llm_gateway
        self.pii_scrubber = pii_scrubber
        self.screenshots_dir = (
            Path(screenshots_dir)
            if screenshots_dir is not None
            else default_runtime_dir() / "screenshots"
        )
        self.control_state = control_state

    def _allocate_live_screenshot(self, prefix: str = "live") -> str | None:
        if self.control_state is None:
            return None
        try:
            return self.control_state.allocate_live_screenshot_path(prefix=prefix).as_posix()
        except Exception:
            return None

    async def capture_live_screenshot(
        self,
        *,
        space_id: int,
        page_label: str = "p1",
        space_name: str = "autoresume-live",
    ) -> BrowserActionResult:
        """Capture a fresh PNG screenshot of an agent-owned Ego Lite page without stealing user control."""
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        shot_path = (
            self.control_state.allocate_live_screenshot_path(prefix="live")
            if self.control_state is not None
            else (self.screenshots_dir / f"live_{uuid.uuid4().hex[:12]}.png").resolve()
        )
        script = """
const spaces = await listTaskSpaces();
const entry = spaces.find((s) => (s.id ?? s.spaceId) === INPUT.spaceId);
if (!entry) {
  emitResult({ ok: false, error: `TaskSpace ${INPUT.spaceId} 不存在或已关闭` });
} else if (entry.ownership === "agentDelegatedToUser" || entry.ownership === "user") {
  emitResult({
    ok: false,
    spaceId: INPUT.spaceId,
    error: "当前页面正由人工接管，不主动打断浏览器操作。",
    data: { ownership: entry.ownership, skippedBecauseHandedOff: true },
  });
} else {
  const task = await taskSpace(INPUT.spaceId);
  const managedPages = await task.pages();
  let page = null;
  if (INPUT.preferredPageLabel && managedPages.some((p) => p.label === INPUT.preferredPageLabel)) {
    page = task.page(INPUT.preferredPageLabel);
  } else if (managedPages.length > 0) {
    page = managedPages[0];
  }
  if (!page) {
    emitResult({ ok: false, spaceId: task.spaceId, error: "当前 TaskSpace 暂无可截图的托管页面" });
  } else {
    let savedPath = null;
    try {
      savedPath = await page.screenshot({ path: INPUT.screenshotPath });
    } catch (_err) {
      savedPath = await page.screenshot({ path: INPUT.screenshotPath });
    }
    emitResult({
      ok: true,
      spaceId: task.spaceId,
      pageLabel: page.label,
      url: await page.url(),
      data: { screenshotPath: savedPath || INPUT.screenshotPath },
    });
  }
}
"""
        res = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": page_label,
                "screenshotPath": shot_path.as_posix(),
            },
            timeout_sec=20.0,
            track_control=False,
            bypass_control_gate=True,
        )
        if res.success and self.control_state is not None:
            actual = res.data.get("screenshotPath") or shot_path
            await self.control_state.record_screenshot(actual)
        return res

    async def extract_l1(
        self,
        *,
        url: str,
        eval_js: str,
        eval_arg: dict[str, Any] | None = None,
        last_dom_hash: str | None = None,
        space_name: str = "autoresume-scan",
        space_id: int | None = None,
        preferred_page_label: str = "p1",
        wait_selector: str | None = None,
        wait_timeout_ms: int = 8000,
        fetch_request: dict[str, Any] | None = None,
        capture_screenshot: bool = False,
        purpose: str = "scan",
        action_label: str | None = None,
        owned_space_only: bool = False,
    ) -> BrowserActionResult:
        """L1 Deterministic extractor: bulk DOM evaluation / same-origin fetch + SHA-256 diff hash.

        Returns `status="no_change"` with `llm_tokens_used=0` when content hash matches `last_dom_hash`.
        Immediately hands off via `task.handOff()` if CAPTCHA/login/2FA is detected.
        """
        effective_space_id = space_id
        if effective_space_id is None and purpose:
            cached = self.space_manager.get_cached_space(purpose=purpose)
            if cached and cached.is_active:
                effective_space_id = cached.space_id

        screenshot_target: str | None = None
        if capture_screenshot:
            self.screenshots_dir.mkdir(parents=True, exist_ok=True)
            shot_file = (self.screenshots_dir / f"l1_{uuid.uuid4().hex[:12]}.png").resolve()
            screenshot_target = shot_file.as_posix()
        elif self.control_state is not None and not owned_space_only:
            screenshot_target = self._allocate_live_screenshot("live")

        script = (
            (RESOLVE_OWNED_SCAN_JS if owned_space_only else RESOLVE_SPACE_AND_PAGE_JS)
            + IN_PAGE_HITL_DETECTOR_JS
            + f"""
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

if (INPUT.url) {{
  const currentUrl = await page.url();
  if (resolved.initialTab && currentUrl !== resolved.initialTab) throw Error("巡检窗口已切换页面");
  if (!currentUrl || currentUrl === "about:blank" || resolved.initialTab ||
      (!INPUT.ownedSpaceOnly && currentUrl !== INPUT.url)) {{
    await page.goto(INPUT.url, {{ waitUntil: "domcontentloaded", timeout: 30000 }});
  }}
}}

const hitlGate = await detectHitlGateInPage(page);
if (hitlGate) {{
  let hitlScreenshotPath = null;
  if (INPUT.screenshotPath) {{
    try {{
      hitlScreenshotPath = await page.screenshot({{ path: INPUT.screenshotPath }});
    }} catch (_e) {{
      hitlScreenshotPath = null;
    }}
  }}
  const hitlSpaceId = task.spaceId;
  const hitlPageLabel = page.label;
  await task.handOff();
  emitResult({{
    ok: true,
    spaceId: hitlSpaceId,
    pageLabel: hitlPageLabel,
    url: hitlGate.url,
    data: {{ hitlGate, screenshotPath: hitlScreenshotPath }},
  }});
}} else {{
  if (INPUT.waitSelector) {{
    try {{
      await page.waitForSelector(INPUT.waitSelector, {{ state: "visible", timeout: INPUT.waitTimeoutMs ?? 8000 }});
    }} catch (_e) {{
      // Proceed to evaluate even if optional selector wait timed out
    }}
  }}

  let fetchData = null;
  if (INPUT.fetchRequest && INPUT.fetchRequest.url) {{
    fetchData = await page.fetch(INPUT.fetchRequest.url, INPUT.fetchRequest.options ?? {{}});
  }}

  const evalResult = await page.evaluate(({eval_js}), INPUT.evalArg ?? {{}});
  let screenshotPath = null;
  if (INPUT.screenshotPath) {{
    try {{
      screenshotPath = await page.screenshot({{ path: INPUT.screenshotPath }});
    }} catch (_err) {{
      try {{
        screenshotPath = await page.screenshot({{ path: INPUT.screenshotPath }});
      }} catch (_retryErr) {{
        screenshotPath = null;
      }}
    }}
  }}

  const finalUrl = await page.url();
  emitResult({{
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: {{
      extracted: evalResult,
      fetchData,
      screenshotPath,
    }},
  }});
}}
"""
        )

        result = await self.runner.run_script(
            script,
            payload={
                "spaceId": effective_space_id,
                "spaceName": space_name,
                "ownedSpaceOnly": owned_space_only,
                "preferredPageLabel": preferred_page_label,
                "url": url,
                "waitSelector": wait_selector,
                "waitTimeoutMs": wait_timeout_ms,
                "evalArg": eval_arg or {},
                "fetchRequest": fetch_request,
                "screenshotPath": screenshot_target,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=action_label or "正在读取目标页面结构化数据",
            site_url=url,
            tier="L1",
        )

        result.tier = "L1"
        result.llm_tokens_used = 0

        if not result.success:
            return result

        if result.space_id is not None:
            cached = self.space_manager.get_cached_space(space_id=result.space_id)
            if cached is not None:
                cached.current_url = result.url or cached.current_url
                if result.page_label:
                    cached.active_page_label = result.page_label

        hitl_gate = result.data.get("hitlGate")
        if isinstance(hitl_gate, dict):
            hitl = HitlRequest(
                reason=hitl_gate.get("reason", "manual_intervention"),
                message=str(hitl_gate.get("message") or "需要人工接管操作。"),
                space_id=result.space_id,
                page_label=result.page_label,
                url=str(hitl_gate.get("url") or result.url),
                detected_signals=list(hitl_gate.get("signals") or []),
                requires_resume=True,
            )
            return BrowserActionResult(
                success=True,
                status="awaiting_human",
                tier="HITL",
                space_id=result.space_id,
                page_label=result.page_label,
                url=hitl.url,
                hitl=hitl,
                data=result.data,
                llm_tokens_used=0,
                duration_ms=result.duration_ms,
                stdout_snippet=result.stdout_snippet,
            )

        extracted = result.data.get("extracted")
        hash_source = extracted
        if isinstance(extracted, dict) and "hash_payload" in extracted:
            hash_source = extracted["hash_payload"]
        dom_hash = normalize_dom_hash(hash_source)
        result.dom_hash = dom_hash

        if last_dom_hash and dom_hash == last_dom_hash:
            result.status = "no_change"
            return result

        result.status = "ok"
        return result

    async def capture_semantic_snapshot(
        self,
        *,
        url: str | None = None,
        space_name: str = "autoresume-portal",
        space_id: int | None = None,
        preferred_page_label: str = "p1",
        full_page: bool = True,
        action_label: str | None = None,
    ) -> BrowserActionResult:
        """Capture `page.snapshot()` (including `full_page` & visible iframe subtrees) with HITL check."""
        live_shot = self._allocate_live_screenshot("live")
        live_shot_js = (
            """
  let screenshotPath = null;
  if (INPUT.screenshotPath) {
    try {
      screenshotPath = await page.screenshot({ path: INPUT.screenshotPath });
    } catch (_e) {
      screenshotPath = null;
    }
  }
"""
            if live_shot
            else "  const screenshotPath = null;\n"
        )
        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

if (INPUT.url) {
  const cur = await page.url();
  if (!cur || cur === "about:blank" || cur !== INPUT.url) {
    await page.goto(INPUT.url, { waitUntil: "domcontentloaded", timeout: 30000 });
  }
}

const hitlGate = await detectHitlGateInPage(page);
if (hitlGate) {
  let hitlScreenshotPath = null;
  if (INPUT.screenshotPath) {
    try {
      hitlScreenshotPath = await page.screenshot({ path: INPUT.screenshotPath });
    } catch (_e) {
      hitlScreenshotPath = null;
    }
  }
  const hitlSpaceId = task.spaceId;
  const hitlPageLabel = page.label;
  await task.handOff();
  emitResult({
    ok: true,
    spaceId: hitlSpaceId,
    pageLabel: hitlPageLabel,
    url: hitlGate.url,
    data: { hitlGate, screenshotPath: hitlScreenshotPath },
  });
} else {
  const snapshotOpts = INPUT.fullPage ? { scope: "full_page" } : undefined;
  const mainSnapshot = String(await page.snapshot(snapshotOpts));
  const iframeSnapshots = [];
  const iframeMatches = [...mainSnapshot.matchAll(/iframe[^\\n]*?(@\\d+)/gi)].slice(0, 2);
  for (const m of iframeMatches) {
    const ref = m[1];
    try {
      const sub = String(await page.snapshot({ scope: "subtree", root: ref }));
      if (sub && sub.trim()) {
        iframeSnapshots.push({ root: ref, snapshot: sub });
      }
    } catch (_e) {
      // Cross-origin or unloaded iframe; skip cleanly
    }
  }
"""
            + live_shot_js
            + """
  const finalUrl = await page.url();
  const title = await page.title();
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: finalUrl,
    data: {
      title,
      snapshot: mainSnapshot,
      iframeSnapshots,
      screenshotPath,
    },
  });
}
"""
        )
        result = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": preferred_page_label,
                "url": url,
                "fullPage": full_page,
                "screenshotPath": live_shot,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label=action_label or "正在解析页面表单语义快照",
            site_url=url,
            tier="L2",
        )
        result.tier = "L2"

        if not result.success:
            return result

        hitl_gate = result.data.get("hitlGate")
        if isinstance(hitl_gate, dict):
            hitl = HitlRequest(
                reason=hitl_gate.get("reason", "manual_intervention"),
                message=str(hitl_gate.get("message") or "需要人工接管操作。"),
                space_id=result.space_id,
                page_label=result.page_label,
                url=str(hitl_gate.get("url") or result.url),
                detected_signals=list(hitl_gate.get("signals") or []),
            )
            result.status = "awaiting_human"
            result.tier = "HITL"
            result.hitl = hitl
            return result

        # Secondary Python-side CAPTCHA/login check on the snapshot text
        snapshot_text = str(result.data.get("snapshot") or "")
        py_hitl = detect_hitl_from_text(result.url, snapshot_text)
        if py_hitl is not None and result.space_id is not None:
            reason, msg, signals = py_hitl
            hitl = await self.space_manager.hand_off(
                space_id=result.space_id,
                reason=reason,
                message=msg,
                page_label=result.page_label,
                url=result.url,
                detected_signals=signals,
            )
            if self.control_state is not None:
                await self.control_state.mark_handed_off(
                    reason=reason,
                    message=msg,
                    space_id=result.space_id,
                    page_label=result.page_label,
                    url=result.url,
                    pii_scrubber=self.pii_scrubber,
                )
            result.status = "awaiting_human"
            result.tier = "HITL"
            result.hitl = hitl
        return result

    async def execute_batch_actions(
        self,
        *,
        space_id: int,
        page_label: str,
        actions: list[FormFillAction],
        resume_path: str | None = None,
        space_name: str = "autoresume-portal",
    ) -> BrowserActionResult:
        """Execute a batch of L2/L3 form actions inside a single transient `.mjs` script.

        Restores PII placeholders ONLY inside the temporary `.mjs` file, which `EgoBrowserRunner`
        wipes and deletes in `finally`. Never logs restored values.
        """
        posix_resume = Path(resume_path).resolve().as_posix() if resume_path else None

        serialized_actions: list[dict[str, Any]] = []
        for act in actions:
            item = act.model_dump()
            if act.action == "setInputFiles":
                if posix_resume:
                    item["value"] = [posix_resume]
                elif isinstance(act.value, str) and act.value:
                    item["value"] = [Path(act.value).resolve().as_posix()]
                elif isinstance(act.value, list):
                    item["value"] = [Path(v).resolve().as_posix() for v in act.value]
            serialized_actions.append(item)

        live_shot = self._allocate_live_screenshot("live")
        live_shot_tail = (
            """
let screenshotPath = null;
if (INPUT.screenshotPath) {
  try {
    screenshotPath = await page.screenshot({ path: INPUT.screenshotPath });
  } catch (_e) {
    screenshotPath = null;
  }
}
"""
            if live_shot
            else "const screenshotPath = null;\n"
        )
        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId ?? null,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

const filledLabels = [];
const failedActions = [];

for (const act of INPUT.actions) {
  try {
    if (act.action === "fill") {
      // Per ego-browser v2.2.1: fill() MUST NOT receive a `label` option
      await page.fill(act.selector, String(act.value ?? ""));
      filledLabels.push(act.field_label || act.selector);
    } else if (act.action === "selectOption") {
      const val = String(act.value ?? "");
      try {
        await page.selectOption(act.selector, { label: val });
      } catch (_e) {
        await page.selectOption(act.selector, val);
      }
      filledLabels.push(act.field_label || act.selector);
    } else if (act.action === "setInputFiles") {
      const files = Array.isArray(act.value) ? act.value : [String(act.value)];
      try {
        await page.setInputFiles(act.selector, files);
      } catch (_e) {
        const chooserPromise = page.waitForFileChooser({ timeout: 10000 });
        await page.click(act.selector, { label: "open resume upload chooser" });
        const chooser = await chooserPromise;
        const uploadRes = await chooser.setFiles(files);
        if (uploadRes && uploadRes.dialog) {
          await page.acceptDialog();
        }
      }
      filledLabels.push(act.field_label || "resume_upload");
    } else if (act.action === "click") {
      const opts = act.label ? { label: String(act.label) } : undefined;
      await page.click(act.selector, opts);
      filledLabels.push(act.field_label || act.label || act.selector);
    } else if (act.action === "press") {
      // Per ego-browser v2.2.1: press() MUST NOT receive a `label` option
      await page.press(act.selector, String(act.value ?? "Enter"));
      filledLabels.push(act.field_label || act.selector);
    } else if (act.action === "mouse_click") {
      await page.mouse.click(Number(act.x ?? 0), Number(act.y ?? 0), {
        label: String(act.label || "click visual control"),
      });
      filledLabels.push(act.field_label || act.label || "mouse_click");
    } else if (act.action === "mouse_wheel") {
      if (act.x !== null && act.x !== undefined && act.y !== null && act.y !== undefined) {
        await page.mouse.move(Number(act.x), Number(act.y), { label: "hover scroll region" });
      }
      await page.mouse.wheel(Number(act.delta_x ?? 0), Number(act.delta_y ?? 400), {
        label: String(act.label || "scroll custom panel"),
      });
      filledLabels.push(act.field_label || act.label || "mouse_wheel");
    } else if (act.action === "keyboard_paste") {
      // Per ego-browser v2.2.1: keyboard.* MUST NOT receive a `label` option
      await page.keyboard.paste(String(act.value ?? ""));
      filledLabels.push(act.field_label || "keyboard_paste");
    }
  } catch (err) {
    failedActions.push({
      selector: act.selector,
      field_label: act.field_label || "",
      action: act.action,
      error: err && err.message ? String(err.message) : String(err),
    });
  }
}

const hitlGate = await detectHitlGateInPage(page);
const finalUrl = await page.url();
"""
            + live_shot_tail
            + """
const doneSpaceId = task.spaceId;
const donePageLabel = page.label;
if (hitlGate) {
  await task.handOff();
}
emitResult({
  ok: true,
  spaceId: doneSpaceId,
  pageLabel: donePageLabel,
  url: hitlGate ? (hitlGate.url || finalUrl) : finalUrl,
  data: {
    filledLabels,
    failedActions,
    hitlGate,
    screenshotPath,
  },
});
"""
        )

        # restore_pii=True: restores {{PHONE}} etc. ONLY inside the temporary `.mjs` file
        res = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": page_label,
                "actions": serialized_actions,
                "screenshotPath": live_shot,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=True,
            action_label=f"正在批量执行 {len(serialized_actions)} 项表单填写操作",
            tier="L2",
        )
        res.tier = "L2"

        hitl_gate = res.data.get("hitlGate")
        if isinstance(hitl_gate, dict):
            res.status = "awaiting_human"
            res.tier = "HITL"
            res.hitl = HitlRequest(
                reason=hitl_gate.get("reason", "manual_intervention"),
                message=str(hitl_gate.get("message") or "需要人工接管操作。"),
                space_id=res.space_id or space_id,
                page_label=res.page_label or page_label,
                url=str(hitl_gate.get("url") or res.url),
                detected_signals=list(hitl_gate.get("signals") or []),
            )
        return res

    async def execute_visual_fallback(
        self,
        *,
        space_id: int,
        page_label: str,
        goal: str,
        profile: dict[str, Any],
        space_name: str = "autoresume-portal",
    ) -> BrowserActionResult:
        """L3 Visual CUA fallback: screenshot -> `deepseek-flash` Vision (`detail='high'`) -> mouse/keyboard."""
        if self.llm_gateway is None:
            return BrowserActionResult(
                success=False,
                status="error",
                tier="L3",
                space_id=space_id,
                page_label=page_label,
                error="LLM gateway is required for L3 visual fallback.",
            )

        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        shot_path = (self.screenshots_dir / f"l3_{uuid.uuid4().hex[:12]}.png").resolve()
        shot_posix = shot_path.as_posix()

        capture_script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;
const hitlGate = await detectHitlGateInPage(page);
if (hitlGate) {
  let hitlShot = null;
  try {
    hitlShot = await page.screenshot({ path: INPUT.screenshotPath });
  } catch (_e) {
    hitlShot = null;
  }
  const hitlSpaceId = task.spaceId;
  const hitlPageLabel = page.label;
  await task.handOff();
  emitResult({
    ok: true,
    spaceId: hitlSpaceId,
    pageLabel: hitlPageLabel,
    url: hitlGate.url,
    data: { hitlGate, screenshotPath: hitlShot },
  });
} else {
  let savedPath = null;
  try {
    savedPath = await page.screenshot({ path: INPUT.screenshotPath });
  } catch (_err) {
    // Per ego-browser v2.2.1: retry screenshot at most once on EGO_PAGE_UNRESPONSIVE
    savedPath = await page.screenshot({ path: INPUT.screenshotPath });
  }
  emitResult({
    ok: true,
    spaceId: task.spaceId,
    pageLabel: page.label,
    url: await page.url(),
    data: { screenshotPath: savedPath || INPUT.screenshotPath },
  });
}
"""
        )
        cap_res = await self.runner.run_script(
            capture_script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": page_label,
                "screenshotPath": shot_posix,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label="正在截取页面图像进行 L3 视觉定位",
            tier="L3",
        )
        if not cap_res.success:
            cap_res.tier = "L3"
            return cap_res

        if isinstance(cap_res.data.get("hitlGate"), dict):
            gate = cap_res.data["hitlGate"]
            return BrowserActionResult(
                success=True,
                status="awaiting_human",
                tier="HITL",
                space_id=cap_res.space_id or space_id,
                page_label=cap_res.page_label or page_label,
                url=str(gate.get("url") or cap_res.url),
                hitl=HitlRequest(
                    reason=gate.get("reason", "manual_intervention"),
                    message=str(gate.get("message") or "需要人工接管操作。"),
                    space_id=cap_res.space_id or space_id,
                    page_label=cap_res.page_label or page_label,
                    url=str(gate.get("url") or cap_res.url),
                    detected_signals=list(gate.get("signals") or []),
                ),
            )

        actual_shot = Path(str(cap_res.data.get("screenshotPath") or shot_path))
        image_b64 = ""
        if actual_shot.is_file():
            image_b64 = base64.b64encode(actual_shot.read_bytes()).decode("ascii")

        scrubbed_profile = scrub_profile_for_llm(profile, self.pii_scrubber)
        profile_json = json.dumps(scrubbed_profile, ensure_ascii=False, sort_keys=True)

        # Vision image_url MUST appear in user message (never assistant message) with detail="high"
        user_content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"Candidate PII-scrubbed profile:\n{profile_json}\n\n"
                    f"Current URL: {cap_res.url}\n"
                    f"Visual Goal: {goal}\n"
                    "Return JSON with keys `actions` (and optional `hitl_reason`, `hitl_message`)."
                ),
            }
        ]
        if image_b64:
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{image_b64}",
                        "detail": "high",
                    },
                }
            )

        llm_resp = await self.llm_gateway.chat(
            [
                {"role": "system", "content": L3_VISION_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            model="deepseek-flash",
            reasoning_effort="low",
            purpose="l3_visual_cua",
        )
        content, _, tokens = extract_llm_response(llm_resp)
        parsed = _parse_json_from_content(content) or {}

        # If Vision model spots a CAPTCHA/login gate, hand off immediately!
        if parsed.get("hitl_reason"):
            reason = parsed["hitl_reason"]
            if reason not in ("login", "captcha", "2fa", "pre_submit_confirm", "manual_intervention", "browser_prompt"):
                reason = "manual_intervention"
            hitl = await self.space_manager.hand_off(
                space_id=cap_res.space_id or space_id,
                reason=reason,
                message=str(parsed.get("hitl_message") or "视觉识别检测到人工验证或登录步骤，请在浏览器中完成操作后继续。"),
                page_label=cap_res.page_label or page_label,
                url=cap_res.url,
                screenshot_path=str(actual_shot) if actual_shot.is_file() else None,
                detected_signals=[f"vision:{reason}"],
            )
            if self.control_state is not None:
                await self.control_state.mark_handed_off(
                    reason=reason,
                    message=hitl.message,
                    space_id=cap_res.space_id or space_id,
                    page_label=cap_res.page_label or page_label,
                    url=cap_res.url,
                    screenshot_path=str(actual_shot) if actual_shot.is_file() else None,
                    pii_scrubber=self.pii_scrubber,
                )
            return BrowserActionResult(
                success=True,
                status="awaiting_human",
                tier="HITL",
                space_id=cap_res.space_id or space_id,
                page_label=cap_res.page_label or page_label,
                url=cap_res.url,
                hitl=hitl,
                llm_tokens_used=tokens,
            )

        raw_actions = parsed.get("actions") or []
        visual_actions: list[FormFillAction] = []
        for item in raw_actions:
            if not isinstance(item, dict):
                continue
            act_type = item.get("action")
            if act_type not in ("mouse_click", "mouse_wheel", "keyboard_paste"):
                continue
            visual_actions.append(
                FormFillAction(
                    action=act_type,
                    x=item.get("x"),
                    y=item.get("y"),
                    delta_x=item.get("delta_x"),
                    delta_y=item.get("delta_y"),
                    value=item.get("value"),
                    label=item.get("label"),
                    field_label=str(item.get("field_label") or item.get("label") or act_type),
                )
            )

        if not visual_actions:
            return BrowserActionResult(
                success=True,
                status="ok",
                tier="L3",
                space_id=cap_res.space_id or space_id,
                page_label=cap_res.page_label or page_label,
                url=cap_res.url,
                data={"screenshot_path": str(actual_shot), "executed": 0},
                llm_tokens_used=tokens,
            )

        exec_res = await self.execute_batch_actions(
            space_id=cap_res.space_id or space_id,
            page_label=cap_res.page_label or page_label,
            actions=visual_actions,
            space_name=space_name,
        )
        exec_res.tier = "HITL" if exec_res.status == "awaiting_human" else "L3"
        exec_res.llm_tokens_used = tokens
        exec_res.data["screenshot_path"] = str(actual_shot)
        return exec_res

    async def fill_form(
        self,
        *,
        url: str,
        profile: dict[str, Any],
        resume_path: str | None = None,
        require_submit_confirm: bool = True,
        max_rounds: int = 4,
        space_name: str = "autoresume-portal",
        space_id: int | None = None,
        ats_vendor: str | None = None,
    ) -> FormFillOutcome:
        """Execute multi-round L2 semantic batch form fill with L3 visual fallback and HITL gates."""
        if self.llm_gateway is None:
            return FormFillOutcome(
                status="error",
                portal_url=url,
                error="LLM gateway is not configured for L2 form filling.",
            )

        if self.control_state is not None:
            async with self.control_state.session(
                action="正在自动填写企业官网网申表单",
                url=url,
                tier="L2",
                space_name=space_name,
                space_id=space_id,
                pii_scrubber=self.pii_scrubber,
            ):
                return await self._fill_form_loop(
                    url=url,
                    profile=profile,
                    resume_path=resume_path,
                    require_submit_confirm=require_submit_confirm,
                    max_rounds=max_rounds,
                    space_name=space_name,
                    space_id=space_id,
                    ats_vendor=ats_vendor,
                )
        return await self._fill_form_loop(
            url=url,
            profile=profile,
            resume_path=resume_path,
            require_submit_confirm=require_submit_confirm,
            max_rounds=max_rounds,
            space_name=space_name,
            space_id=space_id,
            ats_vendor=ats_vendor,
        )

    async def _fill_form_loop(
        self,
        *,
        url: str,
        profile: dict[str, Any],
        resume_path: str | None = None,
        require_submit_confirm: bool = True,
        max_rounds: int = 4,
        space_name: str = "autoresume-portal",
        space_id: int | None = None,
        ats_vendor: str | None = None,
    ) -> FormFillOutcome:
        scrubbed_profile = scrub_profile_for_llm(profile, self.pii_scrubber)
        # Byte-stable profile block for Disk Context Caching across rounds
        stable_profile_block = (
            "CANDIDATE_PROFILE_JSON (PII-scrubbed; keep {{PLACEHOLDER}} tokens intact):\n"
            + json.dumps(scrubbed_profile, ensure_ascii=False, sort_keys=True)
            + f"\nHAS_RESUME_FILE: {'yes' if resume_path else 'no'}"
        )

        active_space_id = space_id
        active_page_label = "p1"
        detected_vendor = ats_vendor or detect_ats_vendor(url)
        filled_fields: list[str] = []
        skipped_fields: list[str] = []
        tier_used: Any = "L2"
        final_url = url

        for round_idx in range(1, max_rounds + 1):
            if self.control_state is not None:
                try:
                    await self.control_state.wait_if_paused()
                except Exception as stop_exc:
                    return FormFillOutcome(
                        status="error",
                        portal_url=url,
                        final_url=final_url,
                        ats_vendor=detected_vendor,
                        tier_used=tier_used,
                        filled_fields=filled_fields,
                        skipped_fields=skipped_fields,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx - 1,
                        error=str(stop_exc) or "Agent 控制已手动停止",
                    )
            snap_res = await self.capture_semantic_snapshot(
                url=url if round_idx == 1 else None,
                space_name=space_name,
                space_id=active_space_id,
                preferred_page_label=active_page_label,
                full_page=True,
                action_label=f"第 {round_idx} 轮：正在解析网申表单字段",
            )
            if snap_res.space_id is not None:
                active_space_id = snap_res.space_id
            if snap_res.page_label:
                active_page_label = snap_res.page_label
            if snap_res.url:
                final_url = snap_res.url

            if snap_res.status == "awaiting_human" and snap_res.hitl is not None:
                return FormFillOutcome(
                    status="awaiting_human",
                    portal_url=url,
                    final_url=final_url,
                    ats_vendor=detected_vendor,
                    tier_used="HITL",
                    filled_fields=filled_fields,
                    skipped_fields=skipped_fields,
                    hitl=snap_res.hitl,
                    space_id=active_space_id,
                    page_label=active_page_label,
                    rounds_executed=round_idx,
                    message=snap_res.hitl.message,
                )

            if not snap_res.success:
                return FormFillOutcome(
                    status="error",
                    portal_url=url,
                    final_url=final_url,
                    ats_vendor=detected_vendor,
                    tier_used=tier_used,
                    filled_fields=filled_fields,
                    space_id=active_space_id,
                    page_label=active_page_label,
                    rounds_executed=round_idx,
                    error=snap_res.error or "Failed to capture page snapshot",
                )

            snapshot_text = str(snap_res.data.get("snapshot") or "")
            iframe_snapshots = snap_res.data.get("iframeSnapshots") or []
            if detected_vendor == "generic":
                detected_vendor = detect_ats_vendor(final_url, snapshot_text)

            combined_snapshot = snapshot_text
            for frame in iframe_snapshots:
                if isinstance(frame, dict) and frame.get("snapshot"):
                    combined_snapshot += (
                        f"\n\n--- IFRAME SUBTREE ({frame.get('root', '')}) ---\n"
                        + str(frame["snapshot"])
                    )

            # If snapshot has no actionable DOM controls, escalate immediately to L3 visual fallback
            if not _ACTIONABLE_REF_RE.search(combined_snapshot) and active_space_id is not None:
                tier_used = "L3"
                vis_res = await self.execute_visual_fallback(
                    space_id=active_space_id,
                    page_label=active_page_label,
                    goal="Locate and fill visible career application form controls on this page.",
                    profile=profile,
                    space_name=space_name,
                )
                if vis_res.status == "awaiting_human" and vis_res.hitl is not None:
                    return FormFillOutcome(
                        status="awaiting_human",
                        portal_url=url,
                        final_url=vis_res.url or final_url,
                        ats_vendor=detected_vendor,
                        tier_used="HITL",
                        filled_fields=filled_fields,
                        hitl=vis_res.hitl,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx,
                        message=vis_res.hitl.message,
                    )
                filled_fields.extend(vis_res.data.get("filledLabels", []))
                continue

            safe_snapshot = combined_snapshot[:30000]
            if self.pii_scrubber is not None and hasattr(self.pii_scrubber, "scrub_text"):
                safe_snapshot = self.pii_scrubber.scrub_text(safe_snapshot)

            # Byte-stable message prefix: [System Prompt, Fixed Scrubbed Profile] + dynamic Round Snapshot
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": L2_FORM_SYSTEM_PROMPT},
                {"role": "user", "content": stable_profile_block},
                {
                    "role": "user",
                    "content": (
                        f"ATS_VENDOR: {detected_vendor}\n"
                        f"CURRENT_URL: {final_url}\n"
                        f"ROUND: {round_idx}/{max_rounds}\n"
                        f"ALREADY_FILLED_LABELS: {json.dumps(filled_fields, ensure_ascii=False)}\n\n"
                        f"PAGE_SNAPSHOT:\n{safe_snapshot}"
                    ),
                },
            ]

            if self.control_state is not None:
                await self.control_state.update_activity(
                    action=f"第 {round_idx} 轮：正在规划表单字段填写方案 (L2)",
                    url=final_url,
                    tier="L2",
                    append_log=False,
                    pii_scrubber=self.pii_scrubber,
                )

            llm_resp = await self.llm_gateway.chat(
                messages,
                model="deepseek-flash",
                reasoning_effort="low",
                tools=L2_FORM_TOOLS,
                parallel_tool_calls=True,
                purpose="l2_portal_form_fill",
            )
            content, tool_calls, _tokens = extract_llm_response(llm_resp)

            batch_actions: list[FormFillAction] = []
            missing_fields: list[MissingFieldPrompt] = []
            ready_submit_selector: str | None = None
            ready_summary = ""
            visual_goal: str | None = None

            for tc in tool_calls:
                name = tc["name"]
                args = tc["arguments"]
                if name == "fill_field":
                    batch_actions.append(
                        FormFillAction(
                            action="fill",
                            selector=str(args.get("selector") or ""),
                            value=str(args.get("value") or ""),
                            field_label=str(args.get("field_label") or ""),
                        )
                    )
                elif name == "select_option":
                    batch_actions.append(
                        FormFillAction(
                            action="selectOption",
                            selector=str(args.get("selector") or ""),
                            value=str(args.get("value") or ""),
                            field_label=str(args.get("field_label") or ""),
                        )
                    )
                elif name == "upload_file":
                    if resume_path:
                        batch_actions.append(
                            FormFillAction(
                                action="setInputFiles",
                                selector=str(args.get("selector") or ""),
                                value=resume_path,
                                field_label=str(args.get("field_label") or "附件简历"),
                            )
                        )
                    else:
                        missing_fields.append(
                            MissingFieldPrompt(
                                field_key="resume_file",
                                label=str(args.get("field_label") or "附件简历"),
                                category="basic",
                                field_type="file",
                                required=True,
                                selector=str(args.get("selector") or ""),
                            )
                        )
                elif name == "click_element":
                    batch_actions.append(
                        FormFillAction(
                            action="click",
                            selector=str(args.get("selector") or ""),
                            label=str(args.get("label") or "click form control"),
                            field_label=str(args.get("field_label") or args.get("label") or ""),
                        )
                    )
                elif name == "report_missing_field":
                    missing_fields.append(
                        MissingFieldPrompt(
                            field_key=str(args.get("field_key") or "custom_field"),
                            label=str(args.get("label") or args.get("field_key") or "必填项"),
                            category=args.get("category", "custom_qa"),
                            field_type=args.get("field_type", "text"),
                            required=bool(args.get("required", True)),
                            options=list(args.get("options") or []),
                            placeholder_hint=str(args.get("placeholder_hint") or ""),
                            is_pii=bool(args.get("is_pii", False)),
                            selector=str(args.get("selector") or ""),
                        )
                    )
                elif name == "mark_ready_to_submit":
                    ready_submit_selector = str(args.get("submit_selector") or "")
                    ready_summary = str(args.get("summary") or "")
                elif name == "request_visual_fallback":
                    visual_goal = str(args.get("goal") or args.get("reason") or "Operate custom control")

            # Fallback JSON content parser if model answered with plain JSON instead of tool calls
            if not tool_calls and content:
                parsed = _parse_json_from_content(content)
                if parsed:
                    for raw_act in parsed.get("actions") or []:
                        if isinstance(raw_act, dict) and raw_act.get("action"):
                            batch_actions.append(FormFillAction(**raw_act))
                    for raw_miss in parsed.get("missing_fields") or []:
                        if isinstance(raw_miss, dict) and raw_miss.get("field_key"):
                            missing_fields.append(MissingFieldPrompt(**raw_miss))
                    if parsed.get("ready_to_submit"):
                        ready_submit_selector = str(parsed.get("submit_selector") or "button[type='submit']")
                    if parsed.get("needs_visual_fallback"):
                        visual_goal = str(parsed.get("visual_goal") or "Operate custom form widget")

            # Execute any batch fill actions planned in this round FIRST before pausing on missing fields
            if batch_actions and active_space_id is not None:
                exec_res = await self.execute_batch_actions(
                    space_id=active_space_id,
                    page_label=active_page_label,
                    actions=batch_actions,
                    resume_path=resume_path,
                    space_name=space_name,
                )
                if exec_res.url:
                    final_url = exec_res.url
                filled_fields.extend(exec_res.data.get("filledLabels", []))
                for failed in exec_res.data.get("failedActions", []):
                    skipped_fields.append(
                        str(failed.get("field_label") or failed.get("selector") or "unknown")
                    )

                if exec_res.status == "awaiting_human" and exec_res.hitl is not None:
                    return FormFillOutcome(
                        status="awaiting_human",
                        portal_url=url,
                        final_url=final_url,
                        ats_vendor=detected_vendor,
                        tier_used="HITL",
                        filled_fields=filled_fields,
                        skipped_fields=skipped_fields,
                        hitl=exec_res.hitl,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx,
                        message=exec_res.hitl.message,
                    )

            # Pause cleanly if required fields are missing from resume + extended profile
            if missing_fields:
                if active_space_id is not None:
                    try:
                        await self.space_manager.hand_off(
                            space_id=active_space_id,
                            reason="manual_intervention",
                            message="表单存在简历与档案中缺失的必填项，请在左侧对话补充后继续自动填写。",
                            page_label=active_page_label,
                            url=final_url,
                        )
                    except Exception:
                        pass
                if self.control_state is not None:
                    await self.control_state.mark_handed_off(
                        reason="manual_intervention",
                        message="表单存在缺失必填项，请在左侧对话补充后点击继续。",
                        space_id=active_space_id,
                        page_label=active_page_label,
                        url=final_url,
                        pii_scrubber=self.pii_scrubber,
                    )
                return FormFillOutcome(
                    status="awaiting_missing_field",
                    portal_url=url,
                    final_url=final_url,
                    ats_vendor=detected_vendor,
                    tier_used=tier_used,
                    filled_fields=filled_fields,
                    skipped_fields=skipped_fields,
                    missing_fields=missing_fields,
                    space_id=active_space_id,
                    page_label=active_page_label,
                    rounds_executed=round_idx,
                    message="检测到表单存在简历与档案中缺失的必填项，请补充后继续自动填写。",
                )

            # Escalate to L3 visual fallback when explicitly requested
            if visual_goal and active_space_id is not None:
                tier_used = "L3"
                vis_res = await self.execute_visual_fallback(
                    space_id=active_space_id,
                    page_label=active_page_label,
                    goal=visual_goal,
                    profile=profile,
                    space_name=space_name,
                )
                if vis_res.status == "awaiting_human" and vis_res.hitl is not None:
                    return FormFillOutcome(
                        status="awaiting_human",
                        portal_url=url,
                        final_url=vis_res.url or final_url,
                        ats_vendor=detected_vendor,
                        tier_used="HITL",
                        filled_fields=filled_fields,
                        skipped_fields=skipped_fields,
                        hitl=vis_res.hitl,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx,
                        message=vis_res.hitl.message,
                    )
                filled_fields.extend(vis_res.data.get("filledLabels", []))
                continue

            # Pre-submit gate vs Trust mode auto-submit
            if ready_submit_selector and active_space_id is not None:
                if require_submit_confirm:
                    hitl = await self.space_manager.hand_off(
                        space_id=active_space_id,
                        reason="pre_submit_confirm",
                        message=(
                            ready_summary
                            or "官网网申表单已自动填写完成，当前停在提交前预览。请核对无误后手动提交，或在控制台点击「确认提交」。"
                        ),
                        page_label=active_page_label,
                        url=final_url,
                        detected_signals=[f"submit_selector:{ready_submit_selector}"],
                    )
                    if self.control_state is not None:
                        await self.control_state.mark_handed_off(
                            reason="pre_submit_confirm",
                            message=hitl.message,
                            space_id=active_space_id,
                            page_label=active_page_label,
                            url=final_url,
                            pii_scrubber=self.pii_scrubber,
                        )
                    return FormFillOutcome(
                        status="ready_to_submit",
                        portal_url=url,
                        final_url=final_url,
                        ats_vendor=detected_vendor,
                        tier_used=tier_used,
                        filled_fields=filled_fields,
                        skipped_fields=skipped_fields,
                        hitl=hitl,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx,
                        submitted=False,
                        message=hitl.message,
                    )

                submit_res = await self.confirm_submit(
                    space_id=active_space_id,
                    page_label=active_page_label,
                    submit_selector=ready_submit_selector,
                    space_name=space_name,
                )
                if submit_res.status == "awaiting_human" and submit_res.hitl is not None:
                    return FormFillOutcome(
                        status="awaiting_human",
                        portal_url=url,
                        final_url=submit_res.url or final_url,
                        ats_vendor=detected_vendor,
                        tier_used="HITL",
                        filled_fields=filled_fields,
                        skipped_fields=skipped_fields,
                        hitl=submit_res.hitl,
                        space_id=active_space_id,
                        page_label=active_page_label,
                        rounds_executed=round_idx,
                        submitted=False,
                        message=submit_res.hitl.message,
                    )
                return FormFillOutcome(
                    status="submitted" if submit_res.success else "error",
                    portal_url=url,
                    final_url=submit_res.url or final_url,
                    ats_vendor=detected_vendor,
                    tier_used=tier_used,
                    filled_fields=filled_fields,
                    skipped_fields=skipped_fields,
                    space_id=active_space_id,
                    page_label=active_page_label,
                    rounds_executed=round_idx,
                    submitted=submit_res.success,
                    progress_url=submit_res.url or final_url,
                    message="信任模式已自动完成提交。" if submit_res.success else "",
                    error=submit_res.error,
                )

            if not batch_actions:
                break

        return FormFillOutcome(
            status="partial",
            portal_url=url,
            final_url=final_url,
            ats_vendor=detected_vendor,
            tier_used=tier_used,
            filled_fields=filled_fields,
            skipped_fields=skipped_fields,
            space_id=active_space_id,
            page_label=active_page_label,
            rounds_executed=max_rounds,
            message="已尽力填写表单可见字段，但未定位到明确提交按钮，请检查页面状态。",
        )

    async def confirm_submit(
        self,
        *,
        space_id: int,
        page_label: str = "p1",
        submit_selector: str | None = None,
        space_name: str = "autoresume-portal",
    ) -> BrowserActionResult:
        """Click the final submit button after user approval (or in trust mode)."""
        candidate_selectors = (
            [submit_selector]
            if submit_selector
            else [
                "button[type='submit']",
                "text=提交申请",
                "text=立即投递",
                "text=提交",
            ]
        )
        live_shot = self._allocate_live_screenshot("live")
        script = (
            RESOLVE_SPACE_AND_PAGE_JS
            + IN_PAGE_HITL_DETECTOR_JS
            + """
const resolved = await resolveSpaceAndPage(
  INPUT.spaceId,
  INPUT.spaceName,
  INPUT.preferredPageLabel ?? "p1",
);
const task = resolved.task;
const page = resolved.page;

let clickedSubmit = false;
let lastClickErr = null;
for (const sel of INPUT.submitSelectors) {
  try {
    await page.click(sel, { label: "submit application form" });
    clickedSubmit = true;
    break;
  } catch (err) {
    lastClickErr = err;
  }
}
if (!clickedSubmit) {
  throw lastClickErr || new Error("未找到可点击的提交按钮");
}
await page.waitForTimeout(1500);

const hitlGate = await detectHitlGateInPage(page);
const finalUrl = await page.url();
let screenshotPath = null;
if (INPUT.screenshotPath) {
  try {
    screenshotPath = await page.screenshot({ path: INPUT.screenshotPath });
  } catch (_e) {
    screenshotPath = null;
  }
}
const doneSpaceId = task.spaceId;
const donePageLabel = page.label;
if (hitlGate) {
  await task.handOff();
}
emitResult({
  ok: true,
  spaceId: doneSpaceId,
  pageLabel: donePageLabel,
  url: hitlGate ? (hitlGate.url || finalUrl) : finalUrl,
  data: { submitted: !hitlGate, hitlGate, screenshotPath },
});
"""
        )
        res = await self.runner.run_script(
            script,
            payload={
                "spaceId": space_id,
                "spaceName": space_name,
                "preferredPageLabel": page_label,
                "submitSelectors": candidate_selectors,
                "screenshotPath": live_shot,
            },
            pii_scrubber=self.pii_scrubber,
            restore_pii=False,
            action_label="正在提交官网网申表单",
            tier="L2",
        )
        if isinstance(res.data.get("hitlGate"), dict):
            gate = res.data["hitlGate"]
            res.status = "awaiting_human"
            res.tier = "HITL"
            res.hitl = HitlRequest(
                reason=gate.get("reason", "captcha"),
                message=str(gate.get("message") or "提交过程中触发安全验证，请在浏览器完成操作。"),
                space_id=res.space_id or space_id,
                page_label=res.page_label or page_label,
                url=str(gate.get("url") or res.url),
                detected_signals=list(gate.get("signals") or []),
            )
        return res


__all__ = [
    "HybridBrowserExecutor",
    "IN_PAGE_HITL_DETECTOR_JS",
    "L2_FORM_SYSTEM_PROMPT",
    "L2_FORM_TOOLS",
    "L3_VISION_SYSTEM_PROMPT",
    "detect_ats_vendor",
    "detect_hitl_from_text",
    "extract_llm_response",
    "scrub_profile_for_llm",
]
