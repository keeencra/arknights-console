"""Build numeric mission constraints for the existing CN module cost catalog."""

import argparse
import json
import re
from pathlib import Path

ROLES = {
    "PIONEER": "先锋",
    "WARRIOR": "近卫",
    "TANK": "重装",
    "MEDIC": "医疗",
    "SNIPER": "狙击",
    "CASTER": "术师",
    "SUPPORT": "辅助",
    "SPECIAL": "特种",
    "MELEE": "近战位",
    "RANGED": "远程位",
}


ELEMENTS = {"1": "神经", "2": "侵蚀", "3": "灼燃", "4": "凋亡", "5": "狂躁"}
TARGETS = {
    "drone": "无人机",
    "sarkaz": "萨卡兹",
    "RANGED": "远程敌人",
    "infection": "感染生物",
    "BOSS": "领袖",
    "ELITE": "精英敌人",
}


def condition(row, op, stages, enemies):
    kind = row["template"].removeprefix("Equipment")
    args = row["paramList"]
    sid = row["jumpStageId"]
    rule = {"kind": kind}
    notes = []
    if sid:
        if args[:2] != ["3", sid]:
            raise ValueError(row["uniEquipId"])
        rule["stage"] = stages[sid]["code"]
        rule["stage_id"] = sid
        notes.append("三星通关 " + rule["stage"])
    elif kind in {
        "DeployStage",
        "SkillCastBattle",
        "SquadProStage",
        "SquadStarStage",
        "EventBattleMore",
        "DeployCharOrder",
        "BattleCharKilled",
        "BattleCharDamage",
        "DeployCharAndKillCnt",
    }:
        rule["battles"] = int(args[0])
        notes.append(f"{args[0]} 场，每场达标")
    else:
        notes.append("累计")
    if kind.startswith("SkillCast"):
        offset = 2 if sid else 1
        keys = args[offset].split(";")
        slots = {s["skillId"]: i for i, s in enumerate(op.get("skills", []), 1)}
        rule["skills"] = [slots[k] for k in keys]
        rule["casts"] = int(args[offset + 1])
        notes.append(f"释放技能 {rule['casts']} 次")
    elif kind == "SquadNum":
        rule["team"] = int(args[3]) + 1
    elif kind == "StageDeployCntAndSpec":
        rule["deployed"] = int(args[3]) + 1
        notes.append(f"上场干员 ≤ {rule['deployed']} 人")
    elif kind in ("SquadPro", "SquadProStage", "SquadStar", "SquadStarStage", "SquadPos"):
        limits = [pair.split(",") for pair in args[-1].split(";")]
        field = "rarity" if "Star" in kind else "position" if kind == "SquadPos" else "role"
        rule[field] = {v: int(n) for n, v in limits}
        count = 1 + sum(rule[field].values())
        if count > 1:
            notes.append("其余仅限" + "或".join(ROLES.get(v, v + "星") for _, v in limits))
        if count < 12:
            rule["team"] = count
    elif kind == "SquadProEx":
        rule["exclude"] = args[-1].split(";")
        notes.append("其余禁用" + "、".join(ROLES[k] for k in rule["exclude"]))
    elif kind == "SquadNoAnyDead":
        notes.append("全员存活")
    elif kind in ("DeployCharOrder", "DeployOneNoEvac"):
        rule["first"] = True
        notes.append("首位部署")
        if kind == "DeployOneNoEvac":
            rule["stay"] = True
            notes.append("留场至结束")
    elif kind in ("DeployTotal", "DeployStage"):
        notes.append(f"召唤 {args[1 if kind == 'DeployStage' else 0]} 次")
    elif kind.startswith("ElementBurst"):
        notes.append(f"{ELEMENTS[args[-1]]}爆发 {args[3 if sid else 1]} 次")
    elif "Damage" in kind:
        n = args[3 if sid else 2 if kind == "BattleCharDamage" else 1]
        rule["damage"] = int(n)
        notes.append(("元素伤害" if "Type" in kind else "伤害") + f" ≥ {n}")
    elif kind in ("CharKilled", "CharKilledStage", "BattleCharKilled", "DeployCharAndKillCnt"):
        if kind == "DeployCharAndKillCnt":
            rule["deploys"] = int(args[1])
            notes.append(f"部署 {args[1]} 次")
        n = {
            "CharKilled": 1,
            "CharKilledStage": 3,
            "BattleCharKilled": 2,
            "DeployCharAndKillCnt": 4,
        }[kind]
        rule["kills"] = int(args[n])
        notes.append(f"歼灭 ≥ {args[n]}")
    elif kind.startswith("Event"):
        detail = next(s for s in args if "," in s)
        constraints = detail.split(",")[2:]
        names = [enemies[k]["name"] for k in dict.fromkeys(re.findall(r"enemy_\w+", detail))]
        targets = names or [TARGETS[t] for t in constraints if t in TARGETS]
        if targets:
            rule["targets"] = targets
        skills = [int(s) for s in constraints if s in ("1", "2", "3")]
        skills += list(map(int, re.findall(r"skchr_\w+?_([123])\b", detail)))
        if skills:
            rule["skills"] = sorted(set(skills))
        if detail.startswith("DEATHDETAIL"):
            rule["kills"] = int(args[3] if kind == "EventStageKill" else args[-1])
            if kind == "EventStageKill":
                notes.append(f"总歼灭 ≥ {rule['kills']}")
            attack = "使用技能" if "ability" in constraints or skills else ""
            target = "或".join(targets) or "敌人"
            notes.append(f"{attack}歼灭{target} ≥ {args[-1]}")
        else:
            metrics = {
                "fall_down": "使" + ("或".join(targets) or "敌人") + "坠落",
                "output_unmovable": "束缚敌人",
                "retrigger_skill": "装备应变",
                "PROJECTILEBORN": "发射医疗弹",
                "SPAWN": "召唤",
            }
            notes.append(next(v for k, v in metrics.items() if k in detail) + f" ≥ {args[-1]} 次")
            if "projectile_breeze_s2" in detail:
                rule["skills"] = [2]
    else:
        raise ValueError(kind)
    if "skills" in rule:
        notes.append("或".join(str(i) for i in rule["skills"]) + " 技能")
    if "team" in rule:
        notes.append(f"编队 ≤ {rule['team']} 人")
    rule["summary"] = " · ".join(notes)
    return rule


