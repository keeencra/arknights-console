"""Build the offline CN module cost index from a local public game-data checkout."""

import argparse
import json
from pathlib import Path


def build(excel: Path) -> dict[str, dict]:
    equipment = json.loads((excel / "uniequip_table.json").read_text("utf-8-sig"))["equipDict"]
    favor = json.loads((excel / "favor_table.json").read_text("utf-8-sig"))["favorFrames"]
    percent = {row["data"]["favorPoint"]: row["data"]["percent"] for row in favor}
    output = {}
    for mid, spec in sorted(equipment.items()):
        if spec["type"] != "ADVANCED" or not spec.get("itemCost"):
            continue
        if spec["unlockEvolvePhase"] != "PHASE_2" or set(spec["itemCost"]) != {"1", "2", "3"}:
            raise ValueError(f"Check unlock rules for {mid}")
        costs = []
        for tier in "123":
            items = spec["itemCost"][tier]
            cost = {i["id"]: i["count"] for i in items}
            if len(cost) != len(items) or any(
                type(n) is not int or n < 1 for n in cost.values()
            ):
                raise ValueError(f"Check costs for {mid}")
            costs.append(dict(sorted(cost.items(), key=lambda pair: (len(pair[0]), pair[0]))))
        output[mid] = {
            "operator": spec["charId"],
            "code": spec["typeName1"] + "-" + spec["typeName2"],
            "level": spec["unlockLevel"],
            "missions": len(spec["missionList"]),
            "trust": [percent[spec["unlockFavors"][tier]] for tier in "123"],
            "costs": costs,
        }
    if not output:
        raise ValueError("No module costs found")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("excel", type=Path, help="Path to zh_CN/gamedata/excel")
    args = parser.parse_args()
    entries = build(args.excel)
    lines = [
        "  " + json.dumps(key) + ": " + json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        for key, row in entries.items()
    ]
    path = Path(__file__).resolve().parents[1] / "core/services/module_catalog.json"
    path.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8", newline="\n")
    print(f"Indexed {len(entries)} modules")
