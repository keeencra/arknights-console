"""Unit tests for configuration schema, emulator safety math, guardrails, and FastAPI routes."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.adapters.emulator import EmulatorError, GenericAdbAdapter, Resolution
from core.automation.safety import AutopilotSafetyGuard, SafetyViolationError
from core.config import (
    AccountConfig,
    AppConfig,
    EmulatorConfig,
    MonthlyCardConfig,
    SafetyConfig,
    load_config,
    save_config,
)
from server.app import create_app


def test_default_config_is_safe_readonly() -> None:
    cfg = AppConfig()
    assert cfg.safety.read_only_mode is True
    assert cfg.safety.allow_spend_currency is False
    assert cfg.server.host == "127.0.0.1"


def test_duplicate_account_ids_rejected() -> None:
    with pytest.raises(ValidationError):
        AppConfig(
            accounts=[
                AccountConfig(id="acc1", name="Account One"),
                AccountConfig(id="acc1", name="Account Duplicate"),
            ]
        )


def test_monthly_card_validation() -> None:
    with pytest.raises(ValidationError):
        MonthlyCardConfig(enabled=True, observed_on=None, remaining_days=10)

    valid = MonthlyCardConfig(enabled=True, observed_on="2026-12-01", remaining_days=30)
    assert valid.remaining_days == 30


def test_save_and_load_config_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[AccountConfig(id="doctor-1", name="Doctor 1")],
    )
    target = tmp_path / "config.json"
    save_config(cfg, target)
    loaded, resolved = load_config(target)
    assert resolved == target.resolve()
    assert len(loaded.accounts) == 1
    assert loaded.accounts[0].id == "doctor-1"


def test_emulator_normalized_coord_and_resolution_guard() -> None:
    adapter = GenericAdbAdapter(EmulatorConfig())
    px, py = adapter.norm_to_px(0.5, 0.5, Resolution(1280, 720), enforce_16_9=True)
    assert (px, py) == (640, 360)

    with pytest.raises(EmulatorError):
        adapter.norm_to_px(0.5, 0.5, Resolution(1024, 768), enforce_16_9=True)


def test_safety_guard_blocks_readonly_and_currency(tmp_path: Path) -> None:
    guard = AutopilotSafetyGuard(SafetyConfig(read_only_mode=True), tmp_path / "audit.jsonl")
    with pytest.raises(SafetyViolationError):
        guard.assert_can_apply()

    guard2 = AutopilotSafetyGuard(
        SafetyConfig(read_only_mode=False, allow_spend_currency=False),
        tmp_path / "audit.jsonl",
    )
    guard2.assert_can_apply(spends_currency=False)
    with pytest.raises(SafetyViolationError):
        guard2.assert_can_apply(spends_currency=True)

    guard2.emergency_stop.trigger()
    with pytest.raises(SafetyViolationError):
        guard2.assert_can_apply(spends_currency=False)


def test_api_health_and_demo_overview(tmp_path: Path) -> None:
    app = create_app(config_path=tmp_path / "missing.json", force_demo=True)
    client = TestClient(app)

    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["demo_mode"] is True
    assert body["read_only_mode"] is True

    ov = client.get("/api/overview")
    assert ov.status_code == 200
    assert ov.json()["mode"] == "demo"

    stop_res = client.post("/api/autopilot/stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["emergency_stop"] is True


def test_demo_mode_ignores_legacy_env_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    legacy_file = tmp_path / "legacy.json"
    legacy_file.write_text('{"accounts": {"xuyan": {"instance": "main"}}}', encoding="utf-8")
    monkeypatch.setenv("ARK_CONFIG", str(legacy_file))
    monkeypatch.setenv("ARK_CONSOLE_CONFIG", str(legacy_file))

    app = create_app(force_demo=True)
    client = TestClient(app)
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["demo_mode"] is True
