"""Scheduling and execution share the same limited seat choices and morale requirements."""

import json
import sqlite3
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_factory_timing as production
import test_growth_sanity as linked
import test_live_autopilot as live
import test_mastery_timing as mastery
import test_operator_daily as op
import test_staff_live as station
import test_work_budget as daily
from pydantic import ValidationError

from core.automation import base_policy, growth_staffing, staff_live, work_history
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.riic_review import skills
from core.planners.staff_budget import Rota
from core.services import growth_staff
from core.services.growth_budget import _schedule_lines

TRAIN = {"training": daily.ROOM}
FACTORY = {"factory": daily.ROOM}
CHIP = daily.CHIP
LINK = {"growth_staff": True, "base_shift": True, "growth_auto_train": True, "operator_training": True,
        "training_actions": ["mastery"]}


def staff(trainee="示例干员", mood=24):
    buffs = skills({"星熊": {"elite": 2, "level": 1}, "白雪": {"elite": 1, "level": 1}})
    people = {}
    for name, room, value in [(trainee, "", None), ("星熊", "宿舍1", mood), ("白雪", "宿舍1", 24),
                              ("疲劳甲", "制造站2", 3)]:
        people[name] = {"name": name, "role": "TANK", "mood": value, "skills": buffs.get(name, []),
                        "room": room, "tired": name == "疲劳甲", "duty": ""}
    rooms = {"训练室": {"staff": [], "limit": 2},
             "宿舍1": {"staff": ["星熊", "白雪"], "limit": 2},
             "制造站2": {"staff": ["疲劳甲"], "limit": 1, "product": "Battle Record", "efficiency": 37}}
    return {"at": daily.NOW.isoformat(), "rooms": rooms, "people": people}


def course(view, **kwargs):
    kwargs.setdefault("opts", LINK)
    return daily.simulate([(1, "training", 550, {"30012": 2})], [daily.training(8 * 3600)],
                          rooms=TRAIN, available=1, staff=view, **kwargs)


def test_assistant_reprices_first_day_and_export_without_changing_source():
    view = staff()
    backup = deepcopy(view)
    base = course(None)
    faster = course(view)
    assert view == backup and base["work"]["staff"]["shifts"] == []
    assert "staff" not in course(None, opts={})["work"]
    assert [d["runs"] for d in base["days"]] == [2, 0]
    assert [d["runs"] for d in faster["days"]] == [0, 2]
    assert faster["work"]["latest_supply"] == daily.daily.stamp(250)
    task, = faster["work"]["tasks"]
    assert task["seconds"] == 18000
    shift, = faster["work"]["staff"]["shifts"]
    assert (shift["name"], shift["bonus"], shift["remaining"]) == ("星熊", 60, 19)
    assert any("星熊" in a for a in faster["days"][1]["actions"])
    text = "\n".join(_schedule_lines(faster))
    assert "【基建排班】已关联培养" in text and "般若 +60%" in text and "心情 24/24 → 19/24" in text
    preview = course(view, opts={})
    assert preview["work"]["tasks"][0]["seconds"] == 28800
    assert "仅试算" in "".join(_schedule_lines(preview))


@pytest.mark.parametrize("case", ["tired", "wrong role", "already shifted", "busy", "unknown", "other station"])
def test_no_assumed_bonus_for_unavailable_helper(case):
    view = staff()
    helper = view["people"]["星熊"]
    if case == "tired":
        helper["tired"] = True
    if case == "wrong role":
        view["people"]["示例干员"]["role"] = "CASTER"
    if case == "busy":
        view["rooms"]["训练室"]["staff"] = ["星熊"]
        helper.update(room="训练室", duty="受训")
    if case == "unknown":
        helper.update(mood=None, room="")
    if case == "other station":
        helper["room"] = "发电站1"
    plan = course(view, changed=["训练室"] if case == "already shifted" else [])
    assert plan["work"]["tasks"][0]["seconds"] == 28800
    assert [d["runs"] for d in plan["days"]] == [2, 0]


def test_factory_reserves_bed_and_uses_only_same_team_observations():
    view = staff()
    opts = {"rooms": FACTORY, "staff": view, "opts": LINK, "counts": {"近卫芯片组": 2, "芯片助剂": 1},
            "factory": {CHIP: (12, 8)}, "crews": {(CHIP, ("白雪",)): (7, 3)}}
    orders = [(1, "training", 180, {"3223": 1})]
    plan = daily.simulate(orders, [], **opts)
    task, = plan["work"]["tasks"]
    assert task["seconds"] == 7 and "同一班组" in task["source"]
    shifts = plan["work"]["staff"]["shifts"]
    assert [(s["name"], s["role"]) for s in shifts] == [("白雪", "factory"), ("疲劳甲", "dorm")]
    assert "作战记录 +30%" in shifts[0]["detail"] and not shifts[0]["bonus"]
    assert "+37%" in "".join(plan["work"]["staff"]["notes"])
    assert "制造站2" in "".join(plan["days"][1]["actions"])
    limited = daily.simulate(orders, [], changed=["制造站2"], **opts)
    assert not limited["work"]["staff"]["shifts"]
    assert limited["work"]["tasks"][0]["seconds"] == 12
    assert "work" not in daily.simulate(orders, [], **(opts | {"counts": {CHIP: 1}}))


