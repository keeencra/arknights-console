"""Check the published config files against the model without loading a local installation."""

import json
from pathlib import Path

from core.config import (
    AccountConfig,
    AppConfig,
    EmulatorConfig,
    EmulatorType,
    SchedulerConfig,
    export_json_schema,
    load_config,
)

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


def test_checked_in_schema_matches_model() -> None:
    schema = json.loads((CONFIG_DIR / "config.schema.json").read_text(encoding="utf-8"))
    assert schema == export_json_schema(), "Regenerate with python -m core.config --export"
    for section in ("SafetyConfig", "SchedulerConfig", "AutopilotAccountPolicy"):
        for key, definition in schema["$defs"][section]["properties"].items():
            assert "default" in definition, f"Missing JSON Schema default for {section}.{key}"


def test_example_includes_every_field_and_uses_safe_defaults() -> None:
    example = json.loads((CONFIG_DIR / "config.example.json").read_text(encoding="utf-8"))
    assert example.pop("$schema") == "./config.schema.json"
    # Compare the raw example so that model validation cannot silently fill missing keys.
    cfg = AppConfig.model_validate(example)
    assert example == cfg.model_dump(mode="json"), "Regenerate with python -m core.config --export"
    assert len(cfg.accounts) == 1
    account = cfg.accounts[0]
    expected = AccountConfig(
        id=account.id, name=account.name, emulator=EmulatorConfig(type=EmulatorType.NONE)
    )
    assert cfg == AppConfig(accounts=[expected])


def test_legacy_config_loads_with_safe_defaults_without_rewriting(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    legacy = {
        "schema_version": "1.0",
        "data_dir": str(tmp_path / "data"),
        "safety": {"max_actions_per_run": 8},
        "scheduler": {"enabled": True, "windows_task_prefix": "Example-"},
        "accounts": [
            {
                "id": "fixture",
                "name": "Fixture",
                "emulator": {"type": "none"},
                "autopilot": {"max_auto_stages_per_day": 3},
            }
        ],
    }
    original = json.dumps(legacy).encode()
    path.write_bytes(original)
    cfg, _ = load_config(path)
    assert path.read_bytes() == original
    assert not (tmp_path / "data").exists()
    assert cfg.safety.read_only_mode and not cfg.safety.allow_spend_currency
    assert cfg.safety.external_lock_paths == []
    assert cfg.safety.max_actions_per_run == 8
    assert cfg.scheduler.enabled and cfg.scheduler.sandbox_mode
    assert cfg.scheduler.windows_task_prefix == "Example-"
    assert cfg.scheduler.protected_prefixes == SchedulerConfig().protected_prefixes
    assert not cfg.accounts[0].autopilot.enabled
    assert cfg.accounts[0].autopilot.reward_claims == []
    daily = cfg.accounts[0].autopilot.daily
    assert not (daily.recruit or daily.visit_friends or daily.collect_credit or daily.credit_shop)
    assert not daily.credit_items and not daily.credit_limit
    assert cfg.accounts[0].autopilot.max_auto_stages_per_day == 3


def test_config_lists_are_not_shared_or_silently_rewritten() -> None:
    first = AppConfig()
    defaults = AppConfig()
    first.safety.external_lock_paths.append("example.lock")
    first.scheduler.protected_prefixes.clear()
    assert not defaults.safety.external_lock_paths
    assert defaults.scheduler.protected_prefixes
    assert SchedulerConfig(protected_prefixes=["Example-"]).protected_prefixes == ["Example-"]
