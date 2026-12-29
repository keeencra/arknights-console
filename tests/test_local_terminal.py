"""Synthetic terminal parity scenarios. Only local fixtures and the ASGI transport."""

import base64
import hashlib
import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.automation.ledger import Ledger
from core.automation.purchases import _allowed_event
from core.automation.vision import parse_certs_and_weekly_from_ocr
from core.config import (
    AccountConfig,
    AppConfig,
    AutopilotAccountPolicy,
    EmulatorConfig,
    save_config,
)
from core.planners.monthly_card import BEIJING_TZ
from core.planners.operations import WeeklyTrackerState, get_operations_overview
from core.services import snapshots
from core.services.field_log import field_log
from core.services.materials import active_presets, material_plan
from core.services.periods import detect_weekly_from_maa_logs, windows
from server.app import create_app


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("Unexpected external call"))
    for target in (
        "subprocess.Popen",
        "core.services.collector.create_emulator_adapter",
        "core.automation.vision.create_emulator_adapter",
        "urllib.request.urlopen",
        "server.app.create_emulator_adapter",
        "core.services.onboarding.run_maa_wakeup_and_update",
    ):
        monkeypatch.setattr(target, forbidden)
    return AppConfig(
        data_dir=str(tmp_path / "isolated"),
        accounts=[
            AccountConfig(
                id=i, name=i, enabled=i != "disabled", emulator=EmulatorConfig(type="none")
            )
            for i in ("first", "second", "disabled")
        ],
    )


