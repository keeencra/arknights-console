"""Regression checks for unbound accounts, preview invalidation and audit outcomes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.config import (
    AccountConfig,
    AppConfig,
    AutopilotAccountPolicy,
    EmulatorConfig,
    EmulatorType,
    SafetyConfig,
    save_config,
)
from server.app import create_app


def _client(tmp_path: Path, *, enabled: bool = True, **safety: bool) -> TestClient:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        safety=SafetyConfig(read_only_mode=False, **safety),
        accounts=[
            AccountConfig(
                id="preview",
                name="测试账号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
                autopilot=AutopilotAccountPolicy(
                    enabled=enabled,
                    allow_event_clear=True,
                    allow_activity_shop=True,
                    allow_cert_redeem=True,
                    allow_sss=True,
                ),
            )
        ],
    )
    return TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json")))


@pytest.mark.parametrize("allow_spend", [True, False])
def test_preview_only_actions_never_contact_a_device_or_report_success(
    tmp_path: Path, allow_spend: bool
) -> None:
    with (
        _client(tmp_path, allow_spend_currency=allow_spend) as client,
        patch("core.adapters.emulator.create_emulator_adapter") as factory,
        patch("core.automation.session.create_emulator_adapter", factory),
    ):
        factory.return_value.is_connected.return_value = True
        factory.return_value.capture_screen.return_value = Image.new("RGB", (1280, 720))
        plan = client.post("/api/autopilot/dry-run").json()["plan"]
        result = client.post("/api/autopilot/run")
        assert result.status_code == 409
        assert "未执行" in result.json()["detail"]
        status = client.get("/api/autopilot/status").json()
        assert status["state"] == "not_executed"
        assert status["last_error"] == result.json()["detail"]
        assert status["last_run_at"] is None
        factory.assert_not_called()

    assert plan["total_actions"] == 4
    assert plan["executable_actions"] == 0
    assert all(not row["supported"] and row["blocked_reason"] for row in plan["actions"])
    assert not (tmp_path / "data/logs/screenshots").exists()
    audit = (tmp_path / "data/logs/audit.jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in audit.splitlines()]
    currency_outcome = "unsupported" if allow_spend else "blocked"
    assert [(r["action"], r["outcome"]) for r in records if r["mode"] == "apply"] == [
        ("event_clear", "unsupported"),
        ("activity_shop_redeem", currency_outcome),
        ("cert_redeem", currency_outcome),
        ("sss_delegate", "unsupported"),
        ("autopilot_run", "not_executed"),
    ]


def test_empty_plan_without_preview_is_not_a_success(tmp_path: Path) -> None:
    with _client(tmp_path, enabled=False, require_dry_run_before_apply=False) as client:
        result = client.post("/api/autopilot/run")
        assert result.status_code == 409
        assert "未执行" in result.json()["detail"]
        assert client.get("/api/autopilot/status").json()["state"] == "not_executed"


def test_policy_change_invalidates_preview_and_guards_still_apply(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert client.post("/api/autopilot/run").status_code == 403
        original = client.post("/api/autopilot/dry-run").json()["plan"]
        policy = client.get("/api/config").json()["config"]["accounts"][0]["autopilot"]
        # The preview text shows only the count of selected green certificate items.
        policy["green_cert_items"][0] = "tier1_lmd"
        client.put("/api/accounts/preview/autopilot-policy", json=policy).raise_for_status()
        assert client.post("/api/autopilot/run").status_code == 403
        assert client.get("/api/autopilot/status").json()["last_plan"] is None
        refreshed = client.post("/api/autopilot/dry-run").json()["plan"]
        assert refreshed["actions"] == original["actions"]
        client.post("/api/autopilot/stop").raise_for_status()
        assert client.post("/api/autopilot/run").status_code == 403
