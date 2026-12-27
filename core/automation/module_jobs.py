"""Select and seal a formation on preview, then rebuild it offline before every claim."""

import hashlib
import heapq
import json
import re
import time
from collections import Counter
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field

from core.automation.copilot import _check_unit_fields, _unique_keys, validate_job
from core.config import ModuleRoute
from core.planners import prts
from core.planners.training import catalog
from core.services import module_conditions as conditions
from core.services.local_files import checked_path, save_model


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    binding: str
    jobs: dict[str, dict]
    backups: dict[str, list[dict]] = Field(default_factory=dict)
    stages: dict[str, str] = Field(default_factory=dict)
    prerequisites: dict[str, dict] = Field(default_factory=dict)
    forecasts: dict[str, dict] = Field(default_factory=dict)
    push_backups: dict[str, list[dict]] = Field(default_factory=dict)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def key(route):
    return f"{route.module}/{route.mission}"


def role_route(job, p):
    if job["operator"] != "char_002_amiya" or not p.module_switch_form or not p.module_push:
        return None
    rule = conditions.conditions(job["module"])[0]
    role = rule.get("profession")
    if role not in p.module_unlock_roles:
        return None
    # Internal route only. Mission 0 can never be submitted as a module task.
    return ModuleRoute.model_construct(
        module=job["module"],
        mission=0,
        stage=conditions.index()["form_stages"][role][-1],
        mode="prts",
    )


class Preset(dict):
    """A stage-provided team, verified on the locked squad screen at execution."""


class Roster(dict):
    """Keep unverified owned names separate from genuine formation gaps."""

    def __init__(self, operators, uncertain):
        super().__init__(operators)
        self.uncertain = uncertain


def roster(rows):
    owned = [r for r in rows if isinstance(r, dict) and r.get("own") is not False]
    names = Counter(str(r.get("name")) for r in owned)
    ids = Counter(str(r.get("id") or r.get("charId")) for r in owned)
    result = {}
    for r in owned:
        name, cid = r.get("name"), r.get("id") or r.get("charId")
        if (
            not isinstance(name, str)
            or not isinstance(cid, str)
            or names[name] != 1
            or ids[cid] != 1
        ):
            continue
        spec = catalog()["operators"].get(cid)
        elite, level = r.get("elite"), r.get("level")
        if (
            not spec
            or spec["name"] != name
            or type(elite) is not int
            or not 0 <= elite < len(spec["caps"])
            or type(level) is not int
            or not 1 <= level <= spec["caps"][elite]
            or type(r.get("potential", 1)) is not int
            or not 1 <= r.get("potential", 1) <= 6
        ):
            continue
        result[name] = {"potential": 1, **r, "_slots": len(spec["mastery"])}
    reported = set(names) | {
        catalog()["operators"][cid]["name"] for cid in ids if cid in catalog()["operators"]
    }
    return Roster(result, reported - result.keys())


_REQUIREMENTS = {
    "elite",
    "level",
    "potentiality",
    "potential",
    "skill_level",
    "skill_mastery",
    "module",
    "module_level",
    "skillLevel",
    "skillMastery",
    "skill_usage_mastery",
}
_UNIT = {"name", "role", "skill", "skill_usage", "skill_times", "requirements"}
_ACTION = {
    "name",
    "type",
    "skill_usage",
    "skill_times",
    "kills",
    "costs",
    "cost_changes",
    "cooling",
    "location",
    "direction",
    "pre_delay",
    "rear_delay",
    "timeout",
}


def _usable(unit, box, target, skill, rule=None):
    _check_unit_fields(unit)
    name = unit["name"]
    if isinstance(box, Preset):
        return bool(
            isinstance(name, str)
            and name.strip()
            and not unit.keys() - _UNIT
            and not unit.get("requirements")
        )
    own = box.get(name)
    if not own or unit.keys() - _UNIT or not conditions.eligible(rule, unit, own, target):
        return False
    if target == name == "阿米娅" and not rule:
        role = unit.get("role", "caster").lower()
        forms = {
            "caster": "char_002_amiya",
            "medic": "char_1037_amiya3",
            "guard": "char_1001_amiya2",
        }
        if role not in forms or (role != "caster" and unit.get("skill", 0) > 2):
            return False
        if own.get("currentTmpl") and own["currentTmpl"] != forms[role]:
            return False
    if target is None and name == "阿米娅":
        # First-clear teams need not include her, but must respect the active profession.
        form = own.get("_mission_form")
        if not form or not conditions.eligible(form, unit, own, name):
            return False
    req = unit.get("requirements", {})
    if not isinstance(req, dict) or req.keys() - _REQUIREMENTS:
        return False
    if any(type(v) is not int or v < -1 for v in req.values()):
        return False
    if req.get("module", -1) > 0 or req.get("module_level", -1) > 0:
        return False
    req = {k: v for k, v in req.items() if v >= 0}
    if "potential" in req and "potentiality" in req:
        return False
    if "potential" in req:
        req["potentiality"] = req.pop("potential")
    if (
        len({"skill_level", "skillLevel"} & req.keys()) > 1
        or len({"skillMastery", "skill_mastery", "skill_usage_mastery"} & req.keys()) > 1
    ):
        return False
    index = unit.get("skill", 0)
    if name == target and skill and index != skill:
        return False
    skills = own.get("skills")
    if index and (
        index > min(own["elite"] + 1, own["_slots"])
        or not isinstance(skills, (list, dict))
        or (len(skills) < index if isinstance(skills, list) else str(index) not in skills)
    ):
        return False
    # MAA levels 8–10 mean rank 7 plus mastery on the specified skill.
    level = req.pop("skillLevel", req.get("skill_level", 0))
    mastery = max(
        level - 7,
        req.get("skill_mastery", 0),
        req.get("skillMastery", 0),
        req.get("skill_usage_mastery", 0),
    )
    if (level or mastery) and (
        type(own.get("skill_level")) is not int or not 1 <= own["skill_level"] <= 7
    ):
        return False
    if mastery:
        if name == target == "阿米娅" and not rule and not own.get("currentTmpl"):
            return False
        if target is None and name == "阿米娅" and own.get("currentTmpl") != form["form"]:
            return False
        if name == target and rule and rule.get("form") and own.get("currentTmpl") != rule["form"]:
            # Default caster mastery does not prove the selected profession's skill rank.
            return False
        if not index or own["elite"] != 2 or own["skill_level"] != 7 or mastery > 3:
            return False
        learned = skills[index - 1] if isinstance(skills, list) else skills[str(index)]
        if isinstance(learned, dict):
            learned = learned.get("mastery", learned.get("specializeLevel"))
        if type(learned) is not int or not mastery <= learned <= 3:
            return False
    req.update(skill_level=min(7, level), skill_mastery=mastery)
    return prts.check_operator({**unit, "requirements": req}, box)[0] == "ok"


