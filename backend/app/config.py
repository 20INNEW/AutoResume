"""Application configuration and runtime paths for AutoResume."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _find_project_root() -> Path:
    """Resolve repository root (parent of backend/)."""
    here = Path(__file__).resolve()
    # backend/app/config.py -> parent=app, parent.parent=backend, parent.parent.parent=root
    return here.parent.parent.parent


class Settings(BaseSettings):
    """Environment-backed runtime settings with local-first defaults."""

    model_config = SettingsConfigDict(
        env_prefix="AUTORESUME_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "AutoResume"
    app_version: str = "0.1.0"
    host: str = "127.0.0.1"
    port: int = 8000
    debug: bool = False

    # Directories
    project_root: Path = Field(default_factory=_find_project_root)
    runtime_dir: Path | None = None

    # Database
    database_url: str | None = None

    # DeepSeek API (2026-12-14 official spec)
    deepseek_api_key: str = Field(default="", validation_alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_primary_model: str = "deepseek-flash"
    deepseek_fallback_model: str = "deepseek-v4-pro"
    deepseek_timeout_seconds: float = 90.0

    # Budget defaults (RMB)
    daily_budget_rmb: float = 10.0
    per_task_budget_rmb: float = 2.0

    # Scheduler toggle (can be disabled in unit tests)
    enable_scheduler: bool = True

    # CORS origins
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ]
    )

    @property
    def resolved_runtime_dir(self) -> Path:
        base = self.runtime_dir if self.runtime_dir is not None else self.project_root / ".runtime"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @property
    def db_path(self) -> Path:
        return self.resolved_runtime_dir / "autoresume.db"

    @property
    def uploads_dir(self) -> Path:
        d = self.resolved_runtime_dir / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def ego_scripts_dir(self) -> Path:
        d = self.resolved_runtime_dir / "ego_scripts"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        posix_db = self.db_path.resolve().as_posix()
        return f"sqlite+aiosqlite:///{posix_db}"

    @property
    def frontend_dist_dir(self) -> Path:
        return self.project_root / "frontend" / "dist"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