def extended_stage(sid, stages, retro, zones):
    # Permanent maps can differ in both cost and section from the rerun.
    stage = retro["stageList"].get(sid, stages[sid])
    code, zid = stage["code"], stage["zoneId"]
    if (
        stage["stageId"] != sid
        or code != stages[sid]["code"]
        or stage["difficulty"] != "NORMAL"
        or stage["diffGroup"] != "NONE"
        or not stage["canBattleReplay"]
        or stage["isPredefined"]
        or stage["isStoryOnly"]
        or stage["etCost"] > 0
        or not 0 <= stage["apFailReturn"] <= stage["apCost"] <= 99
    ):
        raise ValueError(f"Unsupported module stage {sid}")
    zone = zones[zid]
    if sid in retro["stageList"] and re.fullmatch(r"[A-Z]{2}-(?:(?:EX|HX)-)?[0-9]{1,3}", code):
        act = retro["retroActList"][retro["zoneToRetro"][zid]]
        kind = {"BRANCHLINE": "intermezzi", "SIDESTORY": "side"}[act["type"]]
        title, section = act["name"], zone["zoneNameSecond"]
    elif stage["stageType"] == "MAIN" and zid == "main_8" and re.fullmatch(r"R8-\d+", code):
        kind, title, section = "special", zone["zoneNameSecond"], zone["zoneNameFirst"]
    else:
        raise ValueError(f"No navigation route for {sid}")
    if not title.strip() or not section.strip():
        raise ValueError(zid)
    return {
        "id": sid,
        "cost": stage["apCost"],
        "refund": stage["apFailReturn"],
        "kind": kind,
        "title": title.strip(),
        "zone": section.strip(),
        "replay": True,
        "advanced": "-EX-" in code or "-HX-" in code,
    }