def test_shared_helper_cannot_spend_the_same_morale_twice():
    view = staff()
    view["people"]["星熊"].update(room="训练室", duty="协助", mood=8)
    view["rooms"]["训练室"]["staff"] = ["星熊"]
    tasks = [daily.training(28800, i) for i in (1, 2)]
    orders = [(i, "training", 1440, {"30012": 1}) for i in (1, 2)]
    plan = daily.simulate(orders, tasks, rooms=TRAIN, counts={"固源岩": 2}, staff=view)
    assert [t["seconds"] for t in plan["work"]["tasks"]] == [18000, 28800]
    assert [s["priority"] for s in plan["work"]["staff"]["shifts"]] == [1]


def test_two_facilities_reserve_different_workers_and_schedule_before_the_order():
    view = staff()
    costs = {"3223": 1, "30012": 2}
    plan = daily.simulate([(1, "training", 550, costs)], [daily.training(28800)], rooms=TRAIN | FACTORY,
                          counts={"近卫芯片组": 2, "芯片助剂": 1}, available=15, staff=view,
                          factory={CHIP: (9, 3)}, opts=LINK)
    shifts = plan["work"]["staff"]["shifts"]
    assert [s["name"] for s in shifts] == ["白雪", "疲劳甲", "星熊"]
    actions = "".join(plan["days"][1]["actions"])
    assert actions.index("白雪") < actions.index("制造 近卫双芯片") < actions.index("星熊") < actions.index("开始训练")
    assert shifts[0]["finish"] == shifts[2]["start"]
    view["rooms"]["宿舍1"]["staff"] = ["星熊"]
    view["rooms"]["宿舍1"]["limit"] = 1
    view["people"]["白雪"]["room"] = ""
    p = daily.res.account(**(daily.CFG | LINK)).autopilot.daily
    rota = Rota(p, {"staff": view}, changed=["宿舍1"])
    moves = rota.factory({"priority": 1, "seconds": 8})
    assert [m["name"] for m in moves] == ["白雪"]
    assert any("空床" in n for n in rota.notes)


def test_refresh_rescans_once_without_making_a_selection(monkeypatch):
    p = daily.res.account(**(daily.CFG | LINK))
    actor = SimpleNamespace(account=p, step="growth_sanity", daily_digest="parent", base_period="",
                            growth_binding={"staff": "layout"}, home=Mock(), remaining=1, pending=False,
                            finish_requested=lambda: False)
    screen = Mock()
    observed = {"at": 22}
    screen.scan.return_value = ("back", observed)
    monkeypatch.setattr(staff_live, "Targeted", lambda s: screen)
    monkeypatch.setattr(staff_live.riic_field, "merge", lambda *_: {"field_at": 22})
    store = Mock()
    monkeypatch.setattr(staff_live.riic_field, "store", store)
    staff_live.refresh(actor)
    screen.leave.assert_called_once_with("back")
    assert store.call_count == 1 and actor.home.call_count == 2
    assert screen.apply.call_count == screen.claim.call_count == 0
    assert actor.step == "growth_sanity" and actor.daily_digest == "parent"


def test_factory_ledger_isolates_crew_recipe_and_role():
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE actions(owner, step, target, outcome, created_at, resolved_at, facts, evidence)")
        job = {"name": CHIP, "kind": "factory", "product_before": 0, "station": 2,
               "parts": {"近卫芯片组": 2, "芯片助剂": 1}, "stock": {"近卫芯片组": 4, "芯片助剂": 3}}
        facts = {"job": job, "quantity": 1, "cost": 0}
        for team, sec in [(["甲"], 12), (["乙"], 6), (["乙"], 8), (["乙", "乙"], 1), ([], 2)]:
            receipt = {"kind": "factory", "name": CHIP, "product_after": 1, "station": 2,
                       "stock": {"近卫芯片组": 2, "芯片助剂": 2}, "quantity": 1, "cost": 0,
                       "home": True, "production_seconds": sec, "production_team": team}
            db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)", (
                "A", "growth_special", CHIP, "verified", daily.daily.stamp(-1), daily.daily.stamp(0),
                json.dumps(facts), json.dumps(receipt)))
        p = daily.res.account(**daily.CFG).autopilot.daily
        read = work_history.read(db, "A", daily.NOW, p)
        assert read["crew"] == {(CHIP, ("乙",)): (7, 2), (CHIP, ("甲",)): (12, 1)}
        assert not work_history.read(db, "B", daily.NOW, p).get("crew")


