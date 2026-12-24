"""Unit & API tests for PRTS copilot recommender and generic Autopilot manager."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from core.config import (
    AccountConfig,
    AppConfig,
    AutopilotAccountPolicy,
    EmulatorConfig,
    EmulatorType,
    SafetyConfig,
    save_config,
)
from core.planners.prts import recommend_jobs
from server.app import create_app


def test_prts_recommend_matching_and_ranking() -> None:
    def fake_fetcher(url: str) -> Any:
        if url.endswith("/arknights/level"):
            return {
                "data": [
                    {"cat_three": "1-7", "name": "暴君", "stage_id": "main_01-07"},
                ]
            }
        return {
            "data": {
                "data": [
                    {
                        "id": 1001,
                        "uploader": "Alice",
                        "rating_level": 9.5,
                        "like": 100,
                        "views": 1000,
                        "content": json.dumps(
                            {
                                "doc": {"title": "1-7 完美作业"},
                                "opers": [
                                    {"name": "维什戴尔", "requirements": {"elite": 2, "level": 60}},
                                ],
                                "groups": [
                                    {
                                        "name": "先锋",
                                        "opers": [{"name": "伊内丝", "requirements": {"elite": 2}}],
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    },
                    {
                        "id": 1002,
                        "uploader": "Bob",
                        "rating_level": 9.9,
                        "like": 500,
                        "views": 5000,
                        "content": json.dumps(
                            {
                                "doc": {"title": "1-7 缺干员作业"},
                                "opers": [
                                    {"name": "不存在干员", "requirements": {"elite": 2}},
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    },
                ]
            }
        }

    box = {
        "维什戴尔": {"elite": 2, "level": 90, "potential": 2},
        "伊内丝": {"elite": 2, "level": 60, "potential": 1},
    }
    res = recommend_jobs("1-7", box, "acc-1", fetcher=fake_fetcher)
    assert res["error"] is None
    assert res["feasible_count"] == 1
    assert res["items"][0]["id"] == "1001"
    assert res["items"][0]["missing_count"] == 0
    assert res["items"][1]["id"] == "1002"
    assert res["items"][1]["missing_count"] == 1


def test_prts_demo_api() -> None:
    app = create_app(force_demo=True)
    client = TestClient(app)
    res = client.get("/api/prts/recommend", params={"stage": "EX-8", "account_id": "demo-doctor"})
    assert res.status_code == 200
    body = res.json()
    assert body["stage"]["code"] == "EX-8"
    assert body["feasible_count"] >= 1


def test_autopilot_guardrails_and_dry_run_flow(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        demo_mode=False,
        safety=SafetyConfig(
            read_only_mode=True,
            require_dry_run_before_apply=True,
            allow_spend_currency=False,
        ),
        accounts=[
            AccountConfig(
                id="acc-1",
                name="测试账号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
                autopilot=AutopilotAccountPolicy(
                    enabled=True,
                    allow_event_clear=True,
                    allow_activity_shop=True,
                ),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    # 1. Read-only mode blocks apply
    blocked = client.post("/api/autopilot/run")
    assert blocked.status_code == 403

    # 2. Dry-run generates plan and flags currency spending as blocked
    dry = client.post("/api/autopilot/dry-run")
    assert dry.status_code == 200
    actions = dry.json()["plan"]["actions"]
    assert len(actions) == 2
    shop_action = next(a for a in actions if a["step"] == "activity_shop_redeem")
    assert shop_action["blocked_reason"] is not None

    # 3. Unlocking must not authorize an older preview for an unbound account.
    cfg.safety.read_only_mode = False
    put_res = client.put("/api/config", json=cfg.model_dump(mode="json"))
    assert put_res.status_code == 200

    run_res = client.post("/api/autopilot/run")
    assert run_res.status_code == 409
    st = client.get("/api/autopilot/status").json()
    assert st["state"] == "not_executed"
    assert st["last_error"]
    assert len(st["logs"]) >= 2


def test_doctor_and_export_sync_endpoints(tmp_path: Path) -> None:
    maa_dir = tmp_path / "MAA"
    (maa_dir / "debug").mkdir(parents=True)
    (maa_dir / "debug" / "2026-12-16_OperBoxData.json").write_text(
        '{"own_opers": [{"name": "银灰", "rarity": 6}]}',
        encoding="utf-8",
    )

    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="doc-sync",
                name="同步测试号",
                maa_dir=str(maa_dir),
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    sync_res = client.post("/api/accounts/sync-exports")
    assert sync_res.status_code == 200
    assert "OperBoxData" in sync_res.json()["results"][0]["updated"]
    assert (tmp_path / "data" / "accounts" / "doc-sync" / "latest_OperBoxData.json").is_file()

    doc_res = client.get("/api/doctor", params={"check_network": "false"})
    assert doc_res.status_code == 200
    assert doc_res.json()["summary"]["error"] == 0


def test_operations_planner_and_emulator_probe(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    acc_dir = data_dir / "accounts" / "plan-acc"
    acc_dir.mkdir(parents=True)
    (acc_dir / "latest_DepotData.json").write_text(
        json.dumps({"data": {"4003": 6000, "4002": 10, "7003": 5}}),
        encoding="utf-8",
    )

    cfg = AppConfig(
        data_dir=str(data_dir),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="plan-acc",
                name="规划测试号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    # Save operations plan
    payload = {
        "event": {
            "active_event": "测试活动",
            "end_date": "2026-12-30",
            "shop_cleared": False,
            "currency_balance": 500,
            "currency_target": 2000,
            "notes": "",
        },
        "certs": {
            "green_certs": 1200,
            "yellow_certs": 260,
            "red_certs": 300,
            "green_tier1_done": True,
            "green_tier2_done": False,
            "yellow_258_ready": True,
        },
        "weekly": {"annihilation_orundum": 1800, "sss_completed": True, "rogue_note": ""},
        "plan": {"target_banner": "限定池", "sanity_potions": 3, "extra_tickets": 2},
    }
    put_res = client.put("/api/operations/plan-acc", json=payload)
    assert put_res.status_code == 200

    ov = client.get("/api/operations").json()
    entry = ov["accounts"][0]
    assert entry["state"]["event"]["active_event"] == "测试活动"
    # 6000/600=10 + 5 tickets + 2 extra = 17 pulls without OP; + 10*180=1800 (+3) = 20 with OP
    assert entry["computed"]["pulls"]["pulls_without_op"] == 17
    assert entry["computed"]["pulls"]["pulls_with_op"] == 20

    probe = client.post("/api/emulator/plan-acc/probe")
    assert probe.status_code == 200
    assert probe.json()["configured"] is False


def test_riic_auto_schedule_and_fine_grained_autopilot(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    acc_dir = data_dir / "accounts" / "riic-acc"
    acc_dir.mkdir(parents=True)
    (acc_dir / "latest_OperBoxData.json").write_text(
        json.dumps(
            {
                "own_opers": [
                    {"name": "但书", "rarity": 5, "elite": 2},
                    {"name": "龙舌兰", "rarity": 5, "elite": 2},
                    {"name": "红云", "rarity": 4, "elite": 1},
                    {"name": "阿米娅", "rarity": 5, "elite": 2},
                    {"name": "澄闪", "rarity": 6, "elite": 2},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    cfg = AppConfig(
        data_dir=str(data_dir),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="riic-acc",
                name="基建测试号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    riic_res = client.post(
        "/api/riic/riic-acc/generate",
        params={"layout": "243", "shift_mode": "3shift", "first_shift_hour": "8"},
    )
    assert riic_res.status_code == 200
    body = riic_res.json()
    assert len(body["schedule"]["plans"]) == 3
    assert len(body["recommended_tasks"]) == 3
    assert Path(body["saved_path"]).is_file()

    pol_res = client.put(
        "/api/accounts/riic-acc/autopilot-policy",
        json={
            "enabled": True,
            "allow_event_clear": True,
            "event_clear_mode": "rush_all",
            "event_clear_tiers": ["normal", "ex", "s"],
            "allow_cert_redeem": True,
            "green_cert_mode": "tier1_tier2",
            "yellow_cert_mode": "pulls_258",
            "yellow_cert_reserve": 180,
        },
    )
    assert pol_res.status_code == 200
    dry = client.post("/api/autopilot/dry-run").json()
    summaries = [a["summary"] for a in dry["plan"]["actions"]]
    assert any("尽快全部打完" in s for s in summaries)
    assert any("满258换38抽" in s for s in summaries)


def test_riic_import_and_scheduler_sync_dry_run(tmp_path: Path) -> None:
    app = create_app(config_path=tmp_path / "missing.json", force_demo=True)
    client = TestClient(app)

    imp = client.post(
        "/api/riic/demo-doctor/import",
        json={
            "title": "可露希尔243三班倒",
            "plans": [
                {"name": "早班", "period": [["08:00", "16:00"]]},
                {"name": "中班", "period": [["16:00", "00:00"]]},
                {"name": "晚班", "period": [["00:00", "08:00"]]},
            ],
        },
    )
    assert imp.status_code == 200
    times = imp.json()["recommended_tasks"]
    assert [t["time"] for t in times] == ["00:00", "08:00", "16:00"]

    # Reject unsafe short prefix
    bad = client.post("/api/scheduler/sync", json={"times": times, "prefix": "ab", "dry_run": True})
    assert bad.status_code == 400

    # Dry-run sync with safe prefix
    ok = client.post(
        "/api/scheduler/sync",
        json={"times": times, "prefix": "ArknightsConsoleTest-", "dry_run": True},
    )
    assert ok.status_code == 200
    assert len(ok.json()["tasks"]) == 3


def test_vision_parsers_and_custom_shift_time(tmp_path: Path) -> None:
    from core.automation.vision import parse_activity_shop_from_ocr, parse_certs_and_weekly_from_ocr

    cert_hits = parse_certs_and_weekly_from_ocr(
        [
            {"text": "高级凭证 265"},
            {"text": "资质凭证 3400"},
            {"text": "本周剿灭 1800/1800"},
        ]
    )
    assert cert_hits["yellow_certs"] == 265
    assert cert_hits["green_certs"] == 3400
    assert cert_hits["annihilation_orundum"] == 1800

    shop_items = parse_activity_shop_from_ocr(
        [
            {"text": "活动主题家具套件 剩余 1"},
            {"text": "D32钢"},
            {"text": "剩余: 2"},
            {"text": "白马醇 剩余 5"},
        ],
        depot_counts={"D32钢": 3, "白马醇": 40},
    )
    assert shop_items[0]["category"] == "furniture"
    d32 = next(i for i in shop_items if i["name"] == "D32钢")
    assert d32["exchangeable_qty"] == 2
    assert d32["depot_qty"] == 3

    app = create_app(config_path=tmp_path / "missing.json", force_demo=True)
    client = TestClient(app)
    r = client.post(
        "/api/riic/demo-doctor/generate",
        params={"layout": "243", "shift_mode": "2shift", "first_shift_time": "06:35"},
    )
    assert r.status_code == 200
    assert any(t["time"] == "06:35" for t in r.json()["recommended_tasks"])
    assert any(t["time"] == "18:35" for t in r.json()["recommended_tasks"])

    scan = client.post("/api/vision/demo-doctor/scan-activity-shop")
    assert scan.status_code == 200
    assert len(scan.json()["items"]) >= 5


def test_read_only_operations_and_config_save_auto_collect(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    acc_dir = data_dir / "accounts" / "auto-1"
    acc_dir.mkdir(parents=True)
    (acc_dir / "latest_DepotData.json").write_text(
        json.dumps({"data": {"4006": 777, "30135": 4}}),
        encoding="utf-8",
    )

    cfg = AppConfig(
        data_dir=str(data_dir),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="auto-1",
                name="自动收集测试号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    # A first view can use the export without creating a collection record.
    ops = client.get("/api/operations").json()
    assert ops["auto_collect"]["last_collected_at"] is None
    assert not (data_dir / "state").exists()
    assert ops["accounts"][0]["state"]["certs"]["red_certs"] == 777
    cfg.accounts[0].name = "更新后的测试账号"
    client.put("/api/config", json=cfg.model_dump(mode="json")).raise_for_status()
    ops = client.get("/api/operations").json()
    assert ops["auto_collect"]["last_collected_at"] is not None
    assert ops["auto_collect"]["trigger"] == "config_saved"
    assert ops["accounts"][0]["state"]["certs"]["red_certs"] == 777
    shop = ops["auto_collect"]["accounts"]["auto-1"]["activity_shop"]
    assert len(shop["items"]) >= 5
    d32 = next(i for i in shop["items"] if i["name"] == "D32钢")
    assert d32["depot_qty"] == 4


def test_onboarding_discover_diagnostic_and_first_sync(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="onboard-1",
                name="新手测试号",
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    diag = client.get("/api/onboarding/diagnostic")
    assert diag.status_code == 200
    assert "Arknights Console Version:" in diag.json()["text"]

    sync = client.post(
        "/api/onboarding/first-sync",
        json={"launch_maa": False, "launch_emulator": False},
    )
    assert sync.status_code == 200
    assert sync.json()["ok"] is True
    assert any(s["step"] == "auto_collect" for s in sync.json()["steps"])
