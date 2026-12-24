"""Unified, strongly-typed configuration management for Arknights Console.

Replaces legacy hardcoded dual-account (main/b) and personal-path assumptions
with an extensible N-account, multi-emulator configuration schema.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ACCOUNT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_PROTECTED_PREFIXES: tuple[str, ...] = ("明日方舟-", "MaaWakeup_", "DSH-", "每日定时关机")


class ServerRegion(StrEnum):
    OFFICIAL = "official"
    BILIBILI = "bilibili"
    YOSTAR_EN = "yostar_en"
    YOSTAR_JP = "yostar_jp"
    YOSTAR_KR = "yostar_kr"
    TXWY_TW = "txwy_tw"


class EmulatorType(StrEnum):
    GENERIC_ADB = "generic_adb"
    MUMU12 = "mumu12"
    LDPLAYER = "ldplayer"
    NONE = "none"


class MonthlyCardConfig(BaseModel):
    enabled: bool = False
    observed_on: str | None = Field(
        default=None,
        description="Date when remaining_days was observed (YYYY-MM-DD, server game-day).",
    )
    remaining_days: int = Field(default=0, ge=0, le=365)
    # Pydantic copies list defaults per instance and publishes them in JSON Schema.
    alert_days: list[int] = Field(default=[7, 3, 1, 0])

    @field_validator("observed_on")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not DATE_PATTERN.match(value):
            raise ValueError("observed_on must be in YYYY-MM-DD format")
        datetime.strptime(value, "%Y-%m-%d")
        return value

    @model_validator(mode="after")
    def validate_enabled_fields(self) -> MonthlyCardConfig:
        if self.enabled and (not self.observed_on or self.remaining_days < 1):
            raise ValueError(
                "monthly_card.observed_on and remaining_days >= 1 are required when enabled"
            )
        return self


class EmulatorConfig(BaseModel):
    type: EmulatorType = EmulatorType.GENERIC_ADB
    adb_path: str = Field(default="adb", description="Path to adb executable or 'adb' in PATH.")
    adb_endpoint: str | None = Field(
        default=None,
        description="ADB serial or host:port, e.g. '127.0.0.1:16384' or '127.0.0.1:5555'.",
    )
    install_dir: str | None = Field(
        default=None,
        description="Optional emulator installation directory (for launching instances).",
    )
    instance_index: int | None = Field(default=None, ge=0)
    expected_resolution: tuple[int, int] = Field(
        default=(1280, 720),
        description="Expected game resolution (width, height). Live sync checks the screen ratio.",
    )


class AutopilotAccountPolicy(BaseModel):
    enabled: bool = False
    expected_uid: str = Field(default="", pattern=r"^(?:[0-9]{6,16})?$", description="UID displayed on the game home screen. Required for live actions.")
    event_name: str = Field(default="", max_length=64)
    event_sections: dict[Literal["normal", "ex", "s"], str] = Field(
        default={}, description="Optional exact labels of the activity's stage selection tabs."
    )
    event_stages: list[str] = Field(default=[], max_length=80, description="Ordered allowlist of exact event stage codes, normal difficulty only.")
    copilot_dir: str = Field(default="", description="Local directory of stage-code.json MAA jobs. Empty selects unlocked in-game auto-deploy only.")
    activity_shop_name: str = Field(default="", max_length=64, description="Exact event shop title. Defaults to event_name.")
    max_event_spend: int = Field(default=0, ge=0, le=1000000, description="Maximum event tokens per run. Zero disables spending.")
    max_green_spend: int = Field(default=0, ge=0, le=50000, description="Maximum green certificates per run. Zero disables spending.")
    sss_map: str = Field(default="", max_length=64, description="Exact SSS map for one delegation with two proxy cards.")
    allow_activity_shop: bool = False
    allow_cert_redeem: bool = False
    allow_sss: bool = False
    allow_event_clear: bool = False
    max_auto_stages_per_day: int = Field(default=2, ge=0, le=20)
    event_clear_mode: Literal["off", "daily_cap", "rush_all"] = "daily_cap"
    event_clear_tiers: list[Literal["normal", "ex", "s"]] = Field(
        default=["normal", "ex"]
    )
    green_cert_mode: Literal["off", "tier1", "tier1_tier2", "all", "custom"] = "tier1_tier2"
    green_cert_reserve: int = Field(default=0, ge=0, le=50000)
    green_cert_items: list[str] = Field(
        default=[
            "tier1_headhunt",
            "tier1_orundum",
            "tier1_recruit",
            "tier2_headhunt",
            "tier2_orundum",
            "tier2_t3_materials",
        ]
    )
    yellow_cert_mode: Literal["off", "pulls_258"] = "off"
    yellow_cert_reserve: int = Field(default=180, ge=0, le=2000)
    activity_shop_mode: Literal["off", "priority_only", "clear_all", "custom"] = "priority_only"
    activity_shop_items: list[str] = Field(
        default=[
            "headhunt",
            "operator_tokens",
            "module_blocks",
            "t5_materials",
            "t4_materials",
            "t3_materials",
            "lmd_exp_books",
        ]
    )
    activity_shop_t4t5_whitelist: list[str] = Field(
        default=[],
        description="An empty list adds no material-name filter to the T4/T5 redemption preview.",
    )
    activity_shop_names: list[str] = Field(
        default=[], max_length=100, description="Optional exact item names within allowed categories."
    )
    activity_shop_excluded: list[str] = Field(
        default=[], max_length=100, description="Excluded exact item names take precedence over every allowlist."
    )
    post_shop_clear_action: Literal["restore_normal", "keep_farming_event"] = "restore_normal"


class AccountConfig(BaseModel):
    id: str = Field(description="Unique slug identifier for this account (ASCII letters/digits/-/_).")
    name: str = Field(min_length=1, max_length=64, description="Display name shown in the UI.")
    server: ServerRegion = ServerRegion.OFFICIAL
    enabled: bool = True
    archived: bool = False
    maa_dir: str | None = Field(
        default=None,
        description="Path to this account's MAA installation directory (containing config/gui.new.json).",
    )
    maa_profile: str | None = Field(
        default=None,
        description="Optional MAA configuration profile name. Defaults to MAA's active profile.",
    )
    maa_export_dir: str | None = Field(
        default=None,
        description="Optional directory watched for MAA exported OperBox/Depot JSON files.",
    )
    emulator: EmulatorConfig = Field(default_factory=EmulatorConfig)
    monthly_card: MonthlyCardConfig = Field(default_factory=MonthlyCardConfig)
    autopilot: AutopilotAccountPolicy = Field(default_factory=AutopilotAccountPolicy)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not ACCOUNT_ID_PATTERN.match(value):
            raise ValueError(
                "account.id must start with an ASCII letter/digit and contain only [a-zA-Z0-9_-]"
            )
        return value


class SafetyConfig(BaseModel):
    read_only_mode: bool = Field(
        default=True,
        description=(
            "Block live first sync, emulator launch, game actions and Windows task changes. "
            "Local imports, settings, audit logs and sandbox tasks remain available."
        ),
    )
    require_dry_run_before_apply: bool = Field(
        default=True, description="Legacy preference. Live game actions always require a fresh confirmed preview."
    )
    allow_spend_currency: bool = Field(
        default=False,
        description="Permit explicitly confirmed event token and certificate exchanges within configured limits.",
    )
    enforce_resolution_check: bool = Field(
        default=True,
        description="Resolution safety setting. Live first sync always requires a 16:9 screen.",
    )
    max_actions_per_run: int = Field(default=20, ge=1, le=200)
    external_lock_paths: list[str] = Field(
        default=[],
        description="Optional lock files checked before live first sync and during Autopilot execution.",
    )


class SchedulerConfig(BaseModel):
    enabled: bool = Field(
        default=False,
        description="Enable Windows Task Scheduler integration. Local sandbox tasks work independently.",
    )
    sandbox_mode: bool = Field(
        default=True,
        description=(
            "Read and write simulated tasks under data_dir without contacting Windows Task "
            "Scheduler. Sandbox tasks never run automatically."
        ),
    )
    windows_task_prefix: str = Field(
        default="ArknightsConsole-",
        description="Task name prefix for this console's scheduled data collection.",
    )
    protected_prefixes: list[str] = Field(
        default=list(DEFAULT_PROTECTED_PREFIXES),
        description="Additional task name prefixes to protect. Built-in protections always apply.",
    )


class ServerConfig(BaseModel):
    host: str = Field(default="127.0.0.1", description="Bind address. Keep 127.0.0.1 for local-only security.")
    port: int = Field(default=8765, ge=1024, le=65535)
    open_browser: bool = True


class AppConfig(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    data_dir: str = Field(
        default="./data",
        description="Root directory for local account archives, state, logs, and backups.",
    )
    retention_days: int = Field(default=30, ge=1, le=3650)
    demo_mode: bool = False
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    accounts: list[AccountConfig] = Field(default=[])

    @model_validator(mode="after")
    def validate_unique_account_ids(self) -> AppConfig:
        seen: set[str] = set()
        for acc in self.accounts:
            # Windows account directories are case insensitive.
            if acc.id.casefold() in seen:
                raise ValueError(f"Duplicate account id: {acc.id}")
            seen.add(acc.id.casefold())
        return self

    def resolved_data_dir(self, base_dir: Path | None = None) -> Path:
        raw = Path(self.data_dir)
        if raw.is_absolute():
            return raw
        anchor = base_dir or Path.cwd()
        return (anchor / raw).resolve()

    def active_accounts(self) -> list[AccountConfig]:
        return [a for a in self.accounts if a.enabled and not a.archived]


def resolve_config_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser().resolve()
    env_path = os.environ.get("ARK_CONSOLE_CONFIG")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (Path.cwd() / "config.json").resolve()


def load_config(explicit_path: str | Path | None = None) -> tuple[AppConfig, Path | None]:
    """Load AppConfig from disk, falling back to default demo-ready config if absent."""
    cfg_path = resolve_config_path(explicit_path)
    if not cfg_path.exists():
        return AppConfig(demo_mode=True), None
    raw_text = cfg_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw_text)
    return AppConfig.model_validate(data), cfg_path


def save_config(config: AppConfig, target_path: str | Path | None = None) -> Path:
    """Atomically write config.json and back up the previous version if present."""
    cfg_path = resolve_config_path(target_path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    if cfg_path.exists():
        backup_dir = config.resolved_data_dir(cfg_path.parent) / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(cfg_path, backup_dir / f"config.{stamp}.json")

    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(config.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, cfg_path)
    return cfg_path


def export_json_schema() -> dict:
    """Generate the JSON Schema dictionary for AppConfig."""
    schema = AppConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "Arknights Console Configuration"
    return schema


def _export_config_files() -> None:
    """Generate the public files from model defaults without reading the user's configuration."""
    target = Path(__file__).resolve().parents[1] / "config"
    account = AccountConfig(
        id="main-official", name="示例官服账号", emulator=EmulatorConfig(type=EmulatorType.NONE)
    )
    example = AppConfig(accounts=[account]).model_dump(mode="json")
    files = {
        "config.schema.json": export_json_schema(),
        "config.example.json": {"$schema": "./config.schema.json", **example},
    }
    target.mkdir(exist_ok=True)
    for name, payload in files.items():
        (target / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate public Arknights Console config files.")
    parser.add_argument("--export", action="store_true", help="Refresh the schema and example.")
    if parser.parse_args().export:
        _export_config_files()
    else:
        parser.print_help()