def prerequisites(maps, stages, retro, zones, episodes):
    """Compile ordinary PASS edges, chapter gates and Amiya's two promotion routes."""
    facts, paths, cross = {}, {}, {}
    goals = {"WARRIOR": ["JT8-2"], "MEDIC": ["14-21", "14-22"]}

    def normal(sid):
        # Shared story nodes can point at the story-environment ID. The normal
        # counterpart satisfies that gate. Never dispatch an easy or tough ID.
        if sid.startswith("easy_"):
            actual = sid.replace("easy_", "main_", 1)
            if (
                stages[actual]["code"] != stages[sid]["code"]
                or stages[actual]["zoneId"] != stages[sid]["zoneId"]
            ):
                raise ValueError(sid)
            return actual
        return sid

    def visit(sid, archive=None, trail=()):
        sid = sid if archive else normal(sid)
        source = retro["stageList"] if archive else stages
        s = source[sid]
        code, zid = s["code"], s["zoneId"]
        if not code or sid in trail or s["difficulty"] != "NORMAL":
            raise ValueError(f"Invalid prerequisite {sid}")
        if code in facts:
            if facts[code]["id"] != sid:
                raise ValueError(f"Ambiguous prerequisite {code}")
            return code
        zone = zones[zid]
        parents, external = [], []
        gate = None
        if archive:
            chapter = retro["zoneToRetro"][zid]
            kind, name, section = (
                archive,
                retro["retroActList"][chapter]["name"],
                zone["zoneNameSecond"],
            )
        else:
            episode = int(zone["zoneNameTitleCurrent"])
            kind = "special" if episode == 8 else "main"
            name, section = zone["zoneNameSecond"], zone["zoneNameFirst"]
            previous = episodes[zid]["preposedZoneId"]
            if zid == "main_4" and previous is None:
                previous = "main_3"
            if previous:
                gate = visit(episodes[previous]["endStageId"], None, (*trail, sid))
        for edge in s["unlockCondition"]:
            if edge["completeState"] != "PASS":
                raise ValueError(f"Unknown gate {sid}")
            parent_id = edge["stageId"]
            if archive and parent_id not in source and stages[parent_id]["zoneId"] in episodes:
                external.append(visit(parent_id, None, (*trail, sid)))
                continue
            other_zone = source[parent_id]["zoneId"]
            if archive and retro["zoneToRetro"][other_zone] != chapter:
                continue
            parent = visit(parent_id, archive, (*trail, sid))
            group = parents if archive or zid == other_zone else external
            if parent not in group:
                group.append(parent)
        battle = (
            s["canBattleReplay"]
            and not s["isPredefined"]
            and not s["isStoryOnly"]
            and s["etCost"] <= 0
            and 0 <= s["apCost"] <= 99
        )
        category = (
            "battle"
            if battle
            else "story"
            if s["isStoryOnly"]
            else "tutorial"
            if re.search(r"(?:^|-)TR-\d+$", code)
            else "fixed"
        )
        row = {
            "kind": kind,
            "title": name.strip(),
            "zone": section.strip(),
            "id": sid,
            "cost": s["apCost"],
            "refund": s["apFailReturn"],
            "replay": bool(battle),
            "type": category,
            "advanced": "-EX-" in code or "-HX-" in code,
            "parents": parents,
        }
        if not archive:
            row.update(episode=episode, gate=gate, cross_parents=external)
        elif external:
            row["cross_parents"] = external
        facts[code] = row
        return code

    def trace(target, item):
        kind = item.get("kind")
        archive = kind if kind in ("intermezzi", "side") else None
        if visit(item["id"], archive) != target:
            raise ValueError(target)
        order = {}

        def append(code):
            if code in order:
                return
            node = facts[code]
            if gate := node.get("gate"):
                append(gate)
            for parent in node.get("cross_parents", []) + node["parents"]:
                append(parent)
            order[code] = True

        append(target)
        order.pop(target)
        paths[target] = [x for x in order if facts[x]["title"] == facts[target]["title"]]
        if archive:
            # A locked archive can name the mainline requirement on its title
            # panel before its first map is even accessible.
            gates = {c for x in [*paths[target], target] for c in facts[x].get("cross_parents", [])}
            if gates:
                facts[target]["archive_gates"] = sorted(gates)
        if earlier := [x for x in order if x not in paths[target]]:
            cross[target] = earlier

    for target, item in maps.items():
        trace(target, item)
    for sid in ["main_08-16", "main_14-19", "main_14-20"]:
        trace(stages[sid]["code"], {"id": sid})
    return facts, paths, cross, goals


