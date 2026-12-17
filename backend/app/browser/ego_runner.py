"""Windows-safe ego-browser (Ego Lite v2.2.1) runner.

Key invariants (per docs/design.md & ego-browser skill v2.2.1):
- Writes UTF-8 (no BOM) `.mjs` scripts to `.runtime/ego_scripts/<run_id>.mjs`.
- Embeds JSON input payload directly inside the script (never relies on process.env or cwd).
- Executes via `ego-browser nodejs -e "await import('file:///...')"`, avoiding PowerShell
  quoting / non-ASCII corruption on Windows.
- Restores PII placeholders ONLY locally right before writing the transient `.mjs` file,
  and unconditionally deletes the temporary `.mjs` file in a `finally` block.
- Extracts structured output using the `__AUTORESUME_RESULT__` stdout marker so noisy
  browser/CLI logs never corrupt JSON parsing.
- Enforces strict compliance with the documented `ego-browser` v2.2.1 API surface:
  rejects Playwright-only methods (`locator`, `getByRole`, `route`, etc.) and forbids
  `egoAutomated.disable`.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from app.browser.contracts import BrowserActionResult

logger = logging.getLogger(__name__)

RESULT_MARKER = "__AUTORESUME_RESULT__"
EGO_NOTICE_MARKER = "[ego-browser:notice]"

# Strict compliance checks against ego-browser v2.2.1 API rules
_FORBIDDEN_SCRIPT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Playwright locator() is not supported by ego-browser", re.compile(r"\.locator\s*\(")),
    ("Playwright getByRole() is not supported by ego-browser", re.compile(r"\.getByRole\s*\(")),
    ("Playwright getByText() is not supported by ego-browser", re.compile(r"\.getByText\s*\(")),
    ("Playwright getByLabel() is not supported by ego-browser", re.compile(r"\.getByLabel\s*\(")),
    (
        "Playwright getByPlaceholder() is not supported by ego-browser",
        re.compile(r"\.getByPlaceholder\s*\("),
    ),
    ("Playwright getByTestId() is not supported by ego-browser", re.compile(r"\.getByTestId\s*\(")),
    ("Playwright route() is not supported by ego-browser", re.compile(r"\.route\s*\(")),
    ("Playwright context() is not supported by ego-browser", re.compile(r"\.context\s*\(")),
    ("Importing playwright is forbidden", re.compile(r"""['"]playwright['"]""")),
    (
        "Disabling automation stealth via egoAutomated.disable is forbidden",
        re.compile(r"egoAutomated\.disable"),
    ),
)