def _assign(slots, target, deployments):
    """Force the target into a deployed slot, then find a distinct owner for every other slot."""
    if target is None:
        # Prerequisites require a legal owned formation, not the module operator.
        for slot in slots:
            if slot in deployments:
                for candidate in sorted(slots[slot]):
                    try:
                        return _assign(slots, candidate, deployments)
                    except ValueError:
                        continue
        raise ValueError("前置关卡缺少可部署的全自有编队。")
    for fixed, choices in slots.items():
        if fixed not in deployments or target not in choices:
            continue
        owners = {target: fixed}

        def place(slot, seen, owners=owners):
            for name in slots[slot]:
                if name in seen or name == target:
                    continue
                seen.add(name)
                if name not in owners or place(owners[name], seen):
                    owners[name] = slot
                    return True
            return False

        if all(place(slot, set()) for slot in slots if slot != fixed):
            return {slot: name for name, slot in owners.items()}
    raise ValueError("没有能部署目标干员的全自有编队。")


def compile_job(raw, route, target, box, team_limit, maa_dir, rule=None):
    job = json.loads(raw, object_pairs_hook=_unique_keys) if isinstance(raw, str) else raw
    validate_job(route.stage, encode(job), maa_dir)
    difficulty = job.get("difficulty", 0)
    if job.keys() - {
        "opers",
        "groups",
        "stage_name",
        "actions",
        "minimum_required",
        "doc",
        "is_raid",
        "difficulty",
        "version",
    } or not (difficulty == "normal" or type(difficulty) is int and difficulty in (0, 1, 3)):
        raise ValueError("作业含不支持的任务参数。")
    groups = [{"name": u["name"], "opers": [u]} for u in job.get("opers", [])] + job.get(
        "groups", []
    )
    if not 1 <= len(groups) <= team_limit:
        raise ValueError("编队人数不符。")
    slots = {}
    for group in groups:
        label = group["name"]
        if label in slots or group.keys() - {"name", "opers"}:
            raise ValueError("作业编队组重复或无效。")
        slots[label] = {
            u["name"]: u for u in group["opers"] if _usable(u, box, target, route.skill, rule)
        }
    deployments = {
        a["name"] for a in job["actions"] if a.get("type", "Deploy") in ("Deploy", "部署")
    }
    chosen = _assign(slots, target, deployments)
    actions = []
    for a in job["actions"]:
        if a.keys() - _ACTION - {"doc", "doc_color"}:
            raise ValueError("战斗参数不支持。")
        action = {k: v for k, v in a.items() if k in _ACTION}
        if action.get("name"):
            action["name"] = chosen[action["name"]]
        for k in action.keys() - {"name", "type", "direction", "location"}:
            if (
                type(action[k]) is not int
                or not (-99 if k == "cost_changes" else 0) <= action[k] <= 2147483647
            ):
                raise ValueError("作业参数越界。")
        actions.append(action)
    units = [{"skill": 0, **slots[label][chosen[label]]} for label in slots]
    if rule and rule.get("form"):
        for unit in units:
            if unit["name"] == target:
                unit["role"] = conditions.ROLES[rule["profession"]]
    compiled = {"stage_name": job["stage_name"], "opers": units, "actions": actions}
    if "minimum_required" in job:
        if not re.fullmatch(
            r"v?[0-9]+[.][0-9]+[.][0-9]+(?:[-.][a-zA-Z0-9]+)*", job["minimum_required"]
        ):
            raise ValueError("作业版本号无效。")
        compiled["minimum_required"] = job["minimum_required"]
    validate_job(route.stage, encode(compiled), maa_dir)
    conditions.verify(rule, compiled, target)
    return compiled


def _fetch(url):
    # Only public level and job IDs are queried. Never upload role, operator names or roster.
    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=22) as response:
        data = response.read(4_194_305)
        if len(data) > 4_194_304:
            raise ValueError("PRTS 返回过大。")
        return json.loads(data, object_pairs_hook=_unique_keys)


def _public_row(row, level):
    flag = row.get("not_enough_rating")
    verified = flag is False or (type(flag) is int and flag == 0)
    raw = row.get("content")
    try:
        job = json.loads(raw, object_pairs_hook=_unique_keys) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return None
    if not isinstance(job, dict) or row.get("available") is False:
        return None
    return {"id": row["id"], "verified": verified, "content": job, "level": level}


class UnresolvedStage(ValueError):
    """The public catalog has no unambiguous normal stage for this code."""