def build(excel, catalog):
    def read(key):
        return json.loads((excel / (key + "_table.json")).read_text("utf-8-sig"))

    eq, chars, stages = read("uniequip"), read("character"), read("stage")["stages"]
    enemies = read("enemy_handbook")["enemyData"]
    retro, zone_table, patch = read("retro"), read("zone"), read("char_patch")
    zones = zone_table["zones"]
    maps, operators, rules = {}, {}, {}
    for sid, s in stages.items():
        code = s["code"]
        if (
            s["stageType"] in ("MAIN", "SUB")
            and s["difficulty"] == "NORMAL"
            and s["diffGroup"] in ("NONE", "NORMAL")
            and not s["isPredefined"]
            and s["canBattleReplay"]
            and not s["isStoryOnly"]
            and s["apCost"] > 0
            and re.fullmatch(r"S?\d{1,2}-\d{1,3}", code or "")
        ):
            if code in maps:
                raise ValueError(f"Ambiguous map {code}")
            maps[code] = {"id": sid, "cost": s["apCost"], "refund": s["apFailReturn"]}
    for cid, op in chars.items():
        if cid.startswith("char_"):
            operators[cid] = {
                "role": op["profession"],
                "branch": op["subProfessionId"],
                "position": op["position"],
                "rarity": str(op["rarity"]).removeprefix("TIER_"),
            }
    for mid, spec in catalog.items():
        equip = eq["equipDict"][mid]
        cid = spec["operator"]
        if equip["charId"] != cid or len(equip["missionList"]) != spec["missions"]:
            raise ValueError(f"Unexpected module {mid}")
        rules[mid] = []
        previous = 0
        for key in equip["missionList"]:
            row = eq["missionList"][key]
            if row["uniEquipMissionSort"] <= previous or row["uniEquipId"] != mid:
                raise ValueError(key)
            previous = row["uniEquipMissionSort"]
            forms = patch["infos"].get(cid, {}).get("tmplIds", [])
            form = next((k for k in forms if k in row["paramList"] and k != cid), None)
            op = patch["patchChars"][form] if form else chars.get(cid, {})
            rule = condition(row, op, stages, enemies)
            if form or cid == "char_002_amiya":
                role = op["profession"]
                rule["form"] = form or cid
                rule["profession"] = role
                rule["summary"] = ROLES[role] + "形态 · " + rule["summary"]
            if code := rule.get("stage"):
                sid = rule["stage_id"]
                if code not in maps:
                    maps[code] = extended_stage(sid, stages, retro, zones)
                if maps[code]["id"] != sid:
                    raise ValueError(f"Stage ID mismatch for {code}")
                if "kind" in maps[code]:
                    rule["navigation"] = {
                        k: v for k, v in maps[code].items() if k not in ("id", "refund")
                    }
            rules[mid].append(rule)
    facts, paths, cross, goals = prerequisites(
        maps, stages, retro, zones, zone_table["mainlineAdditionInfo"]
    )
    for entries in rules.values():
        for rule in entries:
            if code := rule.get("stage"):
                rule["prerequisites"] = paths[code]
                if code in cross:
                    rule["cross_prerequisites"] = cross[code]
    return {
        "missions": rules,
        "stages": maps,
        "prerequisite_stages": facts,
        "paths": paths,
        "cross_paths": cross,
        "form_stages": goals,
        "operators": operators,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("excel", type=Path)
    base = Path(__file__).resolve().parents[1] / "core/services"
    output = build(
        parser.parse_args().excel, json.loads((base / "module_catalog.json").read_text("utf8"))
    )
    lines = ["{"]
    for name, rows in output.items():
        lines.append(f'  "{name}": {{')
        lines.append(
            ",\n".join(
                "    "
                + json.dumps(k)
                + ": "
                + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                for k, v in sorted(rows.items())
            )
        )
        lines.append("  }," if name != "operators" else "  }")
    (base / "module_missions.json").write_text(
        "\n".join(lines) + "\n}\n", encoding="utf8", newline="\n"
    )
    print(len(output["stages"]), sum(map(len, output["missions"].values())))
