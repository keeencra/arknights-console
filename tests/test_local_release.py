"""Exercise the packaged feature boundary without a device or an external service."""

import json

import pytest
from fastapi.testclient import TestClient

from server.app import create_app


@pytest.fixture
def local(tmp_path):
    cfg = tmp_path / "legacy.json"
    profile = {
        "data_dir": str(tmp_path / "store"),
        "accounts": [{"id": "fixture", "name": "Fixture", "emulator": {"type": "none"}}],
        "safety": {"read_only_mode": True, "allow_spend_currency": True},
        "scheduler": {"enabled": True, "sandbox_mode": False},
    }
    cfg.write_text(json.dumps(profile), encoding="utf8")
    with TestClient(create_app(config_path=cfg, release=True), base_url="http://127.0.0.1") as client:
        yield client
    assert json.loads(cfg.read_bytes()) == profile


def test_old_config_is_not_an_authorization(local):
    cfg = local.get("/api/config").json()["config"]
    assert not cfg["safety"]["allow_spend_currency"]
    assert not cfg["scheduler"]["enabled"] and cfg["scheduler"]["sandbox_mode"]
    for key, update in [
        ("scheduler", {"enabled": True, "sandbox_mode": False}),
        ("safety", {"allow_spend_currency": True}),
        ("server", {"host": "0.0.0.0"}),
    ]:
        body = {**cfg, key: {**cfg[key], **update}}
        assert local.put("/api/config", json=body).status_code == 403
    assert local.get("/api/health").json()["edition"] == "local"


def test_experimental_routes_absent(local):
    paths = {route.path for route in local.app.routes}
    assert "/api/autopilot/run" not in paths
    assert not any("/day" in p for p in paths)
    assert "/api/autopilot/simulate" in paths
    assert "/api/riic/{account_id}/device" in paths
    for name in ("orders", "harvest", "rotate", "day"):
        for dry in (True, False):
            result = local.post(
                "/api/riic/fixture/device",
                json={"action": name, "dry_run": dry, "revision": "old", "confirm": True},
                headers={"X-Ark-Local": "skland"},
            )
            assert result.status_code == 403


def test_only_same_origin_can_access_release_api(local):
    for headers in ({"Origin": "https://other.invalid"}, {"Host": "other.invalid"},
                    {"Sec-Fetch-Site": "cross-site"}):
        assert local.get("/api/config", headers=headers).status_code == 403
        assert local.post("/api/autopilot/stop", headers=headers).status_code == 403
    assert not local.get("/api/health").json()["emergency_stop"]