# Defense-in-depth regexes to ensure raw PII never leaks into stdout_snippet or error messages
_CN_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_CN_ID_RE = re.compile(r"(?<!\d)(\d{4})\d{10}(\d{3}[\dXx])(?!\d)")
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]{1,2})[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


class ScriptComplianceError(ValueError):
    """Raised when a generated ego-browser script violates v2.2.1 API or safety rules."""


def default_runtime_dir() -> Path:
    """Resolve `<repo>/.runtime` directory cleanly regardless of current working directory."""
    # backend/app/browser/ego_runner.py -> parents[3] is repo root
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / ".runtime"


def normalize_dom_hash(content: Any) -> str:
    """Compute deterministic SHA-256 hash of normalized DOM text or JSON structure.

    Used by L1 deterministic scanners to skip LLM calls (0 tokens) when page content
    has not meaningfully changed.
    """
    if content is None:
        normalized = ""
    elif isinstance(content, str):
        # Collapse whitespace runs so benign formatting changes do not bust hashes
        normalized = re.sub(r"\s+", " ", content).strip()
    else:
        normalized = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def mask_sensitive_text(text: str, pii_scrubber: Any | None = None) -> str:
    """Scrub or mask potential PII from log/stdout/error snippets before returning or logging."""
    if not text:
        return ""
    masked = text
    if pii_scrubber is not None:
        for method_name in ("mask_text", "mask_for_display", "scrub_text", "scrub"):
            if hasattr(pii_scrubber, method_name):
                try:
                    masked = getattr(pii_scrubber, method_name)(masked)
                    break
                except Exception:
                    pass

    # Defense-in-depth regex masking for raw Chinese mobile numbers, ID cards, and emails
    masked = _CN_PHONE_RE.sub(r"\1****\2", masked)
    masked = _CN_ID_RE.sub(r"\1**********\2", masked)
    masked = _EMAIL_RE.sub(r"\1***\2", masked)
    return masked


def restore_pii_in_value(value: Any, pii_scrubber: Any | None) -> Any:
    """Recursively restore PII placeholders inside a JSON-serializable payload.

    Called ONLY immediately before writing a transient local `.mjs` script.
    """
    if pii_scrubber is None:
        return value

    if isinstance(value, (dict, list)) and hasattr(pii_scrubber, "restore_data"):
        try:
            return pii_scrubber.restore_data(value)
        except Exception:
            pass

    def _restore_str(text: str) -> str:
        if hasattr(pii_scrubber, "restore_text"):
            return str(pii_scrubber.restore_text(text))
        if hasattr(pii_scrubber, "restore"):
            return str(pii_scrubber.restore(text))
        return text

    if isinstance(value, str):
        return _restore_str(value)
    if isinstance(value, list):
        return [restore_pii_in_value(item, pii_scrubber) for item in value]
    if isinstance(value, tuple):
        return [restore_pii_in_value(item, pii_scrubber) for item in value]
    if isinstance(value, dict):
        return {k: restore_pii_in_value(v, pii_scrubber) for k, v in value.items()}
    return value


def validate_script_compliance(script_source: str) -> None:
    """Validate that an ego-browser `.mjs` script adheres to v2.2.1 API & safety rules."""
    for reason, pattern in _FORBIDDEN_SCRIPT_PATTERNS:
        if pattern.search(script_source):
            raise ScriptComplianceError(reason)


def path_to_file_url(path: Path) -> str:
    """Convert an absolute filesystem Path into a forward-slash `file:///` URI safe for ESM import."""
    resolved = path.resolve()
    uri = resolved.as_uri()
    # Escape single quotes so `await import('...')` stays syntactically valid
    return uri.replace("'", "%27")


def parse_structured_stdout(stdout: str, stderr: str = "") -> tuple[dict[str, Any] | None, str | None]:
    """Extract the last `__AUTORESUME_RESULT__<json>` payload and optional ego notice from stdout/stderr.

    Note: On Windows, `ego-browser.exe nodejs` routes `console.log()` output to `stderr`,
    so both streams MUST be scanned (preferring stdout when both contain markers).
    """
    parsed: dict[str, Any] | None = None
    notice_lines: list[str] = []

    def _scan(text: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = None
        for line in text.splitlines():
            stripped = line.strip()
            if EGO_NOTICE_MARKER in stripped and stripped not in notice_lines:
                notice_lines.append(stripped)
            marker_idx = line.find(RESULT_MARKER)
            if marker_idx != -1:
                json_part = line[marker_idx + len(RESULT_MARKER) :].strip()
                try:
                    candidate = json.loads(json_part)
                    if isinstance(candidate, dict):
                        found = candidate
                except json.JSONDecodeError:
                    continue
        return found

    if stdout:
        parsed = _scan(stdout)
    if stderr:
        stderr_parsed = _scan(stderr)
        if parsed is None:
            parsed = stderr_parsed

    notice = "\n".join(notice_lines) if notice_lines else None
    return parsed, notice


def _windows_registry_path_entries() -> list[str]:
    """Read Windows User & System Registry PATH entries so older shells find newly installed Ego Lite."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    entries: list[str] = []
    locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    )
    for root, subkey in locations:
        try:
            with winreg.OpenKey(root, subkey) as key:
                raw_val, _ = winreg.QueryValueEx(key, "Path")
                if isinstance(raw_val, str) and raw_val.strip():
                    for part in raw_val.split(os.pathsep):
                        cleaned = os.path.expandvars(part.strip().strip('"'))
                        if cleaned:
                            entries.append(cleaned)
        except OSError:
            continue
    return entries


def build_ego_search_path() -> str:
    """Build an augmented PATH that includes standard Ego Lite install dirs and Windows Registry PATH."""
    home = Path.home()
    candidates: list[str] = [
        str(home / ".local" / "share" / "ego" / "active_version_dir"),
        str(home / ".local" / "bin"),
    ]
    env_path = os.environ.get("PATH", "")
    if env_path:
        candidates.extend(p.strip().strip('"') for p in env_path.split(os.pathsep) if p.strip())
    candidates.extend(_windows_registry_path_entries())

    deduped: list[str] = []
    seen: set[str] = set()
    for raw_dir in candidates:
        norm_key = os.path.normcase(os.path.normpath(raw_dir))
        if norm_key not in seen:
            seen.add(norm_key)
            deduped.append(raw_dir)
    return os.pathsep.join(deduped)


class EgoBrowserRunner:
    """Executes self-contained UTF-8 `.mjs` scripts through `ego-browser nodejs`."""

    def __init__(
        self,
        scripts_dir: Path | str | None = None,
        *,
        executable: str = "ego-browser",
        default_timeout_sec: float = 90.0,
        control_state: Any | None = None,
    ) -> None:
        self.scripts_dir = (
            Path(scripts_dir)
            if scripts_dir is not None
            else default_runtime_dir() / "ego_scripts"
        )
        self.executable = executable
        self.default_timeout_sec = default_timeout_sec
        self.control_state = control_state

    def _find_executable_path(self) -> str | None:
        """Locate `ego-browser` across standard Ego Lite dirs, process PATH, and Windows Registry PATH."""
        exe_path = Path(self.executable)
        if exe_path.is_file():
            return str(exe_path)

        search_path = build_ego_search_path()
        resolved = shutil.which(self.executable, path=search_path)
        if not resolved:
            return None

        resolved_path = Path(resolved)
        if os.name == "nt" and resolved_path.suffix.lower() in {".cmd", ".bat"}:
            # Standard Ego Lite Windows install layout: ~/.local/bin/ego-browser.cmd ->
            # ~/.local/share/ego/active_version_dir/ego-browser.exe
            candidate_exe = (
                resolved_path.parent.parent
                / "share"
                / "ego"
                / "active_version_dir"
                / "ego-browser.exe"
            )
            if candidate_exe.is_file():
                return str(candidate_exe)
        return resolved

    def _resolve_executable(self) -> str:
        """Resolve `ego-browser` on Windows while avoiding `.cmd` `%`-expansion hazards when possible."""
        return self._find_executable_path() or self.executable

    async def is_available(self) -> tuple[bool, str]:
        """Check whether the `ego-browser` CLI is installed without launching any tabs."""
        exe = self._find_executable_path()
        if not exe:
            return (
                False,
                f"CLI '{self.executable}' not found in PATH or ~/.local/share/ego/active_version_dir",
            )

        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        except FileNotFoundError:
            return False, f"CLI '{self.executable}' executable not found"
        except asyncio.TimeoutError:
            return False, "ego-browser --version timed out"
        except Exception as exc:
            return False, f"ego-browser availability check failed: {exc}"

        combined = "\n".join(
            part
            for part in (
                stdout_bytes.decode("utf-8", errors="replace").strip(),
                stderr_bytes.decode("utf-8", errors="replace").strip(),
            )
            if part
        )
        first_line = combined.splitlines()[0].strip() if combined else ""
        if proc.returncode == 0 or "ego-browser" in combined.lower():
            return True, first_line or "ego-browser available"
        return False, first_line or f"ego-browser exited with code {proc.returncode}"

    def build_script_source(
        self,
        script_body: str,
        *,
        payload: dict[str, Any] | None = None,
        pii_scrubber: Any | None = None,
        restore_pii: bool = False,
    ) -> str:
        """Assemble a complete UTF-8 ESM `.mjs` module with embedded JSON input and result helper."""
        validate_script_compliance(script_body)

        payload_copy = copy.deepcopy(payload) if payload is not None else {}
        if restore_pii and pii_scrubber is not None:
            payload_copy = restore_pii_in_value(payload_copy, pii_scrubber)

        # Escape </script> / U+2028 / U+2029 just in case of arbitrary scraped strings
        serialized_input = (
            json.dumps(payload_copy, ensure_ascii=False)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

        # Top-level await is native in ego-browser ESM; never wrap in an async IIFE.
        return (
            "// AutoResume generated ego-browser v2.2.1 script (UTF-8, no BOM)\n"
            f"const __AUTORESUME_MARKER__ = {json.dumps(RESULT_MARKER)};\n"
            f"const INPUT = {serialized_input};\n"
            "function emitResult(resultObj) {\n"
            "  console.log(__AUTORESUME_MARKER__ + JSON.stringify(resultObj));\n"
            "}\n"
            "try {\n"
            f"{script_body}\n"
            "} catch (err) {\n"
            "  emitResult({\n"
            "    ok: false,\n"
            "    error: err && err.message ? String(err.message) : String(err),\n"
            "    errorCode: err && err.code ? String(err.code) : null,\n"
            "  });\n"
            "}\n"
        )

    async def run_script(
        self,
        script_body: str,
        *,
        payload: dict[str, Any] | None = None,
        pii_scrubber: Any | None = None,
        restore_pii: bool = False,
        timeout_sec: float | None = None,
        run_id: str | None = None,
        action_label: str | None = None,
        site_url: str | None = None,
        tier: str | None = None,
        track_control: bool = True,
        bypass_control_gate: bool = False,
    ) -> BrowserActionResult:
        """Write a temporary UTF-8 `.mjs` script, run it via `ego-browser nodejs`, and clean it up."""
        started = time.monotonic()
        effective_timeout = timeout_sec if timeout_sec is not None else self.default_timeout_sec
        safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "", run_id or uuid.uuid4().hex[:16]) or uuid.uuid4().hex[:16]

        ctrl = self.control_state if track_control else None
        step_id: str | None = None
        if ctrl is not None and not bypass_control_gate:
            try:
                await ctrl.wait_if_paused()
            except Exception as stop_exc:
                return BrowserActionResult(
                    success=False,
                    status="error",
                    error=str(stop_exc) or "Agent 控制已手动停止",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )

        try:
            source = self.build_script_source(
                script_body,
                payload=payload,
                pii_scrubber=pii_scrubber,
                restore_pii=restore_pii,
            )
        except ScriptComplianceError as exc:
            return BrowserActionResult(
                success=False,
                status="error",
                error=f"Script compliance violation: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        if ctrl is not None:
            payload_dict = payload if isinstance(payload, dict) else {}
            inferred_url = site_url or str(
                payload_dict.get("url")
                or payload_dict.get("jobUrl")
                or payload_dict.get("chatUrl")
                or ""
            )
            inferred_space_name = str(payload_dict.get("spaceName") or "")
            raw_sid = payload_dict.get("spaceId")
            inferred_sid = int(raw_sid) if isinstance(raw_sid, int) else None
            step_id = await ctrl.begin_step(
                action=action_label or "正在操控 Ego Lite 执行页面操作",
                url=inferred_url,
                space_id=inferred_sid,
                space_name=inferred_space_name,
                page_label=payload_dict.get("preferredPageLabel"),
                tier=tier,
                pii_scrubber=pii_scrubber,
            )

        self.scripts_dir.mkdir(parents=True, exist_ok=True)
        script_path = (self.scripts_dir / f"{safe_run_id}.mjs").resolve()
        proc: asyncio.subprocess.Process | None = None

        try:
            # Explicit UTF-8 without BOM (never utf-8-sig or ANSI)
            script_path.write_text(source, encoding="utf-8", newline="\n")
            file_url = path_to_file_url(script_path)
            import_expr = f"await import('{file_url}')"
            exe = self._resolve_executable()

            proc = await asyncio.create_subprocess_exec(
                exe,
                "nodejs",
                "-e",
                import_expr,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            if ctrl is not None:
                ctrl.register_process(proc)

            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=effective_timeout,
                )
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.communicate()
                except Exception:
                    pass
                res = BrowserActionResult(
                    success=False,
                    status="error",
                    error=f"ego-browser script timed out after {effective_timeout:.1f}s",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                if ctrl is not None and step_id is not None:
                    await ctrl.finish_step(
                        step_id,
                        status="error",
                        detail=res.error or "",
                        duration_ms=res.duration_ms,
                        pii_scrubber=pii_scrubber,
                    )
                return res
        except asyncio.CancelledError:
            # A passive wait deliberately bypasses control tracking. Reap only
            # this invocation's CLI child when its scope is revoked.
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
            raise
        except FileNotFoundError:
            res = BrowserActionResult(
                success=False,
                status="unavailable",
                error=f"ego-browser executable '{self.executable}' is not installed or not in PATH",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            if ctrl is not None and step_id is not None:
                await ctrl.finish_step(
                    step_id,
                    status="error",
                    detail=res.error or "",
                    duration_ms=res.duration_ms,
                    pii_scrubber=pii_scrubber,
                )
            return res
        except Exception as exc:
            res = BrowserActionResult(
                success=False,
                status="error",
                error=mask_sensitive_text(f"Failed to run ego-browser script: {exc}", pii_scrubber),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            if ctrl is not None and step_id is not None:
                await ctrl.finish_step(
                    step_id,
                    status="error",
                    detail=res.error or "",
                    duration_ms=res.duration_ms,
                    pii_scrubber=pii_scrubber,
                )
            return res
        finally:
            if ctrl is not None and proc is not None:
                ctrl.unregister_process(proc)
            # Always clean up temporary `.mjs` files (especially when they contain restored PII)
            self._secure_delete_script(script_path)

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")

        parsed, ego_notice = parse_structured_stdout(stdout_text, stderr_text)
        snippet_source = stdout_text if stdout_text.strip() else stderr_text
        safe_snippet = mask_sensitive_text(snippet_source[-800:], pii_scrubber)

        if parsed is None:
            interrupted_by_handoff = ctrl is not None and ctrl.status == "handed_off"
            interrupted_by_stop = ctrl is not None and ctrl.is_stopped
            if interrupted_by_handoff:
                err_text = "用户已一键接管 Ego Lite 浏览器，当前步骤已安全中断。"
                step_status = "handed_off"
            elif interrupted_by_stop:
                err_text = "用户已手动停止 Agent 操控。"
                step_status = "stopped"
            else:
                raw_err = stderr_text.strip() or stdout_text.strip() or f"Process exited with code {proc.returncode}"
                err_text = mask_sensitive_text(
                    f"Missing {RESULT_MARKER} JSON marker (exit={proc.returncode}): {raw_err[:500]}",
                    pii_scrubber,
                )
                step_status = "error"

            res = BrowserActionResult(
                success=False,
                status="awaiting_human" if interrupted_by_handoff else "error",
                error=err_text,
                duration_ms=duration_ms,
                stdout_snippet=safe_snippet,
            )
            if ctrl is not None and step_id is not None:
                await ctrl.finish_step(
                    step_id,
                    status=step_status,
                    detail=err_text,
                    duration_ms=duration_ms,
                    pii_scrubber=pii_scrubber,
                )
            return res

        ok = bool(parsed.get("ok", proc.returncode == 0))
        data = parsed.get("data")
        if not isinstance(data, dict):
            data = {
                k: v
                for k, v in parsed.items()
                if k not in {"ok", "error", "spaceId", "pageLabel", "url", "domHash"}
            }
        if ego_notice:
            data["ego_notice"] = ego_notice

        error_msg = parsed.get("error")
        if error_msg is not None:
            error_msg = mask_sensitive_text(str(error_msg), pii_scrubber)
        elif not ok and stderr_text.strip():
            err_lines = [ln for ln in stderr_text.splitlines() if RESULT_MARKER not in ln]
            cleaned_err = "\n".join(err_lines).strip()
            if cleaned_err:
                error_msg = mask_sensitive_text(cleaned_err[:500], pii_scrubber)

        raw_space_id = parsed.get("spaceId")
        space_id = int(raw_space_id) if isinstance(raw_space_id, int) else None

        result = BrowserActionResult(
            success=ok,
            status="ok" if ok else "error",
            space_id=space_id,
            page_label=parsed.get("pageLabel"),
            url=str(parsed.get("url") or ""),
            dom_hash=parsed.get("domHash"),
            data=data,
            error=error_msg,
            duration_ms=duration_ms,
            stdout_snippet=safe_snippet,
        )

        if ctrl is not None and step_id is not None:
            shot_path = data.get("screenshotPath") or data.get("screenshot_path")
            hitl_gate = data.get("hitlGate")
            if isinstance(hitl_gate, dict):
                await ctrl.mark_handed_off(
                    reason=str(hitl_gate.get("reason") or "manual_intervention"),
                    message=str(hitl_gate.get("message") or "检测到登录或验证码，已移交 Ego Lite 浏览器。"),
                    space_id=space_id,
                    page_label=result.page_label,
                    url=str(hitl_gate.get("url") or result.url),
                    screenshot_path=shot_path,
                    pii_scrubber=pii_scrubber,
                )
                await ctrl.finish_step(
                    step_id,
                    status="handed_off",
                    space_id=space_id,
                    page_label=result.page_label,
                    url=str(hitl_gate.get("url") or result.url),
                    detail=str(hitl_gate.get("message") or "已移交人工接管"),
                    duration_ms=duration_ms,
                    screenshot_path=shot_path,
                    pii_scrubber=pii_scrubber,
                )
            else:
                await ctrl.finish_step(
                    step_id,
                    status="ok" if ok else "error",
                    space_id=space_id,
                    page_label=result.page_label,
                    url=result.url,
                    detail=error_msg or "",
                    duration_ms=duration_ms,
                    screenshot_path=shot_path,
                    pii_scrubber=pii_scrubber,
                )
        return result

    @staticmethod
    def _secure_delete_script(script_path: Path) -> None:
        """Overwrite and remove temporary `.mjs` script so restored PII never persists on disk."""
        if not script_path.exists():
            return
        try:
            script_path.write_bytes(b"")
        except OSError:
            pass
        for _ in range(3):
            try:
                script_path.unlink(missing_ok=True)
                return
            except OSError:
                time.sleep(0.05)
        logger.warning("Could not delete temporary ego script: %s", script_path.name)


__all__ = [
    "EGO_NOTICE_MARKER",
    "EgoBrowserRunner",
    "RESULT_MARKER",
    "ScriptComplianceError",
    "build_ego_search_path",
    "default_runtime_dir",
    "mask_sensitive_text",
    "normalize_dom_hash",
    "parse_structured_stdout",
    "path_to_file_url",
    "restore_pii_in_value",
    "validate_script_compliance",
]