def candidates(stage, pages, deadline):
    if time.monotonic() >= deadline:
        raise ValueError("PRTS 匹配超时，请减少关卡或页数。")
    # The public catalog can put the #f# challenge variant before the ordinary
    # map. Never guess an ID from the displayed number (e.g. 7-16).
    ids = {
        r["stage_id"]
        for r in prts.load_levels(_fetch)
        if isinstance(r, dict)
        and r.get("cat_three") == stage
        and isinstance(r.get("stage_id"), str)
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", r["stage_id"])
    }
    expected = conditions.index()["stages"].get(stage) or conditions.index()[
        "prerequisite_stages"
    ].get(stage, {})
    if len(ids) != 1 or (
        expected and ids != {expected["id"]} and ("kind" in expected or ids != {stage})
    ):
        raise UnresolvedStage(f"PRTS 无法唯一核对普通关卡 {stage}。")
    level = ids.pop()
    seen = set()
    for page in range(1, pages + 1):
        if time.monotonic() >= deadline:
            raise ValueError("PRTS 匹配超时，请减少关卡或页数。")
        query = urlencode(
            {
                "page": page,
                "limit": prts.JOB_LIMIT,
                "levelKeyword": level,
                "desc": "true",
                "orderBy": "hot",
            }
        )
        rows = _fetch(f"{prts.PRTS_API}/copilot/query?{query}")["data"]["data"]
        if not isinstance(rows, list) or len(rows) > prts.JOB_LIMIT:
            raise ValueError("PRTS 分页数据异常。")
        decoded = False
        for row in rows:
            if (
                not isinstance(row, dict)
                or type(row.get("id")) is not int
                or not 1 <= row["id"] <= 2147483647
            ):
                continue
            if row["id"] in seen or row.get("available") is False:
                decoded = True
                continue
            candidate = _public_row(row, level)
            if candidate and _formation_summary(candidate["content"]):
                decoded = True
                seen.add(row["id"])
                yield candidate
        if rows and not decoded:
            raise ValueError("PRTS 返回的作业列表格式异常，无法确认候选作业。")
        if len(rows) < prts.JOB_LIMIT:
            break


def _formation_summary(job):
    return bool(
        isinstance(job.get("stage_name"), str)
        and job["stage_name"]
        and isinstance(job.get("opers", []), list)
        and isinstance(job.get("groups", []), list)
        and (job.get("opers") or job.get("groups"))
        and isinstance(job.get("actions", []), list)
    )


def _eligible(row, route, p):
    return (
        type(row.get("id")) is int
        and 1 <= row["id"] <= 2147483647
        and (not route.job_id or row["id"] == route.job_id)
        and type(row.get("verified")) is bool
        and (not p.module_prts_verified or row["verified"])
    )


def _editable(route, box):
    return route.mission > 0 and route.mode != "proxy" and not isinstance(box, Preset)


def _adaptive(route, box, p):
    return _editable(route, box) and (
        p.module_low_cost or p.module_substitute != "off" or p.module_support
    )


def _priority(row, score):
    # Keep the public rating preference within each ownership tier.
    return (score[0], not row["verified"], *score[1:])


def _shortlist(rows, route, name, box, p, rule=None):
    # The query endpoint normally omits actions. Filter locally before fetching details.
    ranked = []
    for row in rows:
        if not _eligible(row, route, p):
            continue
        job = row["content"]
        try:
            if _adaptive(route, box, p):
                from core.automation import module_adapt

                score = module_adapt.estimate(job, route, name, box, p, rule)
                ranked.append((_priority(row, score), row))
                continue
            groups = [[u] for u in job.get("opers", [])] + [
                g["opers"] for g in job.get("groups", [])
            ]
            if not 1 <= len(groups) <= min(p.module_prts_team, (rule or {}).get("team", 12)):
                continue
            slots = {
                i: {u["name"] for u in choices if _usable(u, box, name, route.skill, rule)}
                for i, choices in enumerate(groups)
            }
            _assign(slots, name, slots)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
            continue
        # For damage/kill targets, fewer competing operators are preferable.
        ranked.append(((not row["verified"], len(slots)), row))
    return sorted(ranked, key=lambda pair: pair[0])


def _resolve(rows, route, name, box, p, maa_dir, deadline, details, rule):
    # A summary can omit the deployment order. If that forces a more expensive
    # team (or a loan), consider the next better estimate before committing.
    pending = []
    for i, (score, summary) in enumerate(_shortlist(rows, route, name, box, p, rule)):
        while pending and pending[0][0] <= score:
            yield heapq.heappop(pending)[2]
        row = summary
        if "actions" not in row["content"]:
            number = row["id"]
            if number not in details:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                result = _fetch(f"{prts.PRTS_API}/copilot/get/{number}")["data"]
                if (
                    not isinstance(result, dict)
                    or type(result.get("id")) is not int
                    or result["id"] != number
                ):
                    raise ValueError("PRTS 作业编号与详情不符。")
                details[number] = result
            row = _public_row(details[number], summary["level"])
            if (
                p.module_generate
                and details[number].get("available") is not False
                and (
                    not row
                    or not _formation_summary(row["content"])
                    or not row["content"].get("actions")
                )
            ):
                raise ValueError("PRTS 详情格式异常，暂停生成作业。")
            if not row or not _eligible(row, route, p):
                continue
            if any(
                row["content"].get(k) != summary["content"].get(k)
                for k in ("stage_name", "opers", "groups", "difficulty")
            ):
                if p.module_generate:
                    raise ValueError("PRTS 作业摘要与详情不一致，暂停生成作业。")
                continue
            row["verified"] = row["verified"] and summary["verified"]
        # Without local map resources only a non-executable preview is possible.
        # With MAA configured the independent tile index must resolve internal IDs.
        if not maa_dir and row["content"].get("stage_name") == row["level"]:
            row = {**row, "content": {**row["content"], "stage_name": route.stage}}
        chosen = select([row], route, name, box, p, maa_dir, rule)
        if chosen and _adaptive(route, box, p):
            from core.automation import module_adapt

            actual = _priority(row, module_adapt.rank(chosen["content"], chosen, p))
            heapq.heappush(pending, (actual, i, chosen))
        elif chosen:
            yield chosen
    while pending:
        yield heapq.heappop(pending)[2]