@pytest.fixture
def http(cfg, tmp_path):
    with TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json"))) as client:
        yield client


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def log(path, *rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(
        "\n".join(f"[{at.astimezone():%Y-%m-%d %H:%M:%S}.123][INF] {text}" for at, text in rows),
        encoding="utf-8",
    )


def event(chain, task):
    return "Assistant::append_callback | SubTaskCompleted " + json.dumps(
        {"taskchain": chain, "details": {"task": task}}
    )


def test_two_different_0400_boundaries():
    reset = datetime(2026, 2, 16, 4, tzinfo=BEIJING_TZ)
    for key in ("sss", "annihilation"):
        assert windows(reset - timedelta(seconds=1))[key][1] == reset
        assert windows(reset)[key][0] == reset
    assert windows(reset)["sss"][1].day == 16
    assert windows(reset)["sss"][1].month == 3
    assert windows(reset)["annihilation"][1].day == 23
    assert windows(reset.replace(month=1, day=4))["sss"][0].year == 2025


@pytest.mark.parametrize(
    "msg",
    [
        "保全派驻 任务完成",
        "完成任务: 保全派驻",
        "未达到剿灭上限",
        "掉落统计：\n无关行\n剿灭 1800/1800",
        "剿灭 1801/1800",
        '任务内容 {"msg":"合成玉已达上限"}',
    ],
)
def test_inconclusive_or_old_records_do_not_complete_modes(tmp_path, msg):
    now = datetime(2026, 12, 21, 5, tzinfo=BEIJING_TZ)
    log(
        tmp_path / "debug/gui.log",
        (now - timedelta(hours=2), "合成玉已达上限"),
        (now, msg),
        (now + timedelta(seconds=1), "剿灭已满"),
    )
    assert not detect_weekly_from_maa_logs(tmp_path, now)


def test_current_log_receipts_persist_until_reset(tmp_path):
    now = datetime(2026, 12, 21, 5, tzinfo=BEIJING_TZ)
    gui = tmp_path / "debug/gui.log"
    log(gui, (now, "<12> 某某 掉落统计：\n龙门币: 5 (+2)\n剿灭模式： 1200 / 1800"))
    state = WeeklyTrackerState(sss_completed=True)
    state.current_period(now, str(tmp_path))
    assert state.annihilation_orundum == 1200 and state.annihilation_source == "gui.log"
    assert not state.sss_completed
    core = tmp_path / "debug/asst.log"
    log(
        core,
        (
            now + timedelta(minutes=3),
            "Assistant::append_callback | SubTaskExtraInfo "
            + json.dumps(
                {
                    "class": "asst::StageDropsTaskPlugin",
                    "details": {"annihilation_weekly_process": [1800, 1800]},
                }
            ),
        ),
    )
    state.current_period(now + timedelta(minutes=4), str(tmp_path))
    assert state.annihilation_orundum == 1800 and state.annihilation_source == "asst.log"
    gui.unlink()
    core.unlink()
    state.current_period(now + timedelta(days=1), str(tmp_path))
    assert state.annihilation_orundum == 1800
    state.current_period(now + timedelta(days=7), str(tmp_path))
    assert not state.annihilation_at and state.annihilation_orundum == 0
    assert not parse_certs_and_weekly_from_ocr([{"text": "21800/1800"}])


def test_manual_progress_does_not_relabel_old_data_or_trust_source(http, cfg):
    url = "/api/operations/first"
    folder = Path(cfg.data_dir)
    write(
        folder / "state/operations.json",
        {"first": {"weekly": {"annihilation_orundum": 1800, "sss_completed": True}}},
    )
    original = http.get("/api/operations").json()["accounts"][0]["state"]
    assert not original["weekly"]["sss_completed"]
    assert not original["weekly"]["annihilation_at"]
    stale = original["weekly"].copy()
    original["weekly"].update(
        annihilation_orundum=510, annihilation_source="OCR", sss_completed=True
    )
    res = http.put(url, json=original)
    assert res.status_code == 200
    week = res.json()["state"]["weekly"]
    assert week["annihilation_note"] == 510 and week["sss_at"]
    assert not week["annihilation_source"] and week["annihilation_at"] is None
    assert http.put(url, json={"weekly": stale}).status_code == 409
    week["sss_until"] = "2020-01-16T04:00:00+08:00"
    assert http.put(url, json={"weekly": week}).status_code == 409


def test_verified_sss_counter_pair_requires_matching_uid_and_cycle(cfg):
    root = Path(cfg.data_dir)
    ledger = Ledger(root)
    acc = cfg.accounts[0]
    acc.autopilot.expected_uid = "123456"
    token = ledger.claim(acc, "sss_delegate", "地图", {"cards": 2})
    assert not get_operations_overview(cfg, root)["accounts"][0]["computed"]["sss_rewards"]
    ledger.close(token, "verified", {"strip": 60, "device": 23})
    results = get_operations_overview(cfg, root)["accounts"]
    assert results[0]["computed"]["sss_rewards"]["complete"] is False
    assert results[1]["computed"]["sss_rewards"] is None
    ledger.close(
        ledger.claim(acc, "sss_delegate", "地图", {"cards": 2}),
        "verified",
        {"strip": 60, "device": 24},
    )
    assert get_operations_overview(cfg, root)["accounts"][0]["computed"]["sss_rewards"]["complete"]
    now = datetime.now(UTC)
    assert ledger.sss_rewards(acc, now + timedelta(days=5), now + timedelta(days=6)) is None
    acc.autopilot.expected_uid = "987654"
    assert get_operations_overview(cfg, root)["accounts"][0]["computed"]["sss_rewards"] is None


def test_core_callbacks_keep_currency_sessions_separate(tmp_path):
    now = datetime(2026, 12, 21, 5, tzinfo=BEIJING_TZ)
    log(
        tmp_path / "debug/asst.log",
        (now - timedelta(hours=2), event("Mall", "VisitNext")),
        (now, "has InfrastClueVacancy No1"),
        (now, "no InfrastClueVacancy No2"),
        (now, event("Infrast", "GetClue")),
        (now, event("Mall", "VisitNext")),
        (now, event("Mall", "VisitLimited")),
        (now, "CreditShopping: start"),
        (now, "credit: 450"),
        (now, event("Mall", "CreditShop-Bought")),
        (now, "credit: 320"),
        (now, event("Mall", "CreditShop-Bought")),
        (now, "CreditShopping: start"),
        (now, "credit: 60"),
        (
            now,
            "Assistant::append_callback | SubTaskExtraInfo "
            + json.dumps(
                {
                    "taskchain": "Infrast",
                    "what": "CustomInfrastRoomOperators",
                    "details": {
                        "facility": "Mfg",
                        "index": 1,
                        "names": ["示例干员"],
                        "secret": "private",
                    },
                }
            ),
        ),
    )
    today = field_log(str(tmp_path), now)["core"]
    assert today["visits"] == 1 and today["limit"]
    assert today["vacancies"] == {"1": True, "2": False} and today["clues"]["收取线索"] == 1
    assert today["balance"] == 60 and [p["cost"] for p in today["purchases"]] == [130, None]
    assert today["rooms"][0]["operators"] == ["示例干员"]
    assert "private" not in str(today)


@pytest.mark.parametrize("seconds,expected", [(12, "招聘许可"), (16, None)])
def test_credit_product_needs_single_slot_and_timely_confirmation(tmp_path, seconds, expected):
    now = datetime(2026, 12, 21, 5, tzinfo=BEIJING_TZ)
    at = now - timedelta(seconds=seconds)
    log(
        tmp_path / "debug/asst.log",
        (at, "CreditShopping: start"),
        (at, "credit: 450"),
        (
            at,
            "Proceed [{ text: 招聘许可, rect: [ 13, 157, 33, 33 ], score: 0.97 }, { text: -50%, rect: [ 15, 171, 18, 18 ], score: 0.91 }]",
        ),
        (at, "Click with scaled coordinates (156, 231)"),
        (at, event("Mall", "CreditShop-BuyIt")),
        (now, event("Mall", "CreditShop-Bought")),
        (now, "credit: 360"),
    )
    purchase = field_log(str(tmp_path), now)["core"]["purchases"][0]
    assert purchase["cost"] == 90 and purchase.get("name") == expected
    if expected:
        assert purchase["discount"] == 50


def test_access_is_read_only_and_does_not_return_uid(cfg, tmp_path):
    acc = cfg.accounts[0]
    acc.autopilot.enabled = True
    acc.autopilot.expected_uid = "98217654"
    acc.autopilot.allow_activity_shop = True
    root = Path(cfg.data_dir)
    ledger = Ledger(root)
    ledger.claim(acc, "activity_shop_redeem", "测试", {"cost": 1})
    with TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json"))) as client:
        access = client.get("/api/accounts/first/briefing").json()["access"]
        assert access["read_only"] and not access["spending"]
        assert "1 笔未决" in str(access) and "全局货币支出" in str(access)
        assert "98217654" not in str(access)
        assert len(ledger.pending()) == 1


def test_broken_operations_are_not_overwritten(http, cfg):
    path = Path(cfg.data_dir) / "state/operations.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken")
    assert http.put("/api/operations/first", json={}).status_code == 409
    assert path.read_text() == "broken"


