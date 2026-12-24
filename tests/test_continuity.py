"""End-to-end batch tests: fake foreground, game pixels, OCR, clock waits and storage."""

import io
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_live_autopilot as live
from PIL import Image

from core.automation import continuity
from core.automation.ledger import Ledger
from core.services.game_progress import read_progress, recognize, record_progress


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setattr(continuity.Batch, "_wait", lambda self: self.check())
    return live.device.__wrapped__(tmp_path, monkeypatch)


def options(client, **params):
    res = client.post(live.BASE + "dry-run", json={"rounds": 4, "interval_seconds": 5, **params})
    assert res.status_code == 200, res.text
    return res.json()["plan"]


def execute(client, plan, spend=False):
    response = live.run(client, plan, confirm_batch=True, confirm_spend=spend)
    assert response.status_code == 202, response.text
    return live.completed(client)


def stage(code, *labels):
    return [
        live.home(),
        battle.frame("常态事务", "测试活动"),
        battle.frame(code),
        battle.detail(*labels, stage=code),
        battle.squad(),
        battle.settled(code),
    ]


def test_recognize_progress_without_assuming_missing_is_done():
    result = recognize(
        battle.frame(
            "活动任务",
            "通关 AB-1",
            "0/1",
            "AB-EX-1",
            "通关AB-EX-1突袭模式",
            "1/1",
            "通关AB-2",
            "通关AB-3",
            "已完成",
            "通关AB-4 0/1",
            "通关AB-4 1/1",
            "累计通关AB-1共10次",
            "0/1",
            "通关AB-TR-1",
            "0/1",
            "蚀刻章套组",
            "共计 10 枚 已获得 7 枚",
            "剿灭模式",
            "1200/1800",
            "保全派驻",
            "20/60",
            "8/24",
        ).lines
    )
    assert result["missions"] == {
        "AB-1": "open",
        "AB-EX-1#f#": "done",
        "AB-2": "unknown",
        "AB-3": "done",
        "AB-4": "unknown",
    }
    assert result["medals"] == {"obtained": 7, "total": 10}
    assert result["annihilation"] == 1200
    assert result["sss"] == {"strip": 20, "device": 8}
    assert (
        recognize(battle.frame("通关AB-1", "0/1", "蚀刻章", "已获得7枚", "保全派驻", "24/24").lines)
        == {}
    )
    assert not recognize(
        battle.frame("剿灭", "1/1800", "1800/1800", "蚀刻章", "共计5枚已获得6枚").lines
    )
    assert (
        recognize(battle.detail("首次掉落已领取", "三星首次掉落").lines)["first"]["AB-1"]
        == "unknown"
    )
    assert recognize(battle.detail("常规掉落").lines)["first"]["AB-1"] == "unknown"


def test_picture_cannot_mark_progress_or_write_ledger(tmp_path, monkeypatch):
    from core.services import catalog_ocr

    cfg = live.fixture_config(tmp_path)
    cfg.safety.read_only_mode = True
    monkeypatch.setattr(
        catalog_ocr,
        "run_windows_ocr",
        lambda img: battle.frame("活动任务", "通关AB-2", "0/1").lines,
    )
    buf = io.BytesIO()
    Image.new("RGB", (32, 64)).save(buf, format="PNG")
    with live.client_for(tmp_path, cfg) as client:
        response = client.post(
            "/api/accounts/fixture/progress/inspect",
            headers={"Content-Type": "image/png"},
            content=buf.getvalue(),
        )
        assert response.json()["observations"] == {"missions": {"AB-2": "open"}}
        assert not response.json()["verified"]
        assert not client.get("/api/accounts/fixture/briefing").json()["observations"]
        assert not Ledger(Path(cfg.data_dir)).path.exists()


