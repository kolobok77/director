"""Configuration and path resolution for Project Autopilot."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

MAX_RULES_BYTES = 24_000
DEFAULT_DATA_DIR_NAME = ".gemini/antigravity/project-autopilot"


def resolve_plugin_root() -> Path:
    """Resolve the plugin root directory from PLUGIN_ROOT or package location."""
    env_root = os.environ.get("PLUGIN_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def resolve_data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve persistent writable data directory outside target workspaces."""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    for env_key in ("AUTOPILOT_DATA_DIR", "PLUGIN_DATA", "ANTIGRAVITY_EXECUTABLE_DATA_DIR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    return (Path.home() / DEFAULT_DATA_DIR_NAME).resolve()


class GuardrailConfig(BaseModel):
    """Runtime guardrails inspired by Director and Antigravity safety practices."""

    quiet_seconds: int = Field(default=180, ge=0)
    fast_interval_minutes: int = Field(default=2, ge=1)
    fast_quiet_seconds: int = Field(default=60, ge=0)
    recent_tier_hours: int = Field(default=48, ge=1)
    max_unpinned_age_days: int = Field(default=7, ge=1)
    seen_ttl_days: int = Field(default=30, ge=1)
    max_focus_tasks: int = Field(default=30, ge=1, le=200)
    stale_heartbeat_seconds: int = Field(default=900, ge=30)
    max_retries: int = Field(default=3, ge=0, le=20)
    base_backoff_seconds: int = Field(default=60, ge=1)
    max_backoff_seconds: int = Field(default=3600, ge=1)
    output_compress_lines: int = Field(default=60, ge=10)
    output_compress_chars: int = Field(default=3500, ge=500)
    doom_loop_error_threshold: int = Field(default=3, ge=2)
    doom_loop_edit_threshold: int = Field(default=5, ge=3)
    blast_radius_max_files: int = Field(default=12, ge=1)
    blast_radius_max_lines: int = Field(default=500, ge=20)
    junk_read_repeat_limit: int = Field(default=2, ge=1)
    large_file_bytes: int = Field(default=256_000, ge=1024)
    graduation_goal: int = Field(default=30, ge=1)
    graduation_milestones: tuple[int, ...] = (10, 20)
    light_pings_per_sweep: int = Field(default=4, ge=1)
    sweeps_per_baseline: int = Field(default=4, ge=1)
    max_rules_bytes: int = Field(default=MAX_RULES_BYTES, ge=1000, le=MAX_RULES_BYTES)


class V2ModuleFlags(BaseModel):
    """Feature flags reserving clean extension points for future v2 packs."""

    ci_watchdog: bool = False
    security_pack: bool = False
    ship_pack: bool = False
    maintenance_pack: bool = False
    sdk_runner: bool = False


class AutopilotConfig(BaseModel):
    """Top-level configuration object shared across CLI, hooks, MCP, and watchdog."""

    data_dir: Path = Field(default_factory=resolve_data_dir)
    plugin_root: Path = Field(default_factory=resolve_plugin_root)
    runner_mode: Literal["auto", "agentapi", "agy_cli", "sdk", "noop"] = "auto"
    default_mode: Literal["learning", "auto"] = "learning"
    guardrails: GuardrailConfig = Field(default_factory=GuardrailConfig)
    v2_modules: V2ModuleFlags = Field(default_factory=V2ModuleFlags)

    @property
    def profile_dir(self) -> Path:
        return self.data_dir / "profile"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "autopilot.db"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def scans_dir(self) -> Path:
        return self.state_dir / "scans"

    @property
    def handoffs_dir(self) -> Path:
        return self.state_dir / "handoffs"

    @property
    def dashboard_dir(self) -> Path:
        return self.state_dir / "dashboard"

    @property
    def config_path(self) -> Path:
        return self.state_dir / "config.json"

    @property
    def templates_profile_dir(self) -> Path:
        return self.plugin_root / "templates" / "profile"

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.profile_dir,
            self.state_dir,
            self.logs_dir,
            self.scans_dir,
            self.handoffs_dir,
            self.dashboard_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def save(self) -> Path:
        self.ensure_dirs()
        payload = self.model_dump(mode="json")
        self.config_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return self.config_path

    @classmethod
    def load(cls, data_dir: str | Path | None = None) -> "AutopilotConfig":
        resolved = resolve_data_dir(data_dir)
        cfg_file = resolved / "state" / "config.json"
        if cfg_file.exists():
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            raw["data_dir"] = str(resolved)
            return cls.model_validate(raw)
        return cls(data_dir=resolved)