def test_no_staff_grant_from_legacy_settings_or_unreviewed_request(tmp_path):
    assert not DailyPolicy().growth_staff
    for fields in [{"base_shift": True}, {"growth_staff": 1}, {}]:
        with pytest.raises(ValidationError):
            DailyPolicy(**({"growth_staff": True} | fields))
    cfg, _ = mastery.setup(tmp_path)
    account = cfg.accounts[0]
    p = account.autopilot.daily
    p.growth_staff = p.base_shift = True
    with pytest.raises(SafetyViolationError):
        growth_staffing.authorize(account, tmp_path, {"staff": station.ASSIST})
    with (growth_staffing.verified_plan(account, [station.ASSIST], templates="a", revision="r"),
          pytest.raises(SafetyViolationError)):
        growth_staffing.authorize(account, tmp_path, {"staff": station.WORK, "templates": "a"})
    batch = Rota(p, {"staff": staff(), "work_items": []}).train({"priority": 1, "seconds": 28800,
                                                               "source": ""}, "示例干员")
    assert batch[0]["min_morale"] == 5


def test_confirmed_mastery_checks_assistant_reloads_inventory_and_does_not_repeat(tmp_path, monkeypatch):
    clock = mastery.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = mastery.device.__wrapped__(tmp_path, monkeypatch)
    cfg, ledger = mastery.setup(tmp_path)
    account = cfg.accounts[0]
    p = account.autopilot.daily
    p.growth_staff = p.base_shift = True
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")
    view = staff("拉普兰德")
    helper = view["people"].pop("星熊")
    helper.update(name="协助甲", room="", mood=18)
    view["people"]["协助甲"] = helper
    view["rooms"]["宿舍1"]["staff"] = ["白雪"]
    view["at"] = clock.instant.isoformat()

    def snapshot(*_):
        result = deepcopy(view)
        if "训练室" in ledger.daily_usage(account, linked.monthly_card.game_date())["base"]["rooms"]:
            result["rooms"]["训练室"]["staff"] = ["协助甲"]
            result["people"]["协助甲"].update(room="训练室", duty="协助")
        return result

    monkeypatch.setattr(growth_staff, "snapshot", snapshot)
    pick = station.path()
    start = mastery.start_frames()
    start[-6] = op.tr.page("训练室", ("训练位空闲", 450, 338), "协助干员:协助甲", "协助心情18/24")
    device.frames = [*mastery.stocked_home(), *pick, *mastery.stocked_home()[1:], pick[0], *pick[-2:], *start[-7:]]
    with live.client_for(tmp_path, cfg) as client:
        row, = linked.preview(client)["actions"]
        assert row["materials"]["schedule"]["work"]["staff"]["linked"]
        assert not ledger.pending() and not device.taps
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 2, result["results"]
        assert len(ledger.training_history(account)) == 1
        work = mastery.depot.view(account, ledger, clock.instant)["schedule"]["work"]
        assert work["tasks"][0]["seconds"] == 6 * 3600 + 11 * 60 + 23
        assert work["staff"]["shifts"][0]["bonus"] == 0
        assert timer.status()["next_slot"]
        assert (clock.instant + timedelta(hours=6, minutes=11, seconds=23)).timestamp() == (
            linked.datetime.fromisoformat(timer.status()["next_slot"]).timestamp()
        )


def test_busy_order_blocks_restaffing_until_real_recheck(tmp_path, monkeypatch):
    clock = production.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = production.device.__wrapped__(tmp_path, monkeypatch)
    cfg = production.coins.red_setup(tmp_path, **linked.LINK, sanity_runs=1, growth_red_stages=["AP-5"],
                                     base_shift=True, growth_staff=True)
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")
    monkeypatch.setattr(staff_live, "apply", lambda *_: pytest.fail("不能对原订单换班"))
    current = []
    monkeypatch.setattr(staff_live, "refresh", lambda *_: current.append(staff()))
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: current[-1] if current else {})
    device.frames = [
        production.shop.home(), *production.flow.stock(catalysts=1), production.factory.base(2),
        production.busy(2, "剩余时间：01:05:08"), production.factory.base(2), production.shop.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert len(current) == 1 and result["results"][0]["verified_count"] == 0
        assert linked.datetime.fromisoformat(timer.status()["next_slot"]) == clock.instant + timedelta(seconds=3908)


def test_same_station_yield_settles_even_when_pending_hides_staff(tmp_path, monkeypatch):
    clock = production.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = production.device.__wrapped__(tmp_path, monkeypatch)
    cfg = production.coins.red_setup(tmp_path, **linked.LINK, sanity_runs=1, growth_red_stages=["AP-5"],
                                     base_shift=True, growth_staff=True)
    ledger = production.Ledger(production.Path(cfg.data_dir))
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")
    view = staff()
    view["rooms"]["制造站2"]["staff"] = ["白雪"]
    view["rooms"]["宿舍1"]["staff"] = ["星熊"]
    view["people"]["白雪"]["room"] = "制造站2"
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: {} if ledger.pending() else view)
    flow = production.flow
    device.frames = [
        production.shop.home(), *flow.stock(catalysts=1), *production.factory.route(station=2, product=2, packs=2),
        *flow.stock(3, 0),
        *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 2 and not timer.grant
        with ledger._open() as db:
            record, = db.execute("SELECT evidence FROM actions WHERE step='growth_special'")
        assert json.loads(record[0])["production_team"] == ["白雪"]
