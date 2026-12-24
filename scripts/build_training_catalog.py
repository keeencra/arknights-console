"""Rebuild compact training and infrastructure tables from local CN Excel JSONs."""

import argparse
import json
from pathlib import Path


def phase(cond):
    return int(cond["phase"].split("_")[-1])


def materials(items):
    costs = {item["id"]: item["count"] for item in items or []}
    if len(costs) != len(items or []) or any(type(n) is not int or n < 1 for n in costs.values()):
        raise ValueError("Unexpected cost")
    return costs


def build(excel: Path) -> dict:
    def load(name):
        return json.loads((excel / (name + ".json")).read_text("utf-8-sig"))

    base = load("building_data")
    const = load("gamedata_const")
    chars = load("character_table")
    items = load("item_table")
    operators = {}
    buffs = {}
    recipes = {}
    for cid, riic in sorted(base["chars"].items()):
        op = chars[cid]
        rarity = int(op["rarity"].split("_")[-1])
        phases = op["phases"]
        promote = []
        for n, entry in enumerate(phases[1:]):
            gold = const["evolveGoldCost"][rarity - 1][n]
            if gold < 0:
                raise ValueError(cid)
            promote.append({**materials(entry["evolveCost"]), "4001": gold})
        slots = []
        for slot in riic["buffChar"]:
            levels = []
            for row in slot["buffData"]:
                bid = row["buffId"]
                buff = base["buffs"][bid]
                buffs[bid] = [
                    buff["buffName"],
                    buff["roomType"].lower(),
                    buff["efficiency"],
                    buff["targets"],
                ]
                levels.append([phase(row["cond"]), row["cond"]["level"], bid])
            slots.append(levels)
        operators[cid] = {
            "name": op["name"],
            "rarity": rarity,
            "caps": [p["maxLevel"] for p in phases],
            "promote": promote,
            "skills": [
                [phase(l["unlockCond"]), materials(l["lvlUpCost"])] for l in op["allSkillLvlup"]
            ],
            "mastery": [
                [[materials(l["levelUpCost"]), l["lvlUpTime"]] for l in s["levelUpCostCond"]]
                for s in op["skills"]
            ],
            "slots": slots,
        }
    for category, types in (
        ("manufactFormulas", {"F_ASC"}),
        ("workshopFormulas", {"F_EVOLVE", "F_SKILL"}),
    ):
        for row in base[category].values():
            if row["formulaType"] not in types or row["count"] != 1 or not row["costs"]:
                continue
            recipe = materials(row["costs"])
            if row.get("goldCost"):
                recipe["4001"] = row["goldCost"]
            if row["itemId"] in recipes:
                raise ValueError("Ambiguous recipe")
            recipes[row["itemId"]] = recipe
    return {
        "experience": const["characterExpMap"],
        "lmd": const["characterUpgradeCostMap"],
        "records": {k: v["gainExp"] for k, v in items["expItems"].items()},
        "recipes": recipes,
        "buffs": buffs,
        "operators": operators,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("excel", type=Path)
    data = build(parser.parse_args().excel)
    target = Path(__file__).resolve().parents[1] / "core/services/training_catalog.json"

    def encode(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    operators = data.pop("operators")
    entries = [encode(k) + ":" + encode(v) for k, v in operators.items()]
    text = encode(data)[:-1] + ',"operators":{\n' + ",\n".join(entries) + "\n}}\n"
    target.write_text(text, encoding="utf-8", newline="\n")
    print(
        len(operators), "operators,", len(data["buffs"]), "buffs,", len(data["recipes"]), "recipes"
    )