def select(rows, route, name, box, p, maa_dir, rule=None):
    best = None
    for row in rows:
        if not _eligible(row, route, p):
            continue
        try:
            extra = {}
            if _adaptive(route, box, p):
                from core.automation import module_adapt

                compiled, extra = module_adapt.adapt(
                    row["content"], route, name, box, p, maa_dir, rule
                )
                rank = _priority(row, module_adapt.rank(compiled, extra, p))
                extra = {**extra, "original": row["content"]}
            else:
                compiled = compile_job(
                    row["content"], route, name, box, p.module_prts_team, maa_dir, rule
                )
                rank = (not row["verified"], len(compiled["opers"]))
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
            RecursionError,
        ):
            continue
        if best is None or rank < best[0]:
            best = (
                rank,
                {"id": row["id"], "verified": row["verified"], "content": compiled, **extra},
            )
    return best[1] if best else None


def _generated(route, name, box, p, maa_dir, rule):
    if not p.module_generate or p.module_complex or route.job_id or not _editable(route, box):
        return None
    from core.automation import module_generate
    from core.services import combat_stats

    if combat_stats.forecasts().get(route.stage, {}).get("analysis", {}).get("special"):
        return None

    try:
        raw = module_generate.generate(route, name, box, p, maa_dir, rule)
        if not raw:
            return None
        compiled = compile_job(
            raw, route, name, box, min(p.module_generate_team, p.module_prts_team), maa_dir, rule
        )
    except (ValueError, TypeError, KeyError, IndexError, OSError, RecursionError, OverflowError):
        return None
    return {"id": 0, "verified": False, "generated": True, "content": compiled}


def _local(route, name, box, p, maa_dir, rule, review):
    from core.automation import module_forecast

    if p.module_complex and _editable(route, box) and not route.job_id:
        return module_forecast.candidates(
            route, name, box, p, maa_dir, rule, review.lookup(route.stage)
        )
    simple = _generated(route, name, box, p, maa_dir, rule)
    return [simple] if simple else []


def optimize(f, e):
    meta = f.get("copilot", {})
    return bool(
        meta.get("complex")
        and meta.get("next_strategies")
        and f.get("verify_failure") is True
        and e.get("failure") == "defeat"
        and e.get("job_sha256") == meta.get("sha256")
    )


def preferred(f, e):
    if optimize(f, e) and "defeated_enemies" in e:
        return "defense" if 2 * e["defeated_enemies"] < f["copilot"]["enemy_total"] else "rush"
    return None


def _resume(plans, attempted, limit):
    """Reconstruct each decision from confirmed defeats in this same reviewed family."""
    remaining = list(plans)
    for i, entry in enumerate(attempted):
        old = entry["meta"]
        if (
            not entry["retry"]
            or i >= limit
            or len(remaining) < 2
            or not old.get("complex")
            or old.get("family") != remaining[0][0].get("family")
            or old["sha256"] != remaining[0][0]["sha256"]
            or old.get("next_strategies") != [m["strategy"] for m, _ in remaining[1:]]
        ):
            raise ValueError("战败记录与本次优化策略不一致，暂停本日重试。")
        remaining.pop(0)
        if mode := entry.get("prefer"):
            remaining.sort(key=lambda pair: pair[0]["deployment"] != mode)
    if len(attempted) >= limit:
        return remaining[:1]
    if len(remaining) > 1 and remaining[0][0].get("complex"):
        remaining[0][0]["next_strategies"] = [m["strategy"] for m, _ in remaining[1:]]
    return remaining


def _swap_policy(p):
    return digest(
        [
            p.module_substitute,
            p.module_substitute_limit,
            [s.model_dump() for s in p.module_substitutions],
        ]
    )


def receipt(state, route, p):
    record = state["recordings"].get(route.stage)
    required = state.get("criteria", {}).get(key(route))
    if (
        record
        and (not required or record.get("criteria") == required)
        and route.mode != "proxy"
        and {**record["route"], "mode": route.mode} == route.model_dump()
        and not record.get("support")
        and (not record.get("complex") or p.module_complex)
        and (not record.get("plan", {}).get("special") or p.module_special)
        and (
            not record.get("replacements")
            or (p.module_substitute != "off" and record.get("swap_policy") == _swap_policy(p))
        )
        and (
            p.module_generate and not route.job_id and len(record["team"]) <= p.module_generate_team
            if record.get("generated")
            else record["verified"] or not p.module_prts_verified
        )
        and len(record["team"]) <= p.module_prts_team
    ):
        return record
    return None


def effective(state, route):
    return state["resolved"].get(key(route), route)


def switches(p, route):
    if route.job_id or route.mode == "proxy":
        return []
    reasons = []
    if p.module_switch_failure:
        reasons.append("failure")
    if p.module_switch_stalled and route.mode == "replace":
        reasons.append("stalled")
    return reasons


def strategy(job):
    # Different IDs or version labels can refer to exactly the same instructions.
    return digest([job["opers"], job["actions"]])


def _different(used, job):
    return not any(
        (job["id"] > 0 and m["id"] == job["id"])
        or m["sha256"] == digest(job["content"])
        or m.get("strategy") == strategy(job["content"])
        for m in used
    )


