"""Offline CN module mission facts and deterministic filters for a reviewed plan."""

import json
import re
from functools import cache
from pathlib import Path


@cache
def index():
    return json.loads(Path(__file__).with_name("module_missions.json").read_text("utf8"))


def conditions(module):
    return index()["missions"].get(module, [])


def condition(route):
    entries = conditions(route.module)
    return entries[route.mission - 1] if route.mission <= len(entries) else {}


def path(stage, p):
    data = index()
    previous = data.get("cross_paths", {}).get(stage, []) if p.module_cross_chapter else []
    return [*previous, *data["paths"].get(stage, [])]


def parents(code, p):
    node = index()["prerequisite_stages"][code]
    ordered = list(node["parents"])
    if p.module_cross_chapter:
        ordered.extend(node.get("cross_parents", []))
        if not node["parents"] and node.get("gate"):
            ordered.append(node["gate"])
    return list(dict.fromkeys(ordered))


LABELS = {"intermezzi": "插曲", "side": "别传", "special": "特殊主题曲"}
ROLES = {"WARRIOR": "guard", "MEDIC": "medic", "CASTER": "caster"}


def navigation(route, p):
    """Bind a permanent map to this exact module and mission, including manual replay."""
    rule = condition(route)
    nav = rule.get("navigation")
    if not nav:
        if route.stage != "AUTO" and not re.fullmatch(r"S?[0-9]{1,2}-[0-9]{1,3}", route.stage):
            raise ValueError("该任务未授权此扩展关卡。")
        return None
    stage = rule["stage"]
    info = index()["stages"][stage]
    if route.stage not in ("AUTO", stage) or info["id"] != rule["stage_id"]:
        raise ValueError(f"该任务限定 {stage}，不能改刷其他关卡。")
    if any(info.get(k) != v for k, v in nav.items()):
        raise ValueError("关卡资料已变化，请更新模组索引。")
    if info["kind"] not in p.module_stage_kinds:
        raise ValueError(f"{stage} 需要授权{LABELS[info['kind']]}导航。")
    if info["advanced"] and not p.module_allow_ex:
        raise ValueError(f"{stage} 需要单独允许 EX / HX 普通难度。")
    if info["cost"] == 0 and not p.module_allow_zero_cost:
        raise ValueError(f"{stage} 需要单独允许零理智关卡。")
    if info["cost"] > p.sanity_cost_limit:
        raise ValueError(f"{stage} 超出单场理智上限。")
    return info


def maps(route, p):
    """The fixed map is mandatory. The account's pool applies only to free missions."""
    smart = route.stage == "AUTO"
    rule = condition(route)
    nav = navigation(route, p)
    if (
        not smart
        and not p.module_check_conditions
        and not p.module_low_cost
        and p.module_substitute == "off"
        and not p.module_support
        and not p.module_generate
        and not p.module_push
        and not nav
        and not rule.get("form")
    ):
        return [route.stage], {}
    fixed = rule.get("stage")
    if not rule or rule.get("unsupported"):
        raise ValueError("任务条件或指定关卡资料待核实。")
    if route.skill and rule.get("skills") and route.skill not in rule["skills"]:
        raise ValueError("指定技能与模组任务条件不一致。")
    if fixed and not smart and route.stage != fixed:
        raise ValueError(f"模组任务限定 {fixed}，不能改用 {route.stage}。")
    pool = ([fixed] if fixed else p.module_stage_pool) if smart else [route.stage]
    table = index()["stages"]
    if any(stage not in table for stage in pool):
        raise ValueError("候选关卡缺少可核实的普通关卡资料。")
    pool = [s for s in pool if table[s]["cost"] <= p.sanity_cost_limit]
    if not pool:
        raise ValueError("模组任务没有符合单场理智上限的候选关卡。")
    if p.module_stage_order == "cost":
        pool.sort(key=lambda stage: table[stage]["cost"])
    if rule.get("form") and p.module_fill_role:
        rule = {**rule, "fill_role": True}
    if rule.get("form") and p.module_switch_form:
        rule = {**rule, "switch_form": True}
    return pool, rule


def eligible(rule, unit, own, target):
    if not rule:
        return True
    if unit["name"] == target:
        if form := rule.get("form"):
            if own.get("currentTmpl", form) != form and not rule.get("switch_form"):
                return False
            role = unit.get("role", "").lower()
            if role != ROLES[rule["profession"]] and (
                role or not rule.get("fill_role") and rule["profession"] != "CASTER"
            ):
                return False
            if unit.get("skill", 0) > (3 if rule["profession"] == "CASTER" else 2):
                return False
        return not rule.get("skills") or unit.get("skill") in rule["skills"]
    info = index()["operators"].get(own.get("id") or own.get("charId"), {})
    if "exclude" in rule and (not info or info["role"] in rule["exclude"]):
        return False
    return all(
        field not in rule or info.get(field) in rule[field]
        for field in ("role", "position", "rarity")
    )


def verify(rule, job, target):
    if not rule:
        return
    if len(job["opers"]) > rule.get("team", 12):
        raise ValueError("作业超出任务人数限制。")
    deploys = [a["name"] for a in job["actions"] if a.get("type", "Deploy") in ("Deploy", "部署")]
    if "deployed" in rule and len(set(deploys)) > rule["deployed"]:
        raise ValueError("作业上场干员超过任务限制。")
    if rule.get("first") and deploys[0] != target:
        raise ValueError("目标干员必须首位部署。")
    if deploys.count(target) < rule.get("deploys", 1):
        raise ValueError("目标干员部署次数不足。")
    if rule.get("stay") and any(
        a.get("type") in ("Retreat", "撤退") and a.get("name", target) == target
        for a in job["actions"]
    ):
        raise ValueError("任务要求目标干员留场。")


def instruction(route):
    rule = condition(route)
    if not rule:
        return "条件待核实"
    text = rule["summary"]
    if nav := rule.get("navigation"):
        text += f" · {LABELS[nav['kind']]} → {nav['title']} → {nav['zone']} · 普通难度"
    return text
