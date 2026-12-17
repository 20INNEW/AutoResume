"""Separate Windows production instance when a legacy workbench still owns .runtime."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
from threading import Thread

import uvicorn


def run(port: int) -> None:
    root = Path(__file__).resolve().parents[1] / ".boss-local"
    runtime = root / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    # Pin all three paths before importing the app, including when a database URL
    # was set for the original installation. Keep normal model and budget settings.
    os.environ.update(
        AUTORESUME_PROJECT_ROOT=str(root),
        AUTORESUME_RUNTIME_DIR=str(runtime),
        AUTORESUME_DATABASE_URL=f"sqlite+aiosqlite:///{(runtime / 'autoresume.db').as_posix()}",
        AUTORESUME_CORS_ORIGINS="[]",
        AUTORESUME_DEBUG="false",
        AUTORESUME_PORT=str(port),
    )
    server = uvicorn.Server(uvicorn.Config("app.main:app", host="127.0.0.1", port=port, workers=1))

    # A hidden console cannot receive Ctrl+C from the user. Give -StopIsolated
    # an OS event instead, so normal lifespan shutdown also closes SQLite.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    event = kernel.CreateEventW(None, True, False, r"Local\AutoResumeBossIsolatedStop")
    if not event:
        raise ctypes.WinError(ctypes.get_last_error())

    def wait_for_stop() -> None:
        if kernel.WaitForSingleObject(event, 0xFFFFFFFF) == 0:
            server.should_exit = True

    Thread(target=wait_for_stop, daemon=True).start()
    server.run()


if __name__ == "__main__":
    run(int(sys.argv[1]))