def _match(route, pool, rule, name, box, p, maa_dir, state, query, review):
    label = key(route)
    tried = state["tried"].get(label, [])
    used = [entry["meta"] for entry in tried]
    existing = next(
        (s for s in pool if receipt(state, route.model_copy(update={"stage": s}), p)), None
    )
    limit = p.module_switch_limit if switches(p, route) else 0
    if tried and tried[-1]["meta"].get("complex") and not existing:
        stage = tried[-1]["meta"]["route"]["stage"]
        if stage not in pool:
            raise ValueError("战败关卡已不在本次授权范围。")
        actual = route.model_copy(update={"stage": stage})
        return stage, _local(actual, name, box, p, maa_dir, rule, review)
    borrowed, checked = None, []
    for stage in [existing] if existing else pool:
        actual = route.model_copy(update={"stage": stage})
        saved = receipt(state, actual, p)
        if saved and ("stalled" not in switches(p, route) or len(tried) >= limit):
            return stage, []
        if saved:
            used.append(saved)
        rows, details, deadline = query
        if stage not in rows:
            try:
                rows[stage] = list(candidates(stage, p.module_prts_pages, deadline))
            except UnresolvedStage:
                if len(pool) == 1 or saved:
                    raise
                # Never guess the ID. Try the next explicitly allowed map instead.
                continue
        checked.append(actual)
        chosen = []
        for job in _resolve(rows[stage], actual, name, box, p, maa_dir, deadline, details, rule):
            if not _different(used, job):
                continue
            chosen.append(job)
            used.append(
                {
                    "id": job["id"],
                    "strategy": strategy(job["content"]),
                    "sha256": digest(job["content"]),
                }
            )
            if len(chosen) >= 1 + max(0, limit - len(tried)) - int(bool(saved)):
                break
        if not saved and chosen and chosen[0].get("support"):
            if borrowed is None:
                borrowed = (stage, chosen)
            continue
        if chosen or saved:
            return stage, chosen
    if borrowed:
        return borrowed
    # A network failure or ambiguous map is not an empty result. Try local plans
    # only on maps whose public search completed, after exhausting the pool.
    for actual in checked:
        try:
            local = _local(actual, name, box, p, maa_dir, rule, review)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            if len(checked) == 1:
                raise ValueError(
                    f"{actual.stage} 地图、波次或部署方案无法核实，暂停生成。"
                ) from None
            continue
        if local and _different(used, local[0]):
            return actual.stage, local
    requirement = "可执行" if p.module_support else "全自有"
    fallback = "，也未生成符合条件的本地作业" if p.module_generate and not route.job_id else ""
    if p.module_complex and not route.job_id:
        fallback += "。请核对出敌资料、防线与波次上限、对空授权及可用编队"
    raise ValueError(
        f"{name} 任务 {route.mission} · {'、'.join(pool)} 在指定页内没有符合条件的{requirement} PRTS 作业{fallback}。"
    )


def _validated(choices, actual, rule, name, box, p, maa_dir, review):
    result = []
    plans = []
    if any(job.get("complex") for job in choices):
        plans = _local(actual, name, box, p, maa_dir, rule, review)
        if not p.module_complex or encode(plans) != encode(choices):
            raise ValueError("地图、出敌波次或复杂作业方案变化，请重新演练。")
        family = digest(plans)
    for i, saved in enumerate(choices):
        if plans:
            chosen = plans[i]
        elif saved.get("generated") is True:
            chosen = _generated(actual, name, box, p, maa_dir, rule) if len(choices) == 1 else None
        else:
            raw = {**saved, "content": saved.get("original", saved.get("content"))}
            chosen = select([raw], actual, name, box, p, maa_dir, rule)
        if (
            not chosen
            or encode(saved) != encode(chosen)
            or not _different([m for m, _ in result], chosen)
        ):
            raise ValueError("本号干员、任务或 PRTS 作业已变更，请重新演练。")
        compiled = chosen["content"]
        meta = {
            "route": actual.model_dump(),
            "id": chosen["id"],
            "verified": chosen["verified"],
            "slot": p.module_prts_slot,
            "sha256": digest(compiled),
            "strategy": strategy(compiled),
            "team": [[u["name"], u["skill"]] for u in compiled["opers"]],
        }
        if rule:
            meta["criteria"] = digest(rule)
        for field in ("support", "replacements", "generated"):
            if chosen.get(field):
                meta[field] = chosen[field]
        if meta.get("replacements"):
            meta["swap_policy"] = _swap_policy(p)
        if plans:
            meta.update(
                {
                    k: chosen[k]
                    for k in (
                        "complex",
                        "variant",
                        "forecast",
                        "routes",
                        "waves",
                        "enemy_total",
                        "plan",
                    )
                }
            )
            meta.update(family=family, deployment=chosen["plan"]["deployment"])
        if chosen.get("generated"):
            meta["deployments"] = [
                [a["name"], *a["location"], a["direction"]]
                for a in compiled["actions"]
                if a["type"] == "Deploy"
            ]
        elif p.module_low_cost and _editable(actual, box):
            from core.automation.module_adapt import rank

            score = rank(compiled, chosen, p)
            meta["above_preference"] = score[1]
            meta["total_stars"] = score[2]
        result.append((meta, encode(compiled)))
    return result


