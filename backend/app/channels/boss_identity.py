"""Read a stable, anonymized own-account identity without disturbing the campaign tab."""
from __future__ import annotations

import re

from app.browser.hybrid_executor import HybridBrowserExecutor

# Only allow the signed-in candidate's own navigation/profile, not page-global data-id,
# the displayed name or a selected recruiter. Do not send the raw identifier to Python.
# Shared with the passive inbox observer. Keep the raw ID in page.evaluate and
# recheck it synchronously at each mutation, not just before the async digest.
OWN_IDENTITY_JS = r"""
const ownRoots = () => [...document.querySelectorAll(
    "#header .nav-figure, .header .nav-figure, .nav-figure .label-text, .user-nav .user-info, .geek-setting .user-info"
)];
function ownId() {
  const roots = ownRoots();
  const users = roots.flatMap(el => {
    const vm = el.__vue__;
    return [vm?.userInfo, vm?.$props?.userInfo, vm?.$store?.state?.userInfo,
            vm?.$store?.state?.user?.userInfo, vm?.geekInfo].filter(Boolean);
  });
  // BOSS renders the candidate header as static markup in the current SPA.
  // Accept only its enclosing app's loaded candidate, never a chat or job row.
  for (const el of roots) {
    if (!el.matches?.("#header .user-nav .nav-figure")) continue;
    const state = el.closest("#wrap")?.__vue__?.$store?.state;
    if (!state) continue;
    const own = state.userInfo;
    if (state.hasLoadedUser !== true || own?.identity !== 0 ||
        !Number.isSafeInteger(own.userId) || own.userId <= 0) return "";
    users.push({userId: own.userId});
  }
  const distinct = values => [...new Set(values
    .filter(x => typeof x === "string" || Number.isSafeInteger(x))
    .map(x => String(x).trim()).filter(x =>
      /^[\w~-]{2,128}$/.test(x) && !/^(0+|null|undefined|anonymous|guest|-1)$/i.test(x)))];
  const encrypted = distinct([
    ...roots.map(el => el.dataset?.encryptGeekId), ...users.map(u => u.encryptGeekId)
  ]);
  const uids = distinct([...roots.map(el => el.dataset?.uid), ...users.map(u => u.uid ?? u.userId)]);
  if (encrypted.length > 1 || uids.length > 1 || (!encrypted.length && !uids.length)) return "";
  return encrypted.length ? "geek:" + encrypted[0] : "uid:" + uids[0];
}
async function accountKey(local) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("autoresume:boss:v1:" + local));
  return "boss:" + [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
}
"""

_ACCOUNT_JS = r"""
async () => {
  if (location.origin !== "https://www.zhipin.com" ||
      location.pathname !== "/web/geek/notify-set") return "";
""" + OWN_IDENTITY_JS + r"""
  const local = ownId();
  return local ? accountKey(local) : "";
}
"""

# A dedicated space allows the scheduler's pre-write check to run even while p1
# holds an open conversation. Reload every time: an old SPA can outlive a login.
_IDENTITY_JS = r"""
const name = "autoresume-boss-identity";
const entry = (await listTaskSpaces()).find(s => s.name === name);
if (entry && entry.ownership !== "agent") {
  emitResult({ok: false, error: "账号核验页未授权"});
} else {
  const task = await taskSpace(entry ? (entry.id ?? entry.spaceId) : name);
  const page = (await task.pages())[0] || await task.newPage();
  await page.goto("https://www.zhipin.com/web/geek/notify-set?ka=notify-set",
    {waitUntil: "domcontentloaded", timeout: 20000});
  let identity = "";
  for (let i = 0; i < 10 && !identity; i++) {
    identity = await page.evaluate(__ACCOUNT__);
    if (!identity) await page.waitForTimeout(350);
  }
  emitResult({ok: true, data: {identity}});
}
""".replace("__ACCOUNT__", _ACCOUNT_JS)


async def get_account_identity(executor: HybridBrowserExecutor) -> str:
    result = await executor.runner.run_script(
        _IDENTITY_JS, payload={}, tier="L1", action_label="核对 BOSS 登录账号",
        site_url="https://www.zhipin.com/", track_control=False,
    )
    value = result.data.get("identity") if result.success and result.status == "ok" else None
    return value if isinstance(value, str) and re.fullmatch(r"boss:[0-9a-f]{64}", value) else ""