def test_account_and_day_scope(tmp_path):
    acc = live.fixture_config(tmp_path).accounts[0]
    record_progress(acc, tmp_path, {"first": {"AB-1": "claimed"}}, "关卡详情")
    assert read_progress(acc, tmp_path)["first/AB-1"]["value"] == "claimed"
    assert not read_progress(acc, tmp_path, datetime.now(UTC) + timedelta(days=1))
    other = acc.model_copy(deep=True)
    other.autopilot.expected_uid = "98765432"
    assert not read_progress(other, tmp_path)
    other = acc.model_copy(deep=True)
    other.autopilot.event_name = "另一活动"
    assert not read_progress(other, tmp_path)


def test_two_rounds_bind_authorization_once(tmp_path, device):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    device.frames = stage("AB-1", "三星首次掉落") + stage("AB-2")
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client)
        assert not device.taps
        assert live.run(client, plan).status_code == 403
        assert live.run(client, plan, confirm_batch="true").status_code == 422
        result = execute(client, plan)
        assert result["state"] == "completed", result
        assert len(device.taps) == 12
        assert [r["round"] for r in result["results"]] == [1, 2]
        assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run - 2
        assert live.run(client, plan, confirm_batch=True).status_code == 403
        record = client.get("/api/accounts/fixture/briefing").json()
        assert record["observations"]["first/AB-1"]["value"] == "unclaimed"
        assert record["review"]["stages"] == {"AB-1": "verified", "AB-2": "verified"}


def test_scan_reorders_only_confirmed_targets(tmp_path, device):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])

    def inspect(page):
        return [
            live.home(),
            battle.frame("常态事务", "测试活动", "剿灭 1800/1800"),
            battle.frame("测试活动", "活动任务", "蚀刻章"),
            page,
            battle.frame("首页", "终端"),
        ]

    device.frames = (
        inspect(battle.frame("活动任务", "通关ZZ-8", "0/1", "通关AB-2", "0/1"))
        + inspect(battle.frame("蚀刻章套组", "共计10枚 已获得8枚"))
        + stage("AB-2")
        + stage("AB-1")
    )
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client, scan_event=True)
        response = execute(client, plan)
        assert response["state"] == "completed", response
        assert [r["target"] for r in response["batch"]["decisions"]] == ["测试活动", "AB-2", "AB-1"]
        assert response["batch"]["remaining"] == cfg.safety.max_actions_per_run - 2
        assert [r["verified_count"] for r in response["results"]] == [0, 1, 1]
        observations = client.get("/api/accounts/fixture/briefing").json()["observations"]
        assert observations["missions/AB-2"]["value"] == "open"
        assert observations["medals"]["value"]["obtained"] == 8
        assert observations["annihilation"]["value"] == 1800


def test_confirmed_first_reward_skips_without_claim(tmp_path, device):
    cfg = live.fixture_config(tmp_path)
    device.frames = stage("AB-1", "首通奖励已领取")
    with live.client_for(tmp_path, cfg) as client:
        res = execute(client, options(client))
        assert len(device.taps) == 3
        assert res["results"][0]["outcome"] == "skipped"
        assert not Ledger(Path(cfg.data_dir)).path.exists()


@pytest.mark.parametrize(
    "invalid",
    [
        {"rounds": 1},
        {"rounds": 25},
        {"rounds": True},
        {"delegations": 0},
        {"duration_minutes": 9999},
        {"farm_limit": -1},
        {"scan_event": "yes"},
        {"extra": 1},
        {"strategy": "unrestricted"},
    ],
)
def test_bounds_and_read_only(tmp_path, device, invalid):
    cfg = live.fixture_config(tmp_path)
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        assert client.post(live.BASE + "dry-run", json={"rounds": 3, **invalid}).status_code == 422
        plan = options(client)
        assert plan["executable_actions"] == 0
        assert live.run(client, plan, confirm_batch=True).status_code == 403
        assert not device.taps