def _prerequisites(selection, actual, state, p, box, maa_dir, query, refresh, review):
    catalog = conditions.index()
    promotion = actual.mission == 0
    if "阿米娅" in box and not promotion:
        own = box["阿米娅"]
        form = conditions.condition(actual)
        if not form.get("form"):
            form = next(
                (
                    rules[0]
                    for rules in catalog["missions"].values()
                    if rules and rules[0].get("form") and rules[0]["form"] == own.get("currentTmpl")
                ),
                {},
            )
        if form:
            box = Roster(
                {
                    **box,
                    "阿米娅": {
                        **own,
                        "_mission_form": {
                            "form": form["form"],
                            "profession": form["profession"],
                            "switch_form": p.module_switch_form,
                        },
                    },
                },
                getattr(box, "uncertain", ()),
            )
    rows, details, deadline = query
    codes = list(reversed(conditions.path(actual.stage, p)))
    if promotion:
        codes.insert(0, actual.stage)
    for code in codes:
        info = catalog["prerequisite_stages"][code]
        fixed = info["type"] == "fixed"
        tutorial = info["type"] == "tutorial"
        if (
            info["type"] == "story"
            or code in state["cleared"]
            or (fixed and not p.module_fixed)
            or (tutorial and not p.module_tutorial)
        ):
            continue
        if code == "14-22" and promotion:
            continue
        if (
            info["cost"] > p.sanity_cost_limit
            or not (fixed or tutorial)
            and not info["cost"]
            and not p.module_allow_zero_cost
            or info["advanced"]
            and not p.module_allow_ex
        ):
            continue
        route = actual.model_copy(update={"stage": code, "skill": 0, "job_id": 0, "mode": "prts"})
        saved = f"{key(actual)}/{code}"
        attempts = state.get("push_tried", {}).get(code, [])
        if attempts and (
            not attempts[-1]["retry"]
            or not p.module_optimize
            or len(attempts) > p.module_optimize_limit
            or attempts[-1]["meta"]["route"] != route.model_dump()
        ):
            continue
        roster_box = Preset() if fixed or tutorial else box
        name = "阿米娅" if code in ("JT8-2", "14-21") else None
        if name and (roster_box.get(name, {}).get("elite") != 2 or not promotion):
            continue
        if refresh and saved not in selection.prerequisites:
            try:
                if code not in rows and not attempts:
                    rows[code] = list(candidates(code, p.module_prts_pages, deadline))
                choice = (
                    None
                    if attempts
                    else next(
                        _resolve(
                            [row for row in rows[code] if row["level"] == info["id"]],
                            route,
                            name,
                            roster_box,
                            p,
                            maa_dir,
                            deadline,
                            details,
                            None,
                        ),
                        None,
                    )
                )
                if choice:
                    selection.prerequisites[saved] = choice
                elif not promotion and all(
                    row["level"] == info["id"] for row in rows.get(code, [])
                ):
                    local = _local(route, name, roster_box, p, maa_dir, None, review)
                    if local:
                        selection.prerequisites[saved] = local[0]
                        selection.push_backups[saved] = local[1:]
            except (
                ValueError,
                OSError,
                HTTPException,
                KeyError,
                TypeError,
                IndexError,
                RecursionError,
            ):
                # An unavailable prerequisite never authorizes a substitute or blocks
                # direct use of a target that is already open.
                continue
        if saved in selection.prerequisites:
            if not (promotion or fixed or tutorial):
                review.lookup(code)
            chosen = _validated(
                [selection.prerequisites[saved], *selection.push_backups.get(saved, [])],
                route,
                None,
                name,
                roster_box,
                p,
                maa_dir,
                review,
            )
            if len(chosen) > 1 and not chosen[0][0].get("complex"):
                raise ValueError("普通前置作业不允许自动重试。")
            chosen = _resume(chosen, attempts, p.module_optimize_limit)
            if len(chosen) > 1:
                state["push_alternatives"][(key(actual), code)] = [item[0] for item in chosen[1:]]
            if fixed or tutorial:
                chosen[0][0]["preset"] = True
            if name == "阿米娅":
                unit = next(
                    u
                    for u in selection.prerequisites[saved]["content"]["opers"]
                    if u["name"] == name
                )
                chosen[0][0]["source_role"] = next(
                    k
                    for k, v in conditions.ROLES.items()
                    if v == unit.get("role", "caster").lower()
                )
            state["push_jobs"][(key(actual), code)] = chosen[0]


