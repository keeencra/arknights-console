"""Joint deficits, inventory reservations and finite exchanges on synthetic plans."""

from datetime import datetime, timedelta

import pytest
import test_growth_resources as res
from pydantic import ValidationError

from core.automation import growth_currency, growth_priority, growth_special, penguin_plan
from core.config import DailyPolicy
from core.planners.drop_cost import Cover, Route, credit, top_up
from core.planners.monthly_card import BEIJING_TZ

CFG = {
    "growth_sanity": True, "growth_penguin": True, "sanity_clear": True,
    "growth_expand": False, "material_craft": False,
    "growth_special": True, "growth_activity": True, "growth_event_price": 60,
    "growth_event_limit": 80, "growth_event_runs": 3,
}
NOW = datetime(2026, 12, 1, 9, tzinfo=BEIJING_TZ)


def stage(code, cost, *, event=False, **rates):
    return ({"stage": code, "cost": cost, "drops": list(rates), "stage_id": "code_" + code}
            | ({"activity_id": "100", "event": "测试", "gain": cost} if event else {}), rates)


def offer(name, price=5, pack=1, stock=10):
    return {"event": "测试", "shop": "测试店", "activity": {
        "name": name, "price": price, "pack": pack, "stock": stock, "id": "100",
        "currency": "测试币", "shop_end": (NOW + timedelta(days=5)).isoformat(),
        "stages": [{"stage": "AA-2", "cost": 12, "gain": 12}, {"stage": "AA-3", "cost": 15, "gain": 15}],
    }}


def run(orders, stages, *, offers=None, held=None, opts=None, tweak=None):
    settings = CFG | (opts or {})
    p = res.account(**settings).autopilot.daily
    supply = res.supply(*orders, **settings)
    counts = dict.fromkeys(supply["names"], 0)
    if "龙门币" in counts:
        counts["龙门币"] = 90000
    counts.update(held or {})
    choices, rows = [], []
    for option, rates in stages:
        choices.append(option)
        for name, rate in rates.items():
            rows.append({"stage_id": option["stage_id"], "stage": option["stage"], "cost": option["cost"],
                         "name": name, "item_id": supply["item_ids"].get(name), "times": 1000,
                         "quantity": round(rate * 1000)})
    if tweak:
        tweak(rows)
    report = penguin_plan.plan(p, supply, choices, counts, offers or {}, 0, {"state": "ready", "rows": rows})
    job = growth_special.next_job(p, supply, report, counts, {"event": 0})
    return report, job, growth_priority.pick(report, job, p)


def test_solo_price_joint_and_partial_last_run():
    cover = Cover([Route({"cost": 8}, {"A": 1}, {}), Route({"cost": 10}, {"B": 1}, {}),
                   Route({"cost": 12}, {"A": 1, "B": 1}, {})])
    assert cover.cost({"A": 1, "B": 1}) == pytest.approx(12)
    assert cover.cost({"A": 1, "B": 2}) == pytest.approx(22)
    assert cover.cost({"A": 2, "B": 1}) == pytest.approx(20)
    assert cover.cost({"A": 1.5, "B": 1.5}) == pytest.approx(18)
    assert cover.cost({"C": 1}) is None
    assert cover.cost({}) == 0


def test_large_budget_keeps_independent_ingredients_and_joint_drops():
    solo = [Route({"cost": 7}, {str(i): 1}, {}) for i in range(30)]
    paired = [Route({"cost": 10}, {str(i): 1, str(i + 1): 1}, {}) for i in range(0, 24, 2)]
    cover = Cover(solo + paired)
    needs = {str(i): 1 for i in range(30)}
    assert cover.cost(needs) == 12 * 10 + 6 * 7
    assert cover.first_cost(needs) == 12 * 10 + 6 * 7
    assert cover.cost(needs | {"0": 3}) == 12 * 10 + 8 * 7


def test_multi_drop_beats_cheaper_stage_but_stops_when_covered():
    a = stage("1-7", 6, 固源岩=1)
    b = stage("1-8", 8, 糖=1)
    joint = stage("2-1", 10, 固源岩=1, 糖=1)
    orders = [res.step({"30012": 1, "30022": 1})]
    for held, expected, cost in [({}, "2-1", 10), ({"糖": 1}, "1-7", 6), ({"固源岩": 1}, "1-8", 8)]:
        r, _, step = run(orders, [a, b, joint], held=held)
        assert step == "material_farm" and r["choice"]["stage"] == expected
        assert r["efficiency"]["expected_sanity"] == cost
        assert "rows" not in r["penguin"]
    r, job, step = run(orders, [a, b, joint], held={"固源岩": 1, "糖": 1})
    assert step is job is r["choice"] is None
    assert not r["efficiency"]["candidates"]


