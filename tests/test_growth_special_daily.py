"""Synthetic screen sequences from warehouse through purchases and back to training."""

from datetime import datetime
from pathlib import Path

import pytest
import test_continuity as batch
import test_growth_factory as factory
import test_growth_resources_daily as resources
import test_growth_shop as shop
import test_growth_special as spec
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def setup(tmp_path, **overrides):
    p = {
        **spec.FACTORY, **spec.RED, "material_farm": False, "growth_special": True,
        "growth_auto_train": True, "operator_training": True, "training_actions": ["elite"],
        "training_lmd_limit": 120000,
    } | overrides
    cfg = resources.setup(tmp_path, op=tr.OP, goal=spec.ELITE, reserve=0, **p)
    cfg.safety.allow_spend_currency = True
    cfg.rotation.times.insert(0, "03:59")
    return cfg


def warehouse(items, money=250000):
    return [mat.warehouse(), resources.tab(items), resources.tab({"龙门币": money}), shop.home()]


def stock(product=2, packs=2, catalysts=0):
    items = {"近卫双芯片": product, "改量装置": 15, "异铁组": 15}
    if packs is not None:
        items.update({"近卫芯片组": packs, "芯片助剂": catalysts})
    return warehouse(items)


def replace(pages, mapping):
    for frame in pages:
        for line in frame.lines:
            line["text"] = mapping.get(line["text"], line["text"])
    return pages


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_buy_catalyst_make_one_and_promote_without_second_order(tmp_path, device, mode, monkeypatch):
    cfg = setup(tmp_path)
    device.frames = [
        shop.home(), *stock(), *shop.red_route(), *stock(catalysts=1),
        *factory.route(station=2, product=2, packs=2), *stock(3, 0), *stock(3, None),
        *replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == ["growth_special", "growth_auto_train"]
        assert plan["executable_actions"] == 2 and not device.taps
        assert plan["actions"][0]["spends_currency"] and plan["actions"][0]["uses_resources"]
        if mode == "daily":
            result = combat.submit(client, client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"])
        elif mode == "batch":
            result = batch.execute(client, batch.options(client), spend=True)
        elif mode == "timed":
            timed = rot.preview(client, "timed")
            assert live.run(client, timed, confirm_spend=True, confirm_rotation=True).status_code == 202
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        else:
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = mat.execute(client, plan)
        assert not result["pending"] and result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [2, 1], result["results"]
        assert len(device.taps) == len(device.frames) - 1
        assert all(device.taps.count(key) == 1 for key in [(920, 580), (1020, 628), (1060, 590), (1000, 624)])
        assert not rot.preview(client)["executable_actions"]
        review = client.get("/api/accounts/fixture/briefing").json()
        assert review["daily"]["usage"]["special"] == {"factory": 1, "red": 90, "event": 0}
        jobs = [r["facts"]["job"] for r in review["review"]["receipts"] if r["step"] == "growth_special"]
        assert [job["kind"] for job in jobs] == ["factory", "red"] and jobs[0]["station"] == 2


def module_setup(tmp_path, current=0):
    cfg = mat.setup(
        tmp_path, **spec.BASE, **spec.RED, **spec.EVENT, material_farm=False, material_goals=[],
        growth_auto_train=True, module_training=True, module_actions=["unlock", "upgrade"],
        module_lmd_limit=100000,
    )
    cfg.safety.allow_spend_currency = True
    tr.export(cfg, op=op.MASTER | {"level": 60, "modules": {mod.MID: current}})
    mod.save(cfg, [mod.GOAL | {"level": current + 1}])
    return cfg


@pytest.mark.parametrize("level", [0, 1])
def test_module_shop_pack_exact_gap_then_advance(tmp_path, device, level):
    cfg = module_setup(tmp_path, level)
    if level:
        first = {"三水锰矿": 100, "模组数据块": 98, "数据增补条": 18}
        last = first | {"数据增补条": 20}
        route, money = shop.event_route(units=2), 220000
        pages = replace(mod.advance(1), {"数据增补条100/20": "数据增补条20/20", "数据增补条80": "数据增补条0"})
    else:
        first = {"糖聚块": 100, "模组数据块": 1}
        last = first | {"模组数据块": 2}
        route, money = shop.red_route("模组数据块"), 260000
        pages = replace(mod.advance(), {"模组数据块100/2": "模组数据块2/2", "模组数据块98": "模组数据块0"})
    device.frames = [
        shop.home(), *warehouse(first, money), *route, *warehouse(last, money), *warehouse(last, money), *pages,
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1], result["results"]
        assert device.taps.count((1030, 612)) == 1 and not rot.preview(client)["executable_actions"]
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert usage["special"] == {"red": 0 if level else 120, "event": 5 if level else 0, "factory": 0}
        assert usage["module_steps"] == 1


@pytest.mark.parametrize("case", ["no_product", "extra_product", "ingredient", "shop_debit", "shop_receipt"])
def test_uncertain_result_freezes_purchase_and_training(tmp_path, device, case):
    cfg = setup(tmp_path)
    if case.startswith("shop"):
        device.frames = [
            shop.home(), *stock(), *shop.red_route(after=409 if case == "shop_debit" else 410), *stock(),
        ]
    else:
        device.frames = [
            shop.home(), *stock(catalysts=1), *factory.route(station=2, product=2, packs=2),
            *stock({"no_product": 2, "extra_product": 4, "ingredient": 3}[case], int(case == "ingredient")),
        ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["pending"] and not rot.preview(client)["executable_actions"], result["results"]
        assert (1000, 624) not in device.taps
        assert device.taps.count((1020, 628)) + device.taps.count((920, 580)) == 1
        assert Ledger(Path(cfg.data_dir)).material_scan(cfg.accounts[0])["used"]


@pytest.mark.parametrize("stop", ["enough", "no_reading", "limit", "missing_parts"])
def test_no_overproduction_or_payment_when_only_manufacture_allowed(tmp_path, device, stop):
    cfg = setup(tmp_path, growth_factory_limit=1, growth_red_items=[], growth_auto_train=False,
                operator_training=False, training_actions=[])
    cfg.safety.allow_spend_currency = False
    device.frames = [shop.home()]
    if stop == "limit":
        device.frames += [
            *stock(1, 4, 2), *factory.route(station=2, product=1, packs=4, catalysts=2), *stock(2, 2, 1),
        ]
    else:
        device.frames.extend({"enough": stock(3, None), "no_reading": stock(2, None),
                              "missing_parts": stock(2, 1, 1)}[stop])
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert len(plan["actions"]) == 1 and not plan["actions"][0]["spends_currency"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert device.taps.count((1020, 628)) == int(stop == "limit") and (920, 580) not in device.taps
        assert Ledger(Path(cfg.data_dir)).daily_usage(cfg.accounts[0], game_date())["special"]["factory"] == int(stop == "limit")
        if stop == "limit":
            assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize("limit", [90, 180, 450])
def test_interleave_red_and_factory_until_exact_target_or_daily_limit(tmp_path, device, limit):
    cfg = setup(tmp_path, growth_red_items=["芯片助剂"], growth_red_limit=limit,
                growth_auto_train=False, operator_training=False, training_actions=[])
    cfg.safety.max_actions_per_run = 8
    n = min(2, limit // 90)
    device.frames = [shop.home(), *stock(1, 4, 0)]
    for i in range(n):
        product, pack = 1 + i, 4 - 2 * i
        device.frames.extend([
            *shop.red_route(before=500 - 90 * i), *stock(product, pack, 1),
            *factory.route(station=2, product=product, packs=pack), *stock(product + 1, pack - 2, 0),
        ])
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2 * n
        assert len(device.taps) == len(device.frames) - 1
        assert [t for t in device.taps if t in ((920, 580), (1020, 628))] == [(920, 580), (1020, 628)] * n
        a, ledger = cfg.accounts[0], Ledger(Path(cfg.data_dir))
        assert ledger.daily_usage(a, game_date())["special"] == {"factory": n, "red": n * 90, "event": 0}
        assert ledger.material_scan(a)["counts"]["近卫双芯片"] == n + 1