def test_missing_currency_is_not_zero_and_stale_markers_do_not_carry(cfg):
    root = Path(cfg.data_dir)
    write(root / "accounts/first/latest_DepotData.json", {"data": {"4005": 0, "4004": 309}})
    write(
        root / "state/operations.json",
        {
            "first": {
                "certs": {"green_tier1_done": True, "yellow_258_ready": True, "period": "2023-01"}
            }
        },
    )
    row = get_operations_overview(cfg, root)["accounts"][0]
    assert row["computed"]["depot_certs"] == {"green": 0, "yellow": 309, "red": None}
    assert not row["state"]["certs"]["green_tier1_done"]
    assert not row["state"]["certs"]["yellow_258_ready"]


def test_activity_requires_current_stock_and_unique_drop_preset(cfg, tmp_path):
    now = datetime(2026, 12, 21, 10, tzinfo=BEIJING_TZ)
    account = cfg.accounts[0]
    account.maa_dir = str(tmp_path)
    activity = {
        "StageName": "测试活动",
        "UtcStartTime": "2026-12-17T00:00:00Z",
        "UtcExpireTime": "2026-12-25T00:00:00Z",
    }
    stages = [
        {"Value": "AB-6", "Drop": 30013},
        {"Value": "1-7", "Drop": 30013},
        {"Value": "AB-7", "Drop": "30043"},
    ]
    write(
        tmp_path / "cache/gui/StageActivityV2.json",
        {"Official": {"sideStoryStage": {"test": {"Activity": activity, "Stages": stages}}}},
    )
    write(
        tmp_path / "resource/stages.json",
        [
            {
                "code": "AB-6",
                "apCost": 21,
                "dropInfos": [{"dropType": "NORMAL_DROP", "itemId": "30013"}],
            }
        ],
    )
    active = active_presets(account, now)
    snapshot = {"depot": {"synced_at": now.isoformat()}, "depot_counts": {"30013": 0, "30043": 5}}

    def plan(name="测试活动"):
        return material_plan(account, active, name, snapshot, now)

    assert not plan()["issue"]
    assert len(plan()["rows"]) == 2
    assert plan()["rows"][0]["stock"] == 0 and plan()["rows"][0]["cost"] == 21
    assert plan()["rows"][1]["cost"] is None
    assert plan("其他活动")["issue"]
    for stamp in (None, "2026-12-21T03:59:00+08:00", "2026-12-23T09:00:00+08:00"):
        snapshot["depot"]["synced_at"] = stamp
        assert plan()["issue"]
    snapshot["depot"]["synced_at"] = now.isoformat()
    del snapshot["depot_counts"]["30043"]
    assert plan()["issue"] and plan()["rows"][1]["stock"] is None
    active[0]["stages"].append(stages[0])
    assert not plan()["rows"] and plan()["issue"]