@pytest.mark.parametrize(
    "failure", ["uid", "permission", "deadline", "game_day", "pending", "serial"]
)
def test_revalidate_between_rounds(tmp_path, device, monkeypatch, failure):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    device.frames = stage("AB-1") + stage("AB-2")

    def revoke(batch):
        if failure == "uid":
            device.frames[6].lines[0]["text"] = "UID:87654321"
        elif failure == "permission":
            cfg.accounts[0].autopilot.enabled = False
            (tmp_path / "config.json").write_text(cfg.model_dump_json(), encoding="utf-8")
        elif failure == "deadline":
            batch.deadline = 0
        elif failure == "game_day":
            monkeypatch.setattr(continuity, "game_date", lambda *a: "2099-01-02")
        elif failure == "pending":
            batch.ledger.claim(cfg.accounts[0], "event_clear", "AB-2", {"difficulty": "normal"})
        else:
            device.serial = "wrong-device"

    monkeypatch.setattr(continuity.Batch, "_wait", revoke)
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client))
        assert len(device.taps) == 6, result
        assert result["state"] == ("pending" if failure == "pending" else "partial"), result


def test_batch_does_not_retry_unknown_settlement_on_restart(tmp_path, device):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    device.frames[-1] = battle.settled(stage="AB-8")
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client))
        assert result["state"] == "pending" and len(result["pending"]) == 1
    with live.client_for(tmp_path, cfg) as client:
        assert options(client)["executable_actions"] == 0
        assert client.get(live.BASE + "status").json()["batch"] is None
        assert len(device.taps) == 5


def test_wait_holds_exclusion_and_honors_stop(tmp_path, device, monkeypatch):
    entered = threading.Event()

    def wait(batch):
        entered.set()
        batch.guard.emergency_stop.wait(3)
        batch.check()

    monkeypatch.setattr(continuity.Batch, "_wait", wait)
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    with live.client_for(tmp_path, cfg) as client:
        assert live.run(client, options(client), confirm_batch=True).status_code == 202
        assert entered.wait(3)
        assert client.get(live.BASE + "status").json()["batch"]["waiting_until"]
        assert client.post(live.BASE + "dry-run").status_code == 409
        assert client.post(live.BASE + "reset-stop").status_code == 409
        assert client.post(live.BASE + "stop").status_code == 200
        result = live.completed(client)
        assert result["state"] == "stopped"
        assert len(device.taps) == 6


def test_verified_sss_stops_after_caps(tmp_path, device):
    cfg = live.fixture_config(tmp_path, allow_event_clear=False, allow_sss=True, sss_map="测试地图")
    device.frames = [
        live.home(),
        battle.frame("常态事务"),
        battle.frame("常态事务", "保全派驻"),
        battle.sss_page(),
        battle.prompt(),
        battle.sss_page(60, 24),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client, delegations=3)
        assert live.run(client, plan, confirm_batch=True).status_code == 403
        result = execute(client, plan, spend=True)
        assert result["state"] == "completed" and result["batch"]["round"] == 1
        assert len(device.taps) == 5
        assert "60/60" in result["results"][0]["message"]


def test_material_farm_rechecks_stock_and_never_invents_new_access(tmp_path, device, monkeypatch):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"], event_clear_mode="rush_all")
    ledger = Ledger(Path(cfg.data_dir))
    for target in cfg.accounts[0].autopilot.event_stages:
        ledger.close(
            ledger.claim(cfg.accounts[0], "event_clear", target, {"difficulty": "normal"}),
            "verified",
            {"stage": target, "stars": 3, "difficulty": "normal"},
        )
    inventory = {
        "goal": 100,
        "at": datetime.now(UTC).isoformat(),
        "items": {
            "AB-1": {"id": "100", "cost": 20, "stock": 36},
            "AB-2": {"id": "101", "cost": 22, "stock": 12},
        },
    }

    def replenish(batch):
        inventory["items"]["AB-2"]["stock"] = 103
        inventory["at"] = datetime.now(UTC).isoformat()

    monkeypatch.setattr(continuity.Batch, "_wait", replenish)
    monkeypatch.setattr(continuity, "stock", lambda *args: json.loads(json.dumps(inventory)))
    now = datetime.now(UTC)
    scope = {
        "key": "fixture",
        "name": "测试活动",
        "start": now - timedelta(days=2),
        "end": now + timedelta(days=2),
    }
    monkeypatch.setattr(continuity, "active_presets", lambda *args: [scope])
    device.frames = stage("AB-2") + stage("AB-1")
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client, farm_limit=2)
        assert live.run(client, plan, confirm_batch=True).status_code == 403
        result = execute(client, plan, spend=True)
        assert [r["target"] for r in result["batch"]["decisions"]] == ["AB-2", "AB-1"], result
        assert len(device.taps) == 12
        assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run - 2
        assert not options(client, farm_limit=2)["executable_actions"]