def test_do_not_steal_higher_priority_or_claim_unrelated_drops():
    orders = [res.step({"30012": 1}), res.step({"30022": 80}, 2)]
    r, _, _ = run(orders, [stage("1-7", 8, 固源岩=0.5), stage("AA-2", 5, event=True, 糖=1)])
    assert r["choice"]["stage"] == "1-7"
    assert r["efficiency"]["candidates"][0]["materials"] == ["固源岩"]


@pytest.mark.parametrize("bad", [{"times": 99}, {"stage_id": "code_other"}, {"stage": "AA-1"},
                                  {"item_id": "30011"}, {"cost": 15}])
def test_stale_wrong_or_tiny_sample_cannot_add_a_candidate(bad):
    r, _, _ = run([res.step({"30012": 2})], [stage("1-7", 6, 固源岩=0.25), stage("1-8", 8, 固源岩=1)],
                  tweak=lambda rows: rows[-1].update(bad))
    assert r["choice"]["stage"] == "1-7" and len(r["efficiency"]["candidates"]) == 1


@pytest.mark.parametrize(("gap", "best"), [(1, "1-7"), (8, "1-8")])
def test_abundant_drop_is_not_capped_at_one_or_credited_beyond_need(gap, best):
    r, _, _ = run([res.step({"30012": gap})], [stage("1-7", 6, 固源岩=1), stage("1-8", 10, 固源岩=2)])
    assert r["choice"]["stage"] == best


@pytest.mark.parametrize(("held", "stage_name", "jobs"), [(0, "2-1", 0), (4, "1-7", 1)])
def test_compare_recipe_to_direct_product_after_reserving_other_goals(held, stage_name, jobs):
    orders = [res.step({"30013": 1, "30012": 1})]
    r, _, _ = run(orders, [stage("1-7", 6, 固源岩=1), stage("2-1", 12, 固源岩组=0.75)],
                  opts={"growth_expand": True, "material_craft": True},
                  held={"固源岩": 1 + held})
    assert r["choice"]["stage"] == stage_name
    assert len(r["training"]["jobs"]) == jobs and r["training"]["fees"] == 200 * jobs
    assert not r["next_craft"]


def test_full_recipe_is_used_before_replaying_and_never_without_authorization():
    opts = {"growth_expand": True, "material_craft": True}
    orders = [res.step({"30013": 1})]
    choices = [stage("1-7", 6, 固源岩=1), stage("2-1", 12, 固源岩组=0.75)]
    r, _, step = run(orders, choices, opts=opts, held={"固源岩": 5})
    assert step == "material_craft" and r["next_craft"]["name"] == "固源岩组"
    r, _, step = run(orders, choices, held={"固源岩": 5})
    assert step == "material_farm" and r["choice"]["stage"] == "2-1"


def test_finish_partial_recipe_then_farm_second_product_directly():
    r, _, _ = run([res.step({"30013": 2})], [stage("1-7", 6, 固源岩=1), stage("2-1", 12, 固源岩组=1)],
                  opts={"growth_expand": True, "material_craft": True}, held={"固源岩": 4})
    assert r["efficiency"]["expected_sanity"] == 18
    assert r["training"]["jobs"][0]["count"] == 1
    assert r["training"]["farm_gaps"] == {"固源岩": 1, "固源岩组": 1}
    _, job, _ = run([res.step({"30013": 2})], [stage("1-7", 6, 固源岩=1), stage("2-1", 12, 固源岩组=1)],
                    opts={"growth_expand": True, "material_craft": True}, held={"固源岩": 4},
                    offers={"固源岩组": offer("固源岩组")})
    assert job["economy"]["alternative"] == 12


def test_event_credit_reverses_the_decision_only_for_an_affordable_pack():
    offers = {"糖组": offer("糖组", price=9)}
    choices = [stage("1-7", 6, 固源岩组=1), stage("1-8", 12, 糖组=1),
               stage("AA-2", 10, event=True, 固源岩组=1)]
    orders = [res.step({"30013": 1, "30023": 1})]
    for reserve, expected in ((0, "AA-2"), (2, "1-7")):
        r, job, step = run(orders, choices, offers=offers, opts={"growth_event_reserve": reserve})
        assert r["choice"]["stage"] == expected
        assert step == "growth_special" and job["economy"]["alternative"] == pytest.approx(12)
        assert r["efficiency"]["candidates"][0].get("shop_credit", 0) == (12 if not reserve else 0)
    r, _, _ = run(orders, choices, offers={"糖组": offer("糖组", pack=2)})
    assert r["choice"]["stage"] == "1-7"