def test_exact_names_never_expand_category_and_deny_wins():
    policy = AutopilotAccountPolicy(
        activity_shop_items=["module_blocks"], activity_shop_names=["数据增补条", "寻访凭证"]
    )
    assert _allowed_event(policy, "数据增补条", False)
    assert not _allowed_event(policy, "数据增补仪", False)
    assert not _allowed_event(policy, "寻访凭证", False)
    policy.activity_shop_excluded = ["数据 增补条"]
    assert not _allowed_event(policy, "数据增补条", False)
    policy.activity_shop_names = []
    assert not _allowed_event(policy, "数据增补条", False)
    assert _allowed_event(policy, "数据增补仪", False)


CATALOG = "/api/accounts/first/collection"


def test_machine_resources_are_not_account_progress(cfg, tmp_path):
    maa = tmp_path / "synthetic-maa"
    cfg.accounts[0].maa_dir = str(maa)
    cfg.accounts[0].maa_profile = "fixture"
    res = maa / "resource"
    write(
        maa / "config/gui.new.json",
        {
            "Current": "wrong",
            "Configurations": {
                "fixture": {
                    "TaskQueue": [
                        {
                            "TaskType": "Roguelike",
                            "Theme": "Demo",
                            "IsEnable": False,
                            "Token": "private",
                        }
                    ]
                }
            },
        },
    )
    write(
        res / "roguelike/Demo/shopping.json", {"priority": [{"name": "藏品一", "effect": "加成"}]}
    )
    write(res / "roguelike/Demo/autopilot/关卡一.json", {})
    write(res / "tasks/Roguelike/Demo.json", {"Demo@Roguelike@SelectTheme": {"text": ["主题一"]}})
    write(res / "tasks/RA/Reclamation3.json", {"node": {"doc": "RA-1 入口"}})
    write(res / "stages.json", [{"stageId": "main_01", "code": "1-1"}])
    write(
        Path(cfg.data_dir) / "catalog/levels.json",
        {
            "data": [
                {"stage_id": sid, "cat_three": "1-1", "cat_two": "第一章"}
                for sid in ("main_01", "main_01#f#")
            ]
        },
    )
    write(
        Path(cfg.data_dir) / "catalog/medal_table.json",
        {"medalList": [{"medalName": "示例章", "medalId": "a"}]},
    )
    with TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json"))) as client:
        view = client.get(CATALOG).json()
        assert not (Path(cfg.data_dir) / "state").exists()
        assert len(view["items"]) == 6 and all(not row["status"] for row in view["items"])
        assert "private" not in str(view) and view["queue"][0]["enabled"] is False
        assert "1-1 · 突袭" in str(view) and "主题一" in str(view)
        key = view["items"][0]["key"]
        saved = client.put(
            CATALOG, json={"revision": view["revision"], "key": key, "status": "完成"}
        ).json()
        assert sum(i["status"] == "完成" for i in saved["items"]) == 1
        assert client.get(CATALOG).json()["revision"] == saved["revision"]