@pytest.mark.parametrize(
    "strategy,first", [("ordered", "AB-1"), ("progress", "AB-2"), ("materials", "AB-3")]
)
def test_preview_ranking_never_creates_a_grant(tmp_path, device, strategy, first):
    cfg = live.fixture_config(tmp_path)
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        data = client.post(
            live.BASE + "simulate", json={"rounds": 4, "strategy": strategy, "scan_event": True}
        ).json()
        assert data["simulation"] and "plan_id" not in data
        assert data["decisions"][1]["target"] == first
        assert client.get(live.BASE + "status").json()["last_plan"] is None
        assert not Ledger(Path(cfg.data_dir)).path.exists() and not device.taps


def test_finish_while_waiting_without_emergency(tmp_path, device, monkeypatch):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])

    def finish(batch):
        assert batch.round == 1
        assert client.post(live.BASE + "finish").status_code == 200

    monkeypatch.setattr(continuity.Batch, "_wait", finish)
    with live.client_for(tmp_path, cfg) as client:
        assert client.post(live.BASE + "finish").status_code == 409
        result = execute(client, options(client))
        assert result["batch"]["round"] == 1 and not result["emergency_stop"]
        assert "按要求" in result["batch"]["reason"] and len(device.taps) == 6
        assert options(client)["actions"][0]["targets"] == ["AB-2"]


@pytest.mark.parametrize("regressed", [False, True])
def test_second_delegation_requires_consistent_progress(tmp_path, device, regressed):
    cfg = live.fixture_config(tmp_path, allow_event_clear=False, allow_sss=True, sss_map="测试地图")

    def visit(before, after):
        return [
            live.home(),
            battle.frame("常态事务"),
            battle.frame("常态事务", "保全派驻"),
            battle.sss_page(*before),
            battle.prompt(),
            battle.sss_page(*after),
        ]

    device.frames = (
        visit((10, 4), (20, 8))
        + [battle.frame("首页", "终端")]
        + visit((10 if regressed else 20, 8), (30, 12))
    )
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client, delegations=2), spend=True)
        assert result["state"] == ("partial" if regressed else "completed"), result
        assert sum(r["verified_count"] for r in result["results"]) == (1 if regressed else 2)
        assert len(device.taps) == (10 if regressed else 12)


def test_material_priority_with_actual_local_fixture_files_and_one_daily_slot(tmp_path, device):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"], max_auto_stages_per_day=1)
    acc = cfg.accounts[0]
    acc.maa_dir = str(tmp_path / "fixture-feed")
    acc.maa_export_dir = str(tmp_path / "fixture-export")
    now = datetime.now(UTC)

    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    write(
        Path(acc.maa_dir) / "cache/gui/StageActivityV2.json",
        {
            "Official": {
                "sideStoryStage": {
                    "fixture": {
                        "Activity": {
                            "StageName": "测试活动",
                            "UtcStartTime": (now - timedelta(days=1)).isoformat(),
                            "UtcExpireTime": (now + timedelta(days=1)).isoformat(),
                        },
                        "Stages": [
                            {"Value": "AB-1", "Drop": "100"},
                            {"Value": "AB-2", "Drop": "101"},
                        ],
                    }
                }
            }
        },
    )
    write(
        Path(acc.maa_dir) / "resource/stages.json",
        [
            {"code": code, "apCost": 20, "dropInfos": [{"dropType": "NORMAL_DROP", "itemId": item}]}
            for code, item in [("AB-1", "100"), ("AB-2", "101")]
        ],
    )
    write(
        Path(cfg.data_dir) / "state/operations.json",
        {"fixture": {"event": {"active_event": "测试活动", "material_target": 80}}},
    )
    write(
        Path(acc.maa_export_dir) / "latest_DepotData.json",
        {"syncTime": now.isoformat(), "data": {"100": 50, "101": 10}},
    )
    device.frames = stage("AB-2")
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client, strategy="materials")
        assert plan["actions"][0]["targets"] == ["AB-1", "AB-2"]
        result = execute(client, plan)
        assert len(device.taps) == 6 and result["batch"]["round"] == 1, result
        assert "70 件" in result["batch"]["decisions"][0]["reason"]
        assert not options(client, strategy="materials", farm_limit=2)["executable_actions"]


