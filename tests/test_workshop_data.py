"""Offline workshop quotes from the compact catalog, matched characters and synthetic rooms."""

import json
from copy import deepcopy

import pytest
import test_base_income as income
import test_staff_skills as roster

from core.automation import training_supply
from core.automation.ledger import Ledger, identity
from core.planners.riic_review import skills
from core.services import growth_staff, workshop_data
from core.services.items import MATERIAL_IDS


def person(name, elite):
    op = {"elite": elite, "level": 1}
    entries = skills({name: op})[name]
    return {"name": name, "skills": [b for b in entries if b["status"] == "生效"]}


def test_all_ordinary_outputs_match_training_fees_and_use_conditional_weighted_drops():
    count = 0
    for name, key in MATERIAL_IDS.items():
        raw = training_supply.recipe(name)
        result = workshop_data.recipe(name)
        if not raw:
            assert result is None
            continue
        count += 1
        assert raw["cost"] == result["cost"]
        assert result["rate"] == 10
        assert result["mood"] == 2 ** (int(key[-1]) - 2)
        assert sum(result["drops"].values()) == pytest.approx(100)
        for drop, percent in result["drops"].items():
            assert int(MATERIAL_IDS[drop][-1]) + 1 == int(key[-1]) and 0 < percent < 100
    assert count == 39
    drops = workshop_data.recipe("固源岩")["drops"]
    assert drops["源岩"] == pytest.approx(15 / 57 * 100)
    assert drops["破损装置"] == pytest.approx(6 / 57 * 100)
    drops.clear()
    assert workshop_data.recipe("固源岩")["drops"]
    assert not workshop_data.recipe("近卫双芯片")
    assert not workshop_data.recipe("技巧概要·卷3")
    assert not workshop_data.effect(None, "固源岩")


@pytest.mark.parametrize("name, elite, product, mood, cost, rate", [
    ("年", 0, "固源岩", 3, 100, 20),
    ("瑕光", 0, "聚合剂", 8, 0, 10),
    ("瑕光", 2, "聚合剂", 4, 0, 14),
    ("瑕光", 2, "提纯源岩", 4, 0, 14),
    ("蓝毒", 0, "异铁块", 4, 300, 17.5),
    ("蓝毒", 2, "异铁块", 4, 300, 18),
    ("罗小黑", 1, "D32钢", 2, 400, 15),
    ("罗小黑", 1, "异铁块", 1, 300, 10),
    ("泥岩", 2, "固源岩", 2, 100, 19),
    ("泥岩", 2, "聚酸酯块", 2, 300, 10),
    ("折桠", 2, "异铁组", 1, 200, 19),
    ("折桠", 2, "异铁块", 4, 300, 10),
    ("止颂", 2, "D32钢", 3, 400, 18),
    ("矩", 2, "酮阵列", 2, 300, 18),
    ("休谟斯", 1, "异铁组", 2, 200, 19),
    ("休谟斯", 1, "异铁块", 4, 300, 15),
    ("缇缇", 2, "聚合剂", 4, 400, 18),
    ("旅骨", 2, "重相位对映体", 8, 400, 19),
    ("号角", 2, "炽合金块", 3, 300, 20),
])
def test_recipe_specific_morale_fee_and_probability(name, elite, product, mood, cost, rate):
    worker = person(name, elite)
    original = deepcopy(worker)
    row = workshop_data.effect(worker, product)
    assert (row["mood"], row["cost"], row["rate"]) == (mood, cost, rate)
    assert row["bonus"] == (rate - 10) * 10 and not row["conditional"]
    assert original == worker


def test_only_unlocked_catalog_skills_apply_without_duplicate_or_conditional_credit():
    worker = person("蓝毒", 0)
    original = worker["skills"][0]
    worker["skills"].extend([
        dict(original, fixed=900),
        dict(original, id="workshop_formula_free[000]", status="未解锁"),
        dict(original, id="workshop_formula_probability[120]", room="manufacture"),
        dict(original, id="workshop_formula_probability[020]"),  # skill books only
    ])
    result = workshop_data.effect(worker, "聚合剂")
    assert result["skill"] == "毒理学·α" and result["cost"] == 400 and result["rate"] == 17.5
    for name, rate in (("白铁", 10), ("九色鹿", 10), ("霜华", 15)):
        row = workshop_data.effect(person(name, 2), "提纯源岩")
        assert row["conditional"] and row["rate"] == rate and row["mood"] == 4


def test_a_forced_item_is_conditional_on_rolling_a_t3_byproduct():
    worker = person("莱伊", 2)
    row = workshop_data.effect(worker, "酮阵列")
    assert row["rate"] == 18 and row["drops"] == {"固源岩组": 100.0}
    for name in ("聚合剂", "固源岩组"):
        assert workshop_data.effect(worker, name)["drops"] == workshop_data.recipe(name)["drops"]


def test_optional_cloud_workshop_never_changes_the_rotation_layout(monkeypatch):
    _, building, project = income.base.__wrapped__(monkeypatch)
    before = project()
    assert "workshop" not in before
    station = building["workshop"] = {
        "slotId": "work", "level": 3, "lastUpdateTime": income.TS - 10,
        "chars": [{"charId": "actor", "ap": 8 * 360000 - 1}],
    }
    snap = project()
    assert snap["rooms"] == before["rooms"]
    assert snap["workshop"]["staff"] == [{"name": "actor", "mood": 7}]
    station["chars"] = None
    assert "workshop" not in project()
    station["chars"] = []
    assert project()["workshop"]["staff"] == []
    station["lastUpdateTime"] = income.TS + 1
    assert "workshop" not in project()


def test_worker_identity_and_snapshot_freshness_are_independent_of_base_scan(tmp_path, monkeypatch):
    account, snap, path = roster.base.__wrapped__(tmp_path, monkeypatch)
    member = {"name": "瑕光", "id": "char_423_blemsh", "elite": 2, "level": 1}
    raw = json.loads(path.read_text(encoding="utf8"))
    raw["own_opers"].append(member)
    path.write_text(json.dumps(raw), encoding="utf8")
    snap["chars"].append(member)
    row = snap["workshop"] = {
        "at": roster.TS - 40, "slot": "work", "level": 3, "staff": [{"name": "瑕光", "mood": 4}],
    }

    def current():
        return growth_staff.snapshot(account, tmp_path, roster.NOW)

    view = current()
    worker = view["people"]["瑕光"]
    assert view["rooms"]["加工站"]["staff"] == ["瑕光"]
    assert worker["room"] == "加工站" and worker["mood"] == 4
    assert workshop_data.effect(worker, "聚合剂")["cost"] == 0
    member["elite"] = 1
    assert "瑕光" not in current()["people"] and "加工站" not in current()["rooms"]
    member["elite"] = 2
    row["staff"][0]["name"] = "星熊"
    assert current()["people"]["星熊"]["room"] == "宿舍1"
    assert "加工站" not in current()["rooms"]
    row["staff"][0]["name"] = "瑕光"
    row["at"] = roster.TS - 901
    assert "加工站" not in current()["rooms"]
    row["at"] = roster.TS - 40
    assert "加工站" in current()["rooms"]
    with Ledger(tmp_path)._open(write=True) as db:
        db.execute("""INSERT INTO actions(id,owner,account_id,step,outcome,resolved_at)
                      VALUES('crafted',?,?,'material_craft','verified',?)""",
                   (identity(account), account.id, roster.NOW.isoformat()))
    assert "加工站" not in current()["rooms"]
