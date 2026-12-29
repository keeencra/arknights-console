"""Synthetic multi-account acceptance tests, with no device or network access."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.automation.ledger import Ledger
from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.services.briefing import account_briefing
from core.services.field_log import field_log
from server import app as server


@pytest.fixture
def config(tmp_path, monkeypatch):
    reject = Mock(side_effect=AssertionError("unexpected external action"))
    for target in (
        "subprocess.Popen",
        "core.services.onboarding.create_emulator_adapter",
        "core.services.onboarding.run_maa_wakeup_and_update",
        "core.services.collector.create_emulator_adapter",
        "core.automation.vision.create_emulator_adapter",
        "urllib.request.urlopen",
    ):
        monkeypatch.setattr(target, reject)
    cfg = AppConfig(
        data_dir=str(tmp_path / "isolated"),
        accounts=[
            AccountConfig(id=i, name=i, emulator=EmulatorConfig(type="none"))
            for i in ("alpha", "beta", "off")
        ],
    )
    cfg.accounts[-1].enabled = False
    return cfg


def write(path: Path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_account_selection_never_falls_back_to_another_box(config, tmp_path, monkeypatch):
    root = Path(config.data_dir)
    # Resolve two valid but distinct catalog entries through the production roster filter.
    units = {"alpha": ("芬", "char_123_fang"), "beta": ("香草", "char_240_wyvern")}
    for a in config.active_accounts():
        name, cid = units[a.id]
        write(
            root / "accounts" / a.id / "latest_OperBoxData.json",
            {
                "own_opers": [
                    {"name": name, "id": cid, "own": True, "rarity": 3, "elite": 1, "level": 30, "potential": 2},
                    {"name": "other", "own": False},
                ]
            },
        )
    recommend = Mock(return_value={"ok": True})
    monkeypatch.setattr("core.planners.prts.recommend_jobs", recommend)
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        for name in ("off", "unknown"):
            assert client.get(f"/api/accounts/{name}/briefing").status_code == 404
            assert client.get("/api/prts/recommend", params={"account_id": name}).status_code == 404
            assert (
                client.post("/api/onboarding/first-sync", json={"account_id": name}).status_code
                == 404
            )
            assert client.put(f"/api/accounts/{name}/autopilot-policy", json={}).status_code == 404
        assert client.get("/api/prts/recommend").status_code == 400
        assert client.post("/api/onboarding/first-sync", json={}).status_code == 400
        recommend.assert_not_called()
        client.get("/api/prts/recommend?account_id=beta&stage=1-7").raise_for_status()
        assert list(recommend.call_args.args[1]) == ["香草"]
        assert recommend.call_args.args[1]["香草"]["id"] == "char_240_wyvern"
        assert recommend.call_args.args[2] == "beta"
        record = client.get("/api/accounts/beta/briefing").json()
        assert [op["name"] for op in record["operators"]] == ["香草"]
        response = client.post("/api/onboarding/first-sync", json={"account_id": "beta"}).json()
        assert response["ok"] and list(response["auto_collect"]["accounts"]) == ["beta"]
        assert list(json.loads((root / "state/operations.json").read_text("utf8"))) == ["beta"]


def test_dashboard_is_read_only_even_with_monthly_card_evidence(config, tmp_path, monkeypatch):
    root = Path(config.data_dir)
    account = config.accounts[0]
    account.monthly_card.enabled = True
    account.monthly_card.remaining_days = 15
    account.monthly_card.observed_on = datetime.now(UTC).date().isoformat()
    detected = Mock(return_value={"source": "auto_log", "evidence": "fake", "verified_at": "test"})
    monkeypatch.setattr("core.planners.monthly_card.auto_verify_today", detected)
    monkeypatch.setattr(
        server, "run_auto_collect", Mock(side_effect=AssertionError("unexpected import"))
    )
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        for _ in range(2):
            assert client.get("/api/overview").json()["accounts"][0]["monthly_card"][
                "confirmed_today"
            ]
            assert client.get("/api/operations").json()["auto_collect"]["accounts"] == {}
            assert client.get("/api/accounts/alpha/briefing").json()["review"]["receipts"] == []
        assert not root.exists()


def test_ledger_is_scoped_to_account_uid_and_event(config):
    root = Path(config.data_dir)
    a, b = config.active_accounts()
    a.autopilot.expected_uid = "100001"
    b.autopilot.expected_uid = "100002"
    a.autopilot.event_name = "Test"
    a.autopilot.event_stages = ["AB-1", "AB-2"]
    ledger = Ledger(root)
    token = ledger.claim(a, "event_clear", "AB-1", {"private": "secret"})
    ledger.close(token, "verified", {"stars": 3, "stage": "AB-1"})
    other = ledger.claim(b, "event_clear", "AB-2", {})
    ledger.close(other, "manual_not_applied", {"confirmed_by_user": True})
    ledger.claim(a, "cert_redeem", "material", {"before": 100, "cost": 20, "currency": "green"})
    review = account_briefing(a, root)["review"]
    assert review["stages"] == {"AB-1": "verified"}
    assert [r["outcome"] for r in review["receipts"]] == ["pending", "verified"]
    assert review["receipts"][0]["facts"]["before"] == 100
    assert "secret" not in str(review)
    assert "100001" not in str(review)
    assert len(ledger.pending()) == 1
    a.autopilot.event_name = "Another"
    assert ledger.review(a)["stages"] == {}
    a.autopilot.expected_uid = "100002"
    assert ledger.review(a)["receipts"] == []
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE actions SET facts='broken' WHERE account_id='beta'")
    assert account_briefing(b, root)["review"] is None


def test_inventory_by_game_day_and_unknown_values(config, tmp_path):
    root = Path(config.data_dir)
    folder = root / "accounts/alpha"
    now = datetime.fromisoformat("2025-04-06T12:00:00+08:00")
    for day, stamp, data in (
        ("01", "2025-04-01 09:00", {"4003": 600}),
        ("02", "2025-04-02 03:58", {"4003": 1200}),
        ("03", "2025-04-02 04:02", {"4003": 0, "7004": 1}),
        ("04", "2025-04-07 10:00", {"4003": 9999}),
        ("05", "bad", {"4003": 100}),
    ):
        write(folder / f"2025-04-{day}_DepotData.json", {"syncTime": stamp, "data": data})
    write(folder / "latest_DepotData.json", {"syncTime": "2025-04-06 04:00", "data": {"7003": 3}})
    write(folder / "latest_OperBoxData.json", {"done": False, "own_opers": [{"name": "test"}]})
    brief = account_briefing(config.accounts[0], root, now=now)
    assert brief["operators"] == []
    history = brief["history"]
    assert [r["stock"].get("4003") for r in history["rows"]] == [1200, 0, None]
    assert history["skipped"] == 2
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        view = client.get("/api/overview").json()["accounts"][0]
        assert view["pulls"]["available"] is None
        assert view["pulls"]["known_tickets"] == 3
        assert view["certs"] == {"yellow": None, "green": None}
        write(folder / "latest_DepotData.json", {"data": {"4003": 0, "7004": 2, "4005": 0}})
        record = client.get("/api/overview").json()["accounts"][0]
        assert record["pulls"]["available"] == 20
        assert record["certs"]["green"] == 0
        assert record["pulls"]["pulls_with_op"] is None
        assert client.put("/api/operations/alpha", json={"plan": {"extra_tickets": 3}}).is_success
        pulls = client.get("/api/operations").json()["accounts"][0]["computed"]["pulls"]
        assert pulls["available"] == 20 and pulls["pulls_without_op"] == 23


def test_maa_log_pairs_only_proven_increments(config, tmp_path):
    now = datetime.fromisoformat("2025-04-06T12:00:00+08:00")

    def entry(minutes, body):
        at = (now - timedelta(minutes=minutes)).astimezone()
        return f"[{at:%Y-%m-%d %H:%M:%S}.009] [TaskQueueViewModel] > {body}\n"

    log = tmp_path / "debug/gui.log"
    log.parent.mkdir()
    log.write_text(
        entry(15000, "完成任务: 领取邮件")
        + entry(68, "公招识别结果\n近战位\n治疗")
        + entry(67, "完成任务: 自动公招")
        + entry(66, "开始行动 1~2 次, -12理智")
        + entry(65, "1-7 掉落统计：\n当前次数: 2\n固源岩: 100 (+3)")
        + entry(64, "开始行动 3 次, -6理智")
        + entry(32, "1-7 掉落统计:\n固源岩: 101 (+1)")
        + entry(31, "开始行动 4 次, -6理智")
        + entry(30, "1-7 掉落统计:\n当前次数: 2\n固源岩: 104 (+3)")
        + entry(29, "开始行动 5 次, -6理智")
        + entry(28, "完成任务: 库存保持")
        + entry(27, "1-7 掉落统计:\n固源岩: 105 (+1)")
        + entry(26, "开始行动 6 次, -6理智"),
        encoding="utf-8",
    )
    result = field_log(str(tmp_path), now)
    assert [row["name"] for row in result["daily"]] == ["公开招募"]
    assert result["recruit"][0]["tags"] == ["近战位", "治疗"]
    assert result["unmatched"] == 5
    assert len(result["battles"]) == 1
    batch = result["battles"][0]
    assert batch["runs"] == 2 and batch["sanity"] == 12 and batch["drops"] == {"固源岩": 3}


def test_demo_briefing_never_reads_account_files(config, monkeypatch):
    monkeypatch.setattr(server, "account_briefing", Mock(side_effect=AssertionError("live access")))
    with TestClient(server.create_app(force_demo=True)) as client:
        demo = client.get("/api/accounts/demo-doctor/briefing").json()
        assert demo["sources"]["depot"]["source"] == "demo"
        assert client.get("/api/accounts/alpha/briefing").status_code == 404


def test_offline_check_and_sharing_avoid_device_and_identity(config, tmp_path, monkeypatch):
    # An uncached platform.system() can spawn 'ver' on Windows. Supply only
    # the diagnostic's OS fields and keep the process/network guards active.
    platform = Mock(spec=["system", "release", "machine", "python_version"])
    platform.system.return_value = "Windows"
    platform.release.return_value = "11"
    platform.machine.return_value = "AMD64"
    platform.python_version.return_value = "3.12.0"
    monkeypatch.setattr("core.services.onboarding.platform", platform)
    config.accounts[0].id = "synthetic-identifier"
    config.accounts[0].name = "synthetic-display"
    probe = Mock(return_value=None)
    network = Mock(return_value={"name": "network", "status": "ok", "detail": "fixture"})
    monkeypatch.setattr("core.services.doctor.create_emulator_adapter", probe)
    monkeypatch.setattr("core.services.doctor._check_prts_network", network)
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        client.get("/api/doctor").raise_for_status()
        text = client.get("/api/onboarding/diagnostic").json()["text"]
        assert "OS: Windows 11 (AMD64)" in text
        assert "synthetic-" not in text and "beta" not in text and str(tmp_path) not in text
        network.assert_not_called()
        probe.assert_not_called()
        client.get("/api/doctor?check_network=true&check_device=true").raise_for_status()
        network.assert_called_once()
        assert probe.call_count == 2


def test_import_from_watch_folder_is_isolated_and_never_writes_back(config, tmp_path):
    source = tmp_path / "raw"
    raw = source / "fixture_DepotData.json"
    write(raw, {"syncTime": "2025-02-01 08:00", "data": {"4003": 1800}})
    config.accounts[1].maa_export_dir = str(source)
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        assert client.post("/api/onboarding/first-sync", json={"account_id": "beta"}).json()["ok"]
        a, b = client.get("/api/overview").json()["accounts"]
        assert a["pulls"]["available"] is None and b["pulls"]["available"] == 3
        assert list(source.iterdir()) == [raw]
        assert len(client.get("/api/accounts/beta/briefing").json()["history"]["rows"]) == 1
        config.accounts[0].maa_export_dir = str(source)
        assert client.put("/api/config", json=config.model_dump(mode="json")).status_code == 409
        config.accounts[0].maa_export_dir = None
        config.accounts[1].maa_export_dir = str(tmp_path / "new-folder")
        client.put("/api/config", json=config.model_dump(mode="json")).raise_for_status()
        assert client.get("/api/overview").json()["accounts"][1]["pulls"]["available"] is None
        write(tmp_path / "new-folder/latest_DepotData.json", {"data": {"4003": 600}})
        assert client.get("/api/overview").json()["accounts"][1]["pulls"]["available"] == 1


@pytest.mark.parametrize("collision", ["missing", "serial", "uid"])
def test_first_sync_rejects_unbound_or_duplicate_devices(config, tmp_path, collision):
    config.safety.read_only_mode = False
    a, b = config.active_accounts()
    if collision != "missing":
        a.autopilot.expected_uid = "100001"
        b.autopilot.expected_uid = "100001" if collision == "uid" else "100002"
        a.emulator.adb_endpoint = "fake"
        b.emulator.adb_endpoint = "fake" if collision == "serial" else "other"
    with TestClient(
        server.create_app(config_path=save_config(config, tmp_path / "config.json"))
    ) as client:
        response = client.post(
            "/api/onboarding/first-sync", json={"account_id": "beta", "launch_maa": True}
        )
        assert response.status_code == 403