def prepare(account, data, state, jobs, refresh):
    from core.automation import module_forecast

    p = account.autopilot.daily
    state.update(
        resolved={},
        alternatives={},
        limits={},
        criteria={},
        push_jobs={},
        push_alternatives={},
        forecasts={},
    )
    targets = {g["module"] for g in state["targets"] if g["priority"] <= p.module_priority}
    routes = {key(r): r for r in p.module_routes if r.mode != "proxy" and r.module in targets}
    if "mission" not in p.module_actions:
        routes = {}
    promotions = {
        job["module"]: r
        for job in jobs
        if (r := role_route(job, p)) and r.stage not in state["cleared"]
    }
    if not p.module_training or not (
        routes
        or promotions
        or p.module_unlock_roles
        and any(mid.endswith(("_amiya2", "_amiya3")) for mid in targets)
    ):
        return {}, ""
    scope = [account.id, account.server.value, account.autopilot.expected_uid]
    path = checked_path(data, f"state/module_jobs/{digest(scope)}.json")
    binding = digest(
        [scope, state["revision"], p.model_dump(), state["roster"], conditions.index()]
    )
    box = roster(state["roster"])
    pending = {job["module"]: job for job in jobs if job["current"] == 0}
    needed = {}
    for label, route in routes.items():
        progress = state["progress"].get(route.module)
        if route.module not in pending or route.mission > pending[route.module]["missions"]:
            continue
        if progress and progress[route.mission - 1][0] == progress[route.mission - 1][1]:
            continue
        needed[label] = route

    selection = Selection(binding=binding, jobs={})
    if (not refresh or not (needed or promotions)) and path.exists():
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("模组作业缓存超出限制。")
        cached = Selection.model_validate_json(path.read_bytes())
        if cached.binding == binding:
            selection = cached
    prepared = {}
    query = ({}, {}, time.monotonic() + 90)
    review = module_forecast.Review(selection, state, p, refresh, query[-1])
    for label, route in needed.items():
        name = pending[route.module]["name"]
        pool, rule = conditions.maps(route, p)
        if rule:
            state["criteria"][label] = digest(rule)
        tried = state["tried"].get(label, [])
        improving = bool(tried and tried[-1]["meta"].get("complex"))
        stopped = tried and (
            not tried[-1]["retry"]
            or (
                not p.module_optimize or len(tried) > p.module_optimize_limit
                if improving
                else len(tried) > p.module_switch_limit
                or tried[-1]["reason"] not in switches(p, route)
            )
        )
        if refresh and not stopped:
            try:
                stage, chosen = _match(
                    route, pool, rule, name, box, p, account.maa_dir, state, query, review
                )
            except (OSError, HTTPException, KeyError, TypeError, RecursionError, IndexError) as exc:
                raise ValueError(f"{route.stage} 的 PRTS 作业查询失败，请稍后重新演练。") from exc
            selection.stages[label] = stage
            if chosen:
                selection.jobs[label] = chosen[0]
                selection.backups[label] = chosen[1:]
        if stopped:
            continue
        stage = selection.stages.get(label)
        if stage not in pool:
            raise ValueError("智能选关或作业授权已变化，请重新演练。")
        actual = route.model_copy(update={"stage": stage})
        existing = receipt(state, actual, p)
        choices = (
            [selection.jobs[label]] if label in selection.jobs else []
        ) + selection.backups.get(label, [])
        review.lookup(stage)
        complex_job = bool(choices and choices[0].get("complex"))
        limit = (
            p.module_optimize_limit
            if complex_job
            else (p.module_switch_limit if switches(p, route) else 0)
        )
        if len(choices) > 1 + (max(2, limit) if complex_job and p.module_optimize else limit):
            raise ValueError("备用作业超出授权。")
        candidates_left = _validated(choices, actual, rule, name, box, p, account.maa_dir, review)
        if (improving or complex_job) and not existing:
            candidates_left = _resume(candidates_left, tried, limit)
        if complex_job and existing:
            candidates_left = []
        used = [item["meta"] for item in tried]
        if existing:
            used.append(existing)
        candidates_left = [
            (m, d)
            for m, d in candidates_left
            if not any(
                (m["id"] > 0 and old["id"] == m["id"])
                or old["sha256"] == m["sha256"]
                or old.get("strategy") == m["strategy"]
                for old in used
            )
        ]
        if not existing:
            if not candidates_left:
                raise ValueError("本号干员、任务或 PRTS 作业已变更，请重新演练。")
            prepared[label] = candidates_left.pop(0)
        if candidates_left and len(tried) < limit:
            state["alternatives"][label] = [m for m, _ in candidates_left]
        if rule:
            state["limits"][label] = conditions.index()["stages"][stage]["cost"]
    if p.module_push:
        for route in promotions.values():
            _prerequisites(selection, route, state, p, box, account.maa_dir, query, refresh, review)
        for label, route in needed.items():
            stage = selection.stages.get(label)
            if stage and (
                label in prepared or receipt(state, route.model_copy(update={"stage": stage}), p)
            ):
                actual = route.model_copy(update={"stage": stage})
                _prerequisites(
                    selection, actual, state, p, box, account.maa_dir, query, refresh, review
                )
    if len(encode(selection.model_dump())) > 16_000_000:
        raise ValueError("模组作业过多，请减少任务。")
    if refresh and (needed or promotions):
        save_model(path, selection)
    # Keep all selected stages and jobs in the digest as each mission advances.
    for label, stage in selection.stages.items():
        if label in routes:
            state["resolved"][label] = routes[label].model_copy(update={"stage": stage})
    return prepared, digest(selection.model_dump())


def instructions(state, route, p):
    label = key(route)
    tried = state["tried"].get(label, [])
    record = receipt(state, route, p)
    selected = state["copilots"].get(label)
    if not record and selected and selected[0].get("complex"):
        return {"verify_failure": True}
    reasons = switches(p, route) if label in state["alternatives"] else []
    if record:
        reasons = [r for r in reasons if r == "stalled"]
    result = {}
    if p.module_switch_failure and not record and route.mode != "proxy":
        result["verify_failure"] = True
    if reasons:
        result["switch_on"] = reasons
    if record and "stalled" in switches(p, route):
        result["replay"] = record
    if tried and not record:
        result["attempt"] = len(tried) + 1
    return result


def source(meta):
    if meta.get("complex"):
        if meta.get("plan", {}).get("special"):
            return f"特殊关卡优化方案 {meta['variant']}" if meta["variant"] else "本地特殊关卡作业"
        return f"本地优化方案 {meta['variant']}" if meta["variant"] else "本地复杂作业"
    return "本地生成作业" if meta.get("generated") else f"PRTS #{meta['id']}"


def within(p, u, meta):
    if not isinstance(meta, dict):
        return False
    if meta.get("complex") or meta.get("plan", {}).get("live"):
        from core.automation.module_live import authorized

        if not authorized(p, meta):
            return False
    support = meta.get("support")
    swaps = meta.get("replacements", [])
    if meta.get("complex") and (
        not p.module_complex
        or not meta.get("generated")
        or meta.get("variant")
        and (not p.module_optimize or u["module_optimized_runs"] >= p.module_optimize_limit)
    ):
        return False
    if support and (
        not p.module_support
        or not isinstance(support, str)
        or p.module_support_names
        and support not in p.module_support_names
        or u["module_support_runs"] >= p.module_support_limit
    ):
        return False
    if (
        not isinstance(swaps, list)
        or swaps
        and (p.module_substitute == "off" or len(swaps) > p.module_substitute_limit)
    ):
        return False
    if meta.get("generated"):
        return bool(
            p.module_generate
            and not (support or swaps)
            and u["module_generated_runs"] < p.module_generate_limit
        )
    return True