def test_image_match_is_local_exact_unambiguous_and_read_only(http, cfg, monkeypatch):
    root = Path(cfg.data_dir)
    write(
        root / "catalog/levels.json",
        {
            "data": [
                {"stage_id": "main_" + str(i), "cat_three": name}
                for i, name in enumerate(["1-1", "1-10", "2-1", "2-1"])
            ]
        },
    )
    ocr = Mock(return_value=[{"text": "1 - 10"}, {"text": "2-1"}, {"text": "private"}])
    monkeypatch.setattr("core.services.catalog_ocr.run_windows_ocr", ocr)
    key = http.get(CATALOG).json()["items"][1]["key"]
    url = CATALOG + "/inspect"
    buf = io.BytesIO()
    Image.new("RGB", (128, 60)).save(buf, format="PNG")
    headers = {"Content-Type": "image/png"}
    assert http.post(url, content=b"invalid", headers=headers).status_code == 400
    assert (
        http.post(url, content=b"text", headers={"Content-Type": "text/plain"}).status_code == 415
    )
    assert http.post(url, content=buf.getvalue(), headers=headers).json() == {
        "matches": [key],
        "ambiguous": 1,
    }
    assert not (root / "state").exists()
    assert not list(root.rglob("*.png"))
    assert ocr.call_count == 1
    monkeypatch.setattr("core.services.catalog_ocr.MAX_BYTES", 10)
    assert http.post(url, content=buf.getvalue(), headers=headers).status_code == 413


def test_manual_note_never_replaces_log_observation(cfg, tmp_path):
    acc = cfg.accounts[0]
    acc.maa_dir = str(tmp_path / "synthetic")
    log(Path(acc.maa_dir) / "debug/gui.log", (datetime.now(UTC), "剿灭 1200/1800"))
    with TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json"))) as client:
        state = client.get("/api/operations").json()["accounts"][0]["state"]
        state["weekly"]["annihilation_note"] = 1800
        week = client.put("/api/operations/first", json=state).json()["state"]["weekly"]
        assert week["annihilation_note"] == 1800
        assert week["annihilation_orundum"] == 1200 and week["annihilation_source"] == "gui.log"


def test_changes_require_account_and_revision(http, cfg):
    view = http.get(CATALOG).json()
    other = CATALOG.replace("first", "second")
    assert http.get(CATALOG.replace("first", "disabled")).status_code == 404
    assert not view["items"]
    change = {"revision": view["revision"], "kind": "蚀刻章", "name": "手工登记", "status": "追踪"}
    saved = http.put(CATALOG, json=change).json()
    assert saved["items"][0]["status"] == "追踪"
    assert http.put(CATALOG, json=change).status_code == 409
    assert http.put(other, json=change).status_code == 409
    assert not http.get(other).json()["items"]
    key = saved["items"][0]["key"]
    clear = {"revision": saved["revision"], "key": key, "status": "清除"}
    assert not http.put(CATALOG, json=clear).json()["items"]
    path = Path(cfg.data_dir) / "state/collection-official-first.json"
    path.write_text("broken")
    assert http.get(CATALOG).status_code == 409
    assert http.put(CATALOG, json=change).status_code == 409
    assert path.read_text() == "broken"


