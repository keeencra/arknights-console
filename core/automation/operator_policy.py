"""Authorizations for the next exact step of a saved, character-bound training plan."""

import hashlib
import json
from datetime import datetime

from core.automation.safety import SafetyViolationError
from core.planners import deadlines
from core.planners.training import catalog, item_name, level_cost

STEP = "operator_training"
LABELS = {
    "level": "升级",
    "elite": "精英化",
    "skill": "技能升级",
    "mastery": "开始专精",
    "finish": "完成专精",
}
PROGRESS = ("elite", "level", "skill", "slot", "rank")


def progress(options, history, synced_at):
    """Levels are monotonic. A training start pays for the rank but does not complete it."""
    busy = None
    for row in history:
        f = json.loads(row["facts"])
        if row["outcome"] == "manual_applied":
            if datetime.fromisoformat(row["resolved_at"]) >= synced_at:
                raise ValueError("人工确认养成后请重新同步干员练度。")
            continue
        evidence = json.loads(row["evidence"])
        if not settled(f["title"], f, evidence):
            raise ValueError("培养回执与登记目标不符，请核对台账。")
        job = f["job"]
        op = options.get(job["operator"])
        if job["kind"] == "finish":
            busy = None
        if not op or not op["owned"]:
            if job["kind"] == "mastery":
                busy = job
            continue
        if job["kind"] == "mastery":
            busy = None if (op["mastery"][job["slot"] - 1] or 0) >= job["to"] else job
        if (evidence["elite"], evidence["level"]) > (op["elite"], op["level"]):
            op.update(elite=evidence["elite"], level=evidence["level"])
            op.pop("_verified_xp", None)
        if (
            job["kind"] == "level"
            and (evidence["elite"], evidence["level"]) == (op["elite"], op["level"])
            and datetime.fromisoformat(row["resolved_at"]) >= synced_at
        ):
            op["_verified_xp"] = evidence["xp"]
        if job["kind"] == "skill":
            op["skill"] = max(op["skill"] or 0, job["to"])
        if job["kind"] in ("mastery", "finish"):
            index = job["slot"] - 1
            # Reserve already paid materials for the supply planner, even while in progress.
            op["mastery"][index] = max(op["mastery"][index] or 0, job["to"])
    return busy


def title(job):
    label = LABELS[job["kind"]]
    if job["slot"]:
        label = f"技能 {job['slot']} · {label}"
    return f"{job['name']} · {label} {job['to']}"


def _path(goal, op, allowed, can_train):
    spec = catalog()["operators"][goal.operator]
    elite, level, skill = op["elite"], op["level"], op["skill"]

    def job(kind, target, costs, slot=0, rank=0):
        return {
            "operator": goal.operator,
            "name": op["name"],
            "priority": goal.priority,
            **deadlines.fields(goal.deadline),
            "kind": kind,
            "elite": elite,
            "level": level,
            "skill": skill if kind in ("skill", "mastery") else None,
            "slot": slot,
            "rank": rank,
            "to": target,
            "costs": costs,
        }

    while elite <= goal.elite:
        end = goal.level if elite == goal.elite else spec["caps"][elite]
        if end > level:
            if "level" not in allowed:
                break
            yield job("level", end, level_cost(op, elite, level, end))
            level = end
        if elite >= goal.elite or "elite" not in allowed:
            break
        yield job("elite", elite + 1, spec["promote"][elite])
        elite, level = elite + 1, 1
    if "skill" in allowed and skill:
        while skill < goal.skill:
            phase, cost = spec["skills"][skill - 1]
            if elite < phase:
                break
            yield job("skill", skill + 1, cost)
            skill += 1
    if "mastery" in allowed and can_train and elite == 2 and skill == 7:
        for i, target in enumerate(goal.mastery):
            n = op["mastery"][i]
            if target and n is not None and n < target:
                yield job("mastery", n + 1, spec["mastery"][i][n][0], i + 1, n)
                return


def _queue(plan, options, busy, p):
    """Build only reachable steps. A disabled prerequisite never grants an extra action."""
    allowed = p.training_actions
    jobs = []
    for goal in sorted(plan.targets, key=deadlines.key):
        if goal.priority > p.training_priority or p.growth_auto_train and goal.priority > p.growth_priority:
            continue
        op = options[goal.operator]
        if busy and busy["operator"] == goal.operator:
            if (
                "mastery" in allowed
                and goal.mastery[busy["slot"] - 1] >= busy["to"]
                and busy["name"] == op["name"]
            ):
                # A paid mastery may outlive the deadline of its original plan.
                finish = {**busy, "kind": "finish", "costs": {}, "priority": goal.priority}
                finish.pop("deadline", None)
                finish.update(deadlines.fields(goal.deadline))
                jobs.insert(0, finish)
            continue

        jobs.extend(_path(goal, op, allowed, not busy))
        if jobs and jobs[-1]["kind"] == "mastery":
            break
    if p.growth_auto_train or any("deadline" in job for job in jobs):
        jobs.sort(key=deadlines.key)
    return jobs