def test_no_farm_with_pre_period_incomplete_or_manual_receipt(tmp_path):
    cfg = live.fixture_config(
        tmp_path, event_stages=["AB-1", "AB-2", "AB-3"], event_clear_mode="rush_all"
    )
    acc = cfg.accounts[0]
    ledger = Ledger(Path(cfg.data_dir))
    for target, kind, stars in [
        ("AB-1", "manual_applied", 3),
        ("AB-2", "verified", 2),
        ("AB-3", "verified", 3),
    ]:
        ledger.close(
            ledger.claim(acc, "event_clear", target, {"difficulty": "normal"}),
            kind,
            {"stage": target, "stars": stars, "difficulty": "normal"},
        )
    assert ledger.farmable(acc) == {"AB-3"}
    assert not ledger.farmable(acc, start=datetime.now(UTC) + timedelta(hours=1))
    assert not ledger.farmable(acc, synced=datetime.now(UTC) - timedelta(hours=1))


def test_scan_unchanged_hub_never_counts_as_mission_page(tmp_path, device):
    cfg = live.fixture_config(tmp_path)
    hub = battle.frame("测试活动", "活动任务", "蚀刻章")
    device.frames = [live.home(), battle.frame("常态事务", "测试活动"), hub, hub]
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client, scan_event=True))
        assert result["results"][0]["outcome"] == "blocked" and len(device.taps) == 3
        assert not Ledger(Path(cfg.data_dir)).path.exists()


def test_windows_ocr_split_medal_glyph():
    rows = battle.frame("蚀 亥 刂 章 套 组", "共 计 1 0 枚 已 获 得 7 枚").lines
    assert recognize(rows) == {"medals": {"obtained": 7, "total": 10}}


def test_one_shared_budget_and_no_duplicate_exchange(tmp_path, device, monkeypatch):
    from core.automation import purchases

    cfg = live.fixture_config(
        tmp_path,
        allow_activity_shop=True,
        activity_shop_mode="priority_only",
        activity_shop_items=["furniture"],
        max_event_spend=60,
        allow_sss=True,
        sss_map="测试地图",
    )
    cfg.safety.allow_spend_currency = True
    cfg.safety.max_actions_per_run = 2
    called = []

    def redeem(session):
        called.append(session.step)
        session.home()
        facts = {"currency": "event", "cost": 30, "before": 80, "quantity": 1, "tier": 0}
        session.begin("测试商品", facts)
        session.verified({**facts, "item": "测试商品", "after": 50})
        return "模拟兑换"

    monkeypatch.setattr(purchases, "activity_shop_redeem", redeem)
    device.frames = stage("AB-1") + [live.home()]
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client, strategy="ordered"), spend=True)
        assert called == ["activity_shop_redeem"]
        assert result["batch"]["remaining"] == 0 and not result["pending"], result
        assert result["batch"]["round"] == 2 and "用尽" in result["batch"]["reason"]


def test_task_complete_skips_only_normal_mission_no_fabricated_receipt(tmp_path, device):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    device.frames = [
        live.home(),
        battle.frame("常态事务", "测试活动"),
        battle.frame("测试活动", "活动任务"),
        battle.frame("活动任务", "通关AB-1", "1/1", "通关AB-2突袭模式", "1/1"),
        battle.frame("首页", "终端"),
        live.home(),
        battle.frame("常态事务", "测试活动"),
        battle.frame("测试活动", "活动任务"),
        battle.frame("首页", "终端"),
    ] + stage("AB-2")
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client, scan_event=True))
        assert result["state"] == "completed", result
        assert [r["target"] for r in result["batch"]["decisions"]] == ["测试活动", "AB-2"]
        assert Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["stages"] == {"AB-2": "verified"}