def battle_receipt(f, e, locked):
    meta = f["copilot"]
    if e.get("job_sha256") != meta["sha256"]:
        return False
    if meta.get("support"):
        return (
            e.get("support_request") == meta["support"]
            and e.get("support_used") is True
            and e.get("recorded") is False
            and e.get("replaced") is False
            and "locked" not in e
        )
    return (
        "support_request" not in e
        and "support_used" not in e
        and e.get("recorded") is True
        and e.get("locked") == locked
        and e.get("replaced") is (f["previous"] == "existing")
    )


def _label(meta):
    team = "、".join(
        f"{name}（{skill}技能）" if skill else f"{name}（默认技能）" for name, skill in meta["team"]
    )
    verified = "评价充足" if meta["verified"] else "评价不足"
    squad = "系统预设" if meta.get("preset") else f"第 {meta['slot']} 编队"
    if meta.get("generated"):
        verified = "实验性，未经实战验证"
        facing = {"Up": "上", "Left": "左", "Down": "下", "Right": "右"}
        sequence = "、".join(f"{n} ({x},{y}) 朝{facing[d]}" for n, x, y, d in meta["deployments"])
        if meta.get("complex"):
            from core.automation.module_forecast import annotation

            live = meta["plan"].get("live")
            timing = ""
            if live:
                timing = "\n实战识别　" + (
                    "可调整部署顺序与技能检查"
                    if live["deploy"] and live["skill"]
                    else "可调整部署顺序"
                    if live["deploy"]
                    else "可调整技能检查"
                    if live["skill"]
                    else "按核准目标操作场地"
                    if live.get("field")
                    else "仅观察，原作业不变"
                )
                if live["first"]:
                    timing += " · 首位部署锁定"
                if live.get("tracking"):
                    timing += (
                        f" · 连续 {live['confirm']} 帧确认轨迹"
                        if live.get("camera")
                        else " · 缺少有效视角或识别条件，本关停用跟踪、动态选位与提前拦截"
                    )
                    if live.get("camera") and live.get("barless"):
                        timing += " · 无血条轨迹" + (
                            "允许按授权调整" if live["motion_actions"] else "仅预警"
                        )
                if live.get("dynamic_camera"):
                    if live.get("calibration"):
                        from core.automation import module_calibration

                        timing += " · " + module_calibration.describe(live.get("view_options"))
                        timing += " · 镜头稳定并校准后"
                        timing += "可部署" if live["pan_deploy"] else "不部署"
                        timing += "、允许释放就绪技能" if live["pan_skill"] else "、不释放技能"
                    elif live.get("camera") and not live.get("calibrate"):
                        timing += " · 跟随移动镜头，偏离初始视角时仅预警"
                    elif live.get("calibrate"):
                        timing += " · 缺少校准所需视角或格高，仅展示方案"
                    else:
                        timing += " · 缺少移动镜头视角或格高，沿用原作业"
            return (
                f"{source(meta)} · {verified} · {squad} · {meta['sha256'][:12]}\n"
                f"编队技能　{team}\n部署顺序　{sequence}\n战术规划　{annotation(meta)}{timing}"
            )
        team += " · 部署顺序 " + sequence
    if "above_preference" in meta:
        squad += f" · 合计 {meta['total_stars']} 星，超出偏好 {meta['above_preference']} 人"
    if meta.get("replacements"):
        squad += " · 替换 " + "、".join(f"{a}→{b}" for a, b in meta["replacements"])
    if meta.get("support"):
        squad += f" · 请求借用助战 {meta['support']}，不保存代理"
    return f"{source(meta)} · {verified} · {squad} · {team} · {meta['sha256'][:12]}"


def describe(state, route, p):
    if route.mode == "proxy":
        return "仅限已录代理"
    label = key(route)
    existing = receipt(state, route, p)
    item = state["copilots"].get(label)
    if existing:
        text = f"复用已核实代理 · {source(existing)}"
        if existing.get("replacements"):
            text += " · 替换 " + "、".join(f"{a}→{b}" for a, b in existing["replacements"])
    elif item:
        text = ("\n\n" if item[0].get("complex") else "") + _label(item[0])
    else:
        return "本日暂停" if label in state["tried"] else "任务已完成"
    if label in state["limits"]:
        joiner = "" if text.startswith("\n") else " · "
        text = f"条件匹配 · 单场 {state['limits'][label]} 理智" + joiner + text
    if note := state.get("forecasts", {}).get(route.stage):
        text = note + " · " + text
    if conditions.condition(route).get("form"):
        text += " · " + ("按目标补全缺失职业" if p.module_fill_role else "仅明确标注目标职业的作业")
    for i, meta in enumerate(state["alternatives"].get(label, []), 1):
        text += ("\n\n战败优化候选 · " if meta.get("complex") else f" · 备选 {i} ") + _label(meta)
    if item and item[0].get("support") and label not in state["alternatives"]:
        text += " · 仅在无记录时作战" if route.mode != "replace" else " · 保留已有记录"
    elif not existing or label in state["alternatives"]:
        text += "\n" if item and item[0].get("complex") else " · "
        text += "允许覆盖原代理" if route.mode == "replace" else "仅在无记录时生成"
    return text
