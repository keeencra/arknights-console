"""Only a synthetic CN matrix, temporary ledger, virtual clock and scripted device."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_activity_daily as activity
import test_growth_currency_shop as quotes
import test_growth_daily as budget
import test_growth_resources_daily as resources
import test_growth_sanity as sanity
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import penguin_stats
from server.openings import NoticeSync


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network access for a scripted drop estimate")

    monkeypatch.setattr(NoticeSync, "configure", lambda self: None)
    monkeypatch.setattr(penguin_stats, "fetch", forbidden)
    return sanity.clock.__wrapped__(monkeypatch)


def setup(tmp_path, now, case):
    cfg = mat.setup(
        tmp_path, **sanity.LINK, growth_resources=True, growth_penguin=case != "disabled",
        material_mode="growth", material_goals=[], material_farm=True, sanity_runs=3,
        material_stages=["1-7"] if case == "restricted" else ["1-7", "1-8"],
        stages=[mat.stage("1-7", 6, "30012") | {"stageId": "main_01-07"},
                mat.stage("1-8", 8, "30012") | {"stageId": "main_01-08"}],
    )
    tr.export(cfg, op=resources.UNPROMOTED)
    tr.save(cfg, resources.PROMOTE, reserve=0, craft=False)
    ledger = Ledger(Path(cfg.data_dir))
    common = {"item_id": "30012", "name": "固源岩", "times": 1000,
              "start": int((now - timedelta(days=30)).timestamp() * 1000), "end": None}
    checked = now - timedelta(hours=25) if case == "stale" else now
    ledger.save_penguin_notice(checked, [
        common | {"stage_id": "main_01-07", "stage": "1-7", "cost": 6, "quantity": 200},
        common | {"stage_id": "main_01-08", "stage": "1-8", "cost": 8, "quantity": 900},
    ], "已核实")
    return cfg, ledger


@pytest.mark.parametrize("case", ["enabled", "disabled", "stale", "restricted"])
def test_replay_uses_reliable_authorized_samples_and_only_real_inventory(tmp_path, device, clock, case):
    cfg, ledger = setup(tmp_path, clock.instant, case)
    account, day = cfg.accounts[0], game_date(clock.instant)
    efficient = case == "enabled"
    stage, cost = ("1-8", 8) if efficient else ("1-7", 6)
    stock = {"近卫芯片": 4, "固源岩": 3, "装置": 3}
    ledger.save_material_scan(account, day, "a" * 64, stock | {"龙门币": 250000}, [])
    # Simulate a miss on the 90% route. The next scan must still see one missing rock.
    device.frames = [tr.home(), *flow.warehouse(stock), *mat.run(80, stage, cost)]
    if efficient:
        device.frames.extend([*flow.warehouse(stock), *mat.run(80 - cost, stage, cost)])
    device.frames.extend(flow.warehouse(stock | {"固源岩": 4}))
    with live.client_for(tmp_path, cfg) as client:
        preview = sanity.preview(client)["actions"][0]["materials"]
        assert preview["choice"]["stage"] == stage and not device.taps
        if efficient:
            assert preview["penguin"]["state"] == "ready" and preview["efficiency"]["stage"] == stage
        if case == "stale":
            assert preview["penguin"]["state"] == "stale"
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert len(device.taps) == len(device.frames) - 1
        runs = 2 if efficient else 1
        assert result["results"][0]["verified_count"] == runs
        usage = ledger.daily_usage(account, day, clock.instant)["combat"]
        assert usage["material_farm"] == runs and usage["spent"] == runs * cost
        receipts = ledger.review(account)["receipts"]
        assert [r["target"] for r in receipts] == [stage] * runs
        assert all(r["outcome"] == "verified" and r["step"] == "material_farm" for r in receipts)
        final = ledger.material_scan(account)
        assert not final["used"] and final["counts"]["固源岩"] == 4


@pytest.mark.parametrize(("quantity", "balance", "path"), [
    (250, 4, "topup"), (1000, 4, "farm"), (1000, 5, "redeem"),
])
def test_quoted_coin_need_and_material_efficiency_choose_one_path(tmp_path, clock, device,
                                                                  quantity, balance, path):
    clock.instant = datetime(2099, 12, 25, 5, tzinfo=UTC)
    cfg = budget.setup(tmp_path, module=None, **sanity.LINK, growth_activity=True, growth_resources=True,
                       growth_penguin=True, growth_special=True, material_stages=["1-7"], growth_expand=False,
                       material_craft=False, growth_event_price=8, growth_event_limit=10, growth_event_runs=2)
    account = cfg.accounts[0]
    root = Path(account.maa_dir) / "resource"
    (root / "stages.json").write_text(json.dumps([mat.stage("1-7", 6, "30024") | {"stageId": "main_01-07"}]))
    activity.notice(cfg, clock, offer={"name": "糖聚块", "price": 5, "pack": 1, "stock": 3})
    ledger = Ledger(Path(cfg.data_dir))
    ledger.save_penguin_notice(clock.instant, [{
        "stage_id": "main_01-07", "stage": "1-7", "item_id": "30024", "name": "糖聚块",
        "cost": 6, "times": 1000, "quantity": quantity, "start": 1600000000000, "end": None,
    }], "测试")
    before = {"糖聚块": 2, "RMA70-12": 3, "技巧概要·卷3": 10}
    device.frames = [shop.home(), *flow.warehouse(before), *quotes.event_quote(balance, name="糖聚块")]
    if path == "topup":
        # Estimated 12, observed 9. Recheck both the store and the depot.
        balance += 9
        device.frames.extend([*activity.event_replay(), *quotes.event_quote(balance, name="糖聚块"),
                              *flow.warehouse(before), *quotes.event_quote(balance, name="糖聚块")])
    if path == "farm":
        device.frames.extend([*flow.warehouse(before), *mat.run(80)])
    else:
        device.frames.extend(shop.event_route("糖聚块", balance))
    device.frames.extend(flow.warehouse(before | {"糖聚块": 3}))
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        assert len(device.taps) == len(device.frames) - 1
        usage = ledger.daily_usage(account, game_date(clock.instant), clock.instant)
        assert usage["combat"]["spent"] == {"topup": 12, "farm": 6, "redeem": 0}[path]
        assert usage["special"]["event"] == (0 if path == "farm" else 5)
        receipts = ledger.review(account)["receipts"]
        assert [r["target"] for r in receipts] == {"topup": ["糖聚块", "AB-4"],
                                                    "farm": ["1-7"], "redeem": ["糖聚块"]}[path]