def test_accounts_alternate_and_share_one_budget(tmp_path, device, monkeypatch):
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    cfg.safety.max_actions_per_run = 3
    second = cfg.accounts[0].model_copy(deep=True)
    second.id = "second"
    second.autopilot.expected_uid = "87654321"
    second.emulator.adb_endpoint = "fixture-002"
    cfg.accounts.append(second)
    other = live.FakeAdapter()
    other.serial = second.emulator.adb_endpoint
    other.frames[0].lines[0]["text"] = "UID:87654321"
    device.frames = stage("AB-1") + stage("AB-2")
    monkeypatch.setattr(
        live.session,
        "create_emulator_adapter",
        lambda setting: {other.serial: other, device.serial: device}[setting.adb_endpoint],
    )
    monkeypatch.setattr(
        live.session,
        "run_windows_ocr",
        lambda im: next(f.lines for f in device.frames + other.frames if f.image is im),
    )
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client))
        assert result["state"] == "completed", result
        assert [(r["round"], r["account_id"]) for r in result["results"]] == [
            (1, "fixture"),
            (1, "second"),
            (2, "fixture"),
        ]
        assert (len(device.taps), len(other.taps)) == (12, 6)
        assert result["batch"]["remaining"] == 0
        assert set(read_progress(second, Path(cfg.data_dir))) == {"first/AB-1"}


def test_must_not_retry_exchange_when_rounds_and_budget_remain(tmp_path, device, monkeypatch):
    from core.automation import purchases

    cfg = live.fixture_config(
        tmp_path,
        allow_event_clear=False,
        allow_activity_shop=True,
        activity_shop_mode="priority_only",
        activity_shop_items=["furniture"],
        max_event_spend=60,
    )
    cfg.safety.allow_spend_currency = True
    called = []

    def empty(session):
        called.append(session.step)
        session.home()
        return "商品售罄"

    monkeypatch.setattr(purchases, "activity_shop_redeem", empty)
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client, options(client, rounds=24), spend=True)
        assert called == ["activity_shop_redeem"] and result["batch"]["round"] == 1
        assert not device.taps and result["batch"]["remaining"] == cfg.safety.max_actions_per_run


def test_inspect_never_includes_battles_spending_or_delegation(tmp_path, device):
    cfg = live.fixture_config(
        tmp_path,
        allow_activity_shop=True,
        activity_shop_mode="priority_only",
        activity_shop_items=["furniture"],
        max_event_spend=60,
        allow_sss=True,
        sss_map="测试地图",
    )
    cfg.safety.allow_spend_currency = True
    menu = battle.frame("首页", "终端")
    device.frames = [
        live.home(),
        battle.frame("常态事务", "测试活动"),
        battle.frame("测试活动", "活动任务"),
        battle.frame("活动任务", "通关AB-1", "0/1"),
        menu,
        live.home(),
        battle.frame("常态事务", "测试活动"),
        battle.frame("测试活动", "活动任务"),
        menu,
        live.home(),
        battle.frame("常态事务"),
        battle.frame("常态事务", "保全派驻"),
        battle.sss_page(20, 8, checked=False),
        menu,
        live.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = options(client, strategy="inspect", farm_limit=12, delegations=8)
        assert [r["step"] for r in plan["actions"]] == ["event_scan", "sss_scan"]
        result = execute(client, plan)
        assert result["state"] == "completed" and result["batch"]["round"] == 2, result
        assert all(r["outcome"] == "observed" for r in result["results"])
        assert not Ledger(Path(cfg.data_dir)).path.exists()
        assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run
        seen = read_progress(cfg.accounts[0], Path(cfg.data_dir))
        assert seen["sss"]["value"] == {"strip": 20, "device": 8}
        assert seen["missions/AB-1"]["value"] == "open"