def prepare(account, data, now=None, db=None):
    from pathlib import Path

    from core.automation.rewards import template_files
    from core.automation.training_supply import snapshot

    saved, plan, at, busy = snapshot(account, data, now, db, for_execution=True)
    p = account.autopilot.daily
    jobs = _queue(plan, saved["options"], busy, p)
    templates, controls = {}, ""
    if account.maa_dir:
        button = "OperBox/OperFiles/OperFilesEnterLevelUpButton"
        optional = Path(account.maa_dir) / "resource/template" / (button + ".png")
        paths = [button] if "level" in p.training_actions and optional.is_file() else []
        controls, templates = template_files(
            account.maa_dir,
            paths,
            {
                "Return": (0, 0, 180, 80),
                "OperFilesEnterLevelUpButton": (1147, 109, 1250, 179),
            },
        )
    # Bind original targets, not the cursor that advances after a verified receipt.
    basis = [
        saved["revision"],
        controls,
        p.model_dump(),
        catalog()["records"],
        [catalog()["operators"][g.operator] for g in plan.targets],
        catalog()["experience"],
        catalog()["lmd"],
    ]
    digest = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
    return {
        "digest": digest,
        "jobs": jobs,
        "reserve": plan.reserve,
        "exp_reserve": plan.exp_reserve,
        "at": at.isoformat(),
        "busy": busy,
        "templates": templates,
    }


def describe(state):
    lines = [f"练度同步 {state['at']}，保留 {state['reserve']} 龙门币、{state['exp_reserve']} 经验"]
    for job in state["jobs"]:
        costs = "、".join(f"{item_name(k)} × {n}" for k, n in job["costs"].items())
        if job["kind"] == "level":
            costs = "整级估算 " + costs + "，以核实的经验进度和结算为准"
        lines.append(f"{deadlines.label(job)} · {title(job)} · {costs or '仅核对已完成训练'}")
    return lines


def after(job):
    result = {k: job[k] for k in PROGRESS}
    kind = job["kind"]
    if kind in ("level", "skill"):
        result[kind] = job["to"]
    elif kind == "elite":
        result.update(elite=job["to"], level=1)
    elif kind == "finish":
        result["rank"] = job["to"]
    return result


def _number(n):
    return type(n) is int and 0 <= n <= 10**10


def _same(a, b):
    # Reject booleans, floats or numeric strings masquerading as integers in a receipt.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _level_bill(job, facts, reserve):
    db = catalog()
    phase = job["elite"]
    start, end = job["level"], job["to"]
    cap = db["operators"][job["operator"]]["caps"][phase]
    xp, result = facts.get("xp"), facts.get("target_xp")
    gains, prices = db["experience"][phase], db["lmd"][phase]
    if not (_number(xp) and _number(result) and start < end <= cap and xp < gains[start - 1]):
        return False
    used, stock = facts["paid"], facts["stock"]
    if set(used) != {"4001", *db["records"]}:
        return False
    amounts = [value for k, value in db["records"].items() if used[k]]
    required = sum(gains[start - 1 : end - 1]) - xp
    excess = sum(used[k] * n for k, n in db["records"].items()) - required
    if not amounts or not 0 <= excess < min(amounts):
        return False
    if (end == cap and result) or (end != cap and not excess == result < gains[end - 1]):
        return False
    if sum((stock[k] - used[k]) * n for k, n in db["records"].items()) < reserve:
        return False
    low = high = 0
    for level in range(start, end + (1 if result else 0)):
        size = gains[level - 1]
        gain = (result if level == end else size) - (xp if level == start else 0)
        total = prices[level - 1] * gain
        low += total // size
        high += (total + size - 1) // size
    return low <= used["4001"] <= high and used["4001"] > 0


def allowed(p, usage, target, f):
    job = f.get("job")
    if not isinstance(job, dict) or job.get("kind") not in LABELS:
        return False
    kind = "mastery" if job["kind"] == "finish" else job["kind"]
    return (
        p.operator_training
        and kind in p.training_actions
        and usage["training_steps"] < p.training_limit
        and type(job.get("priority")) is int
        and 1 <= job["priority"] <= p.training_priority
        and _number(f.get("cost"))
        and f["cost"] + usage["training_lmd"] <= p.training_lmd_limit
        and f.get("title") == target
        and type(f.get("quantity")) is int
        and f["quantity"] == 1
    )


def check_bill(state, target, f):
    if (
        not state["jobs"]
        or not _same(state["jobs"][0], f.get("job"))
        or f.get("templates") != state["digest"]
        or title(state["jobs"][0]) != target
    ):
        return False
    job = state["jobs"][0]
    paid, stock = f.get("paid"), f.get("stock")
    if (
        not isinstance(paid, dict)
        or not isinstance(stock, dict)
        or stock.keys() != paid.keys()
        or not all(_number(n) for n in [*stock.values(), *paid.values()])
        or any(n > stock[k] for k, n in paid.items())
        or f.get("cost") != paid.get("4001", 0)
    ):
        return False
    if "4001" in paid and stock["4001"] - paid["4001"] < state["reserve"]:
        return False
    if job["kind"] == "level":
        return _level_bill(job, f, state["exp_reserve"])
    return _same(job["costs"], paid)


def authorize(account, data, db, target, f):
    try:
        state = prepare(account, data, db=db)
        if check_bill(state, target, f):
            return
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise SafetyViolationError("干员档案或培养计划变化，请重新演练。") from exc
    raise SafetyViolationError("养成顺序、练度、账单或保留资源不符合本号计划。")


def settled(target, f, e):
    job = f["job"]
    # Legacy start receipts only recorded in_training. A timer never replaces it.
    if "training_seconds" in e and not (
        job["kind"] == "mastery" and type(e["training_seconds"]) is int
        and 0 < e["training_seconds"] < 100 * 3600
    ):
        return False
    return (
        target == title(job)
        and e.get("name") == job["name"]
        and e.get("home") is True
        and _same({k: e.get(k) for k in PROGRESS}, after(job))
        and _same(e.get("stock"), {k: n - f["paid"][k] for k, n in f["stock"].items()})
        and (job["kind"] != "level" or _same(e.get("xp"), f["target_xp"]))
        and (job["kind"] != "mastery" or e.get("in_training") is True)
        and (job["kind"] != "finish" or e.get("complete") is True)
    )