def test_archive_whitelist_diff_and_isolated_extract(http, cfg):
    root = Path(cfg.data_dir)
    original = root / "state/operations.json"
    write(original, {"first": {}})
    write(root / "config.json", {"secret": "private"})
    write(root / "state/autopilot.sqlite3", {"secret": "private"})
    write(root / "riic/riic-first-243.json", {"plans": []})
    write(root / "accounts/first/latest_DepotData.json", {"data": {}})
    assert not http.get("/api/snapshots").json()
    assert not (root / "snapshots").exists()
    assert http.post("/api/snapshots", json={"confirm": False}).status_code == 400
    key = http.post("/api/snapshots", json={"confirm": True}).json()["id"]
    assert http.get("/api/snapshots").json()[0]["id"] == key
    url = "/api/snapshots/" + key
    write(original, {"second": {}})
    (root / "riic/riic-first-243.json").unlink()
    write(root / "riic/riic-second-252.json", {})
    rows = http.get(url).json()
    assert len(rows) == 4 and {r["status"] for r in rows} == {"相同", "有变化", "仅快照", "仅当前"}
    assert http.post(url + "/extract", json={"confirm": 0}).status_code == 422
    out = Path(http.post(url + "/extract", json={"confirm": True}).json()["destination"])
    assert out.parent == root / "recovered"
    assert json.loads((out / "state/operations.json").read_text()) == {"first": {}}
    assert json.loads(original.read_text()) == {"second": {}}
    assert not (out / "config.json").exists() and not (out / "state/autopilot.sqlite3").exists()
    assert len(list(out.rglob("*.json"))) == 3
    (root / "snapshots" / (key + ".json")).write_bytes(b"changed")
    assert http.get(url).status_code == 409
    assert http.post(url + "/extract", json={"confirm": True}).status_code == 409
    assert len(list(out.parent.iterdir())) == 1


@pytest.mark.parametrize(
    "name",
    [
        "../config.json",
        r"..\config.json",
        "state/autopilot.sqlite3",
        "state/operations.json:secret",
        "C:/config.json",
    ],
)
def test_recomputed_digest_cannot_extract_forbidden_paths(name, tmp_path):
    stamp = "20261221T235959123456Z"
    raw = json.dumps(
        {"version": 1, "time": stamp, "files": {name: base64.b64encode(b"{}").decode()}}
    ).encode()
    key = stamp + "-" + hashlib.sha256(raw).hexdigest()
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "snapshots" / (key + ".json")).write_bytes(raw)
    with pytest.raises(ValueError):
        snapshots.extract_snapshot(tmp_path, key)
    assert not (tmp_path / "recovered").exists()


def test_archive_rejects_link(cfg, tmp_path):
    root = Path(cfg.data_dir)
    outside = tmp_path / "outside.json"
    write(outside, {})
    (root / "state").mkdir(parents=True)
    os.link(outside, root / "state/operations.json")
    with pytest.raises(ValueError):
        snapshots.create_snapshot(cfg, root)


def test_demo_never_reads_or_saves_archives_and_catalog_data(monkeypatch):
    reject = Mock(side_effect=AssertionError("demo touched live data"))
    monkeypatch.setattr("core.services.collection.collection", reject)
    monkeypatch.setattr("core.services.snapshots.list_snapshots", reject)
    with TestClient(create_app(force_demo=True)) as client:
        path = CATALOG.replace("first", "demo-doctor")
        assert client.get(path).json()["items"]
        assert client.get(CATALOG).status_code == 404
        assert client.put(path, json={"revision": "0" * 64, "status": "完成"}).status_code == 403
        assert client.get("/api/snapshots").status_code == 403
        assert client.post("/api/snapshots", json={"confirm": True}).status_code == 403


def test_long_snapshot_restores_under_verified_directory_without_overwriting(cfg, tmp_path):
    from core.services.modules import plan_file

    # Force both staging and final planned filenames past MAX_PATH on Windows.
    root = tmp_path / ("测试目录" * 14) / ("备份" * 28)
    name = plan_file(cfg.accounts[0])
    owned = snapshots._io_root(root)
    write(owned / name, {"revision": 1})
    key = snapshots.create_snapshot(cfg, root)
    assert snapshots.list_snapshots(root)[0]["id"] == key
    write(owned / name, {"revision": 2})
    assert snapshots.compare_snapshot(cfg, root, key) == [
        {"name": name, "status": "有变化", "bytes": len((owned / name).read_bytes())}
    ]
    result = Path(snapshots.extract_snapshot(root, key))
    assert result.parent.samefile(owned / "recovered")
    assert json.loads((result / name).read_bytes()) == {"revision": 1}
    assert json.loads((owned / name).read_bytes()) == {"revision": 2}
    with pytest.raises(ValueError):
        snapshots.extract_snapshot(root, "../" + key)