def test_finite_packs_do_not_share_coins_or_exceed_stock():
    offers = {"A": offer("A", 7, 1, 1), "B": offer("B", 5, 2)}
    prices = Cover([Route({"cost": 9}, {"A": 1}, {}), Route({"cost": 3}, {"B": 1}, {})])
    assert credit({"A": 4, "B": 4}, offers, "100", 10, prices) == {"B": 4}
    assert credit({"A": 4, "B": 4}, offers, "100", 14, prices) == {"A": 1, "B": 2}
    assert not credit({"A": 1, "B": 1}, offers, "101", 20, prices)


def test_credit_compares_the_whole_residual_bundle():
    prices = Cover([Route({"cost": 10}, {"A": 1, "B": 1}, {}), Route({"cost": 9}, {"C": 1}, {})])
    offers = {k: offer(k, 12) for k in "ABC"}
    assert credit(dict.fromkeys("ABC", 1), offers, "100", 12, prices) == {"C": 1}
    assert credit(dict.fromkeys("ABC", 1), offers, "100", 24, prices) == {"A": 1, "B": 1}


def test_high_yield_farm_still_requires_a_full_first_run():
    p = res.account(**CFG).autopilot.daily
    _, job, _ = run([res.step({"30013": 1})], [stage("1-8", 20, 固源岩组=2)],
                    offers={"固源岩组": offer("固源岩组", price=12)})
    assert job["economy"]["alternative"] == 20
    assert growth_currency.select(p, {"event": 0}, "event", 12, job=job)["stage"] == "AA-2"


def test_record_shop_credit_uses_shared_xp_deficit():
    orders = [res.step({"30012": 1}), res.step({"exp": 4000}, 2)]
    choices = [stage("1-7", 6, 固源岩=1), stage("AA-2", 12, event=True, 固源岩=1),
               stage("LS-5", 30, 高级作战记录=2)]
    r, _, _ = run(orders, choices, offers={"高级作战记录": offer("高级作战记录", price=5, pack=2)})
    assert r["choice"]["stage"] == "AA-2"
    assert r["efficiency"]["candidates"][0]["shop_credit"] == 30


def test_actual_wallet_controls_top_up_and_battle_quota():
    p = res.account(**CFG).autopilot.daily
    _, job, _ = run([res.step({"30013": 1})], [stage("1-7", 10, 固源岩组=0.5)],
                    offers={"固源岩组": offer("固源岩组", price=22)})
    usage = {"event": 0, "event_runs": 0}
    assert job["economy"]["alternative"] == 20
    assert growth_currency.select(p, usage, "event", 22, job=job) is None
    assert growth_currency.select(p, usage, "event", 12, job=job)["stage"] == "AA-2"
    assert growth_currency.select(p, usage | {"growth_left": 0}, "event", 12, job=job) is None


def test_top_up_values_other_needed_drops_only_once():
    choices = [stage("1-7", 10, 固源岩组=0.5), stage("AA-3", 15, event=True, 糖组=1)]
    _, job, _ = run([res.step({"30013": 1, "30023": 1})], choices,
                    offers={"固源岩组": offer("固源岩组", price=12)})
    p = res.account(**CFG).autopilot.daily
    result = growth_currency.select(p, {"event": 0}, "event", 12, job=job)
    assert result["stage"] == "AA-3"
    assert top_up(job["activity"]["stages"], 30, 2, 30, job["economy"]["co_drops"])[0] == 15


def test_price_an_offer_against_crafting_without_spending_reserved_ingredients():
    _, job, _ = run([res.step({"30013": 1, "30012": 1})], [stage("1-7", 6, 固源岩=1)],
                    held={"固源岩": 5}, opts={"growth_expand": True, "material_craft": True},
                    offers={"固源岩组": offer("固源岩组")})
    assert job["economy"]["alternative"] == 6


@pytest.mark.parametrize("missing", ["growth_sanity", "material_farm", "growth_resources"])
def test_stats_are_strictly_opt_in(missing):
    assert not DailyPolicy().growth_penguin
    with pytest.raises(ValidationError):
        res.account(**(CFG | {missing: False}))
    with pytest.raises(ValidationError):
        res.account(**(CFG | {"growth_penguin": 1}))
