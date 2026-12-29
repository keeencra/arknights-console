"""Exact-module goals, role-bound progress and validation inside the claim transaction."""

import hashlib
import json
from datetime import UTC, datetime

from core.automation import module_access, module_jobs, sanity_policy, training_supply
from core.automation.safety import SafetyViolationError
from core.planners import deadlines
from core.planners.monthly_card import game_date
from core.planners.training import catalog as operators
from core.planners.training import item_name
from core.services import module_conditions
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir

STEP = "module_training"
LABELS = {"mission": "模组任务", "unlock": "解锁", "upgrade": "升级"}
BLOCK = "mod_unlock_token"


def _int(n, low=0, high=10**10):
    return type(n) is int and low <= n <= high


def _same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _history(account, data, db, at, day):
    from core.automation.ledger import Ledger

    levels, progress, recordings, tried = {}, {}, {}, {}
    access = {
        "restore": None,
        "opened": set(),
        "cleared": set(),
        "unlocked_roles": set(),
        "push_tried": {},
    }
    for row in Ledger(data).training_history(account, db, step=STEP):
        f = json.loads(row["facts"])
        manual = row["outcome"] == "manual_applied"
        if manual:
            recordings.pop(f.get("stage"), None)
            if datetime.fromisoformat(row["resolved_at"]) >= at:
                raise ValueError("人工确认模组操作后请重新同步干员档案。")
        e = json.loads(row["evidence"])
        if not manual and not settled(row["target"], f, e):
            raise ValueError("模组回执不完整，暂停托管。")
        if f["kind"] in module_access.KINDS:
            if f["kind"] == "form" and f["return"]:
                access["restore"] = f
            elif f["kind"] == "restore":
                access["restore"] = None
            elif f["kind"] == "chapter":
                access["opened"].add(f["chapter"])
            elif f["kind"] in ("story", "prerequisite"):
                if not manual and e.get("failure"):
                    if f["game_day"] == day:
                        access["push_tried"].setdefault(f["stage"], []).append(
                            {
                                "meta": f["copilot"],
                                "retry": module_jobs.optimize(f, e),
                                "prefer": module_jobs.preferred(f, e),
                            }
                        )
                    continue
                access["cleared"].add(f["stage"])
                if f.get("unlock_role") and f["goal"] == f["stage"]:
                    access["unlocked_roles"].add(f["unlock_role"])
                    if f["return"] and (manual or e.get("role") == f["to_role"]):
                        access["restore"] = f
                recordings.pop(f["stage"], None)
            continue
        if manual:
            continue
        mid = f["job"]["module"]
        levels[mid] = max(levels.get(mid, 0), e["current"])
        progress[mid] = e["progress"]
        if f.get("method") == "copilot" and e.get("recorded"):
            recordings[f["stage"]] = f["copilot"]
        if f.get("kind") == "mission":
            if not e.get("failure"):
                access["cleared"].add(f["stage"])
            reason = problem(f, e)
            meta = f.get("copilot") or f.get("replay")
            if meta and reason:
                if reason == "stalled" and f.get("switch_on"):
                    recordings.pop(f["stage"], None)
                if f["game_day"] == day:
                    label = f"{mid}/{f['mission']}"
                    tried.setdefault(label, []).append(
                        {
                            "meta": meta,
                            "reason": reason,
                            "retry": reason in f.get("switch_on", []) or module_jobs.optimize(f, e),
                            "prefer": module_jobs.preferred(f, e),
                        }
                    )
    return levels, progress, recordings, tried, access


def snapshot(account, data, now=None, db=None):
    from core.services.modules import module_report

    saved = module_report(account, data)
    plan = saved["plan"]
    if not saved["saved_at"] or not plan["targets"]:
        raise ValueError("请先在「模组培养」为本号添加并保存目标。")
    box = resource(checked_path(resolve_account_dir(account, data), "latest_OperBoxData.json"))
    at = training_supply.verify_box(box, saved, now or datetime.now(UTC))
    return {
        "revision": saved["revision"],
        **progress_state(account, data, db, box, at, now, plan, saved["options"]),
    }


def progress_state(account, data, db, box, at, now, plan, options):
    from core.services.modules import catalog, reported_level

    p = account.autopilot.daily
    cap = min(p.module_priority, p.growth_priority) if p.growth_auto_train else p.module_priority
    # A promotion verified in the same run can satisfy a module prerequisite before
    # the next export. Verify the original owner first, then apply monotonic receipts.
    trained = {}
    if p.growth_auto_train:
        from core.automation.ledger import Ledger
        from core.automation.operator_policy import progress as apply_training

        for mid, op in options.items():
            if op["owned"]:
                trained[catalog()[mid]["operator"]] = {
                    "owned": True, "elite": op["elite"], "level": op["op_level"],
                    "skill": None, "mastery": [None] * 3,
                }
        apply_training(trained, Ledger(data).training_history(account, db), at)
    levels, progress, recordings, tried, access = _history(account, data, db, at, game_date(now))
    steps, cursor = [], {}
    for goal in sorted(plan["targets"], key=deadlines.key):
        if goal["priority"] > cap:
            continue
        mid = goal["module"]
        spec, op = catalog()[mid], options[mid]
        cid = spec["operator"]
        name = op["name"]
        raw = training_supply.verify_owner(box, cid, op, op["op_level"])
        if operators()["operators"][cid]["name"] != name:
            raise ValueError("模组干员编号和名称不对应。")
        current = op["current"]
        if raw.get("modules") and raw.get("equip"):
            alternate = reported_level({"modules": raw["equip"], "module": raw.get("module")}, mid)
            if alternate != current:
                raise ValueError(f"{name} {spec['code']} 的模组导出有冲突，请重新同步。")
        if current is None:
            # Never turn an invalid or contradictory export into a manual level.
            entries = raw.get("modules") or raw.get("equip") or []
            if isinstance(entries, dict):
                entries = [entries] if mid not in entries else [{"id": mid}]
            if not isinstance(entries, list) or any(
                isinstance(item, dict) and mid in (item.get("id"), item.get("equipId"))
                for item in [*entries, raw.get("module")]
            ):
                raise ValueError(f"{name} {spec['code']} 的模组导出有冲突，请重新同步。")
            current = plan["confirmed"].get(mid)
        if current is None:
            raise ValueError(
                f"{name} {spec['code']} 等级未知。请核对并在模组培养补录，未解锁填 0。"
            )
        start = max(current, cursor.get(mid, 0), levels.get(mid, 0))
        end = min(goal["level"], p.module_max_level)
        cursor[mid] = max(start, end)
        for level in range(start + 1, end + 1):
            cost = spec["costs"][level - 1]
            if not cost or "4001" not in cost or not all(_int(v, 1) for v in cost.values()):
                raise ValueError(f"{name} {spec['code']} 第 {level} 级缺少可靠费用。")
            steps.append(
                {
                    "module": mid,
                    "name": name,
                    "operator": cid,
                    "code": spec["code"],
                    "priority": goal["priority"],
                    **deadlines.fields(goal.get("deadline")),
                    "current": level - 1,
                    "to": level,
                    "elite": trained[cid]["elite"] if cid in trained else op["elite"],
                    "level": trained[cid]["level"] if cid in trained else op["op_level"],
                    "required": spec["level"],
                    "trust": spec["trust"][level - 1],
                    "missions": spec["missions"],
                    "costs": cost,
                }
            )
    return {
        "at": at,
        "reserve": plan["reserve"],
        "progress": progress,
        "recordings": recordings,
        "tried": tried,
        **access,
        "roster": box["own_opers"],
        "steps": steps,
        "targets": [g for g in plan["targets"] if g["priority"] <= cap] if p.growth_auto_train else plan["targets"],
    }


def routes(p, job, state=None):
    if "mission" not in p.module_actions or job["current"]:
        return {}
    return {
        r.mission: (module_jobs.effective(state, r).stage if state else r.stage)
        for r in p.module_routes
        if r.module == job["module"] and r.mission <= job["missions"]
    }


def route_for(p, job, mission, state):
    raw = next(r for r in p.module_routes if r.module == job["module"] and r.mission == mission)
    return module_jobs.effective(state, raw)


def prepare(account, data, now=None, db=None, *, refresh=False, recovery=False, projected=None):
    from core.automation.rewards import template_files
    from core.automation.sanity_screen import COST, REGIONS
    from core.services.modules import catalog

    state = snapshot(account, data, now, db)
    p = account.autopilot.daily
    jobs, locked, notes, waiting = [], set(), [], set()
    for job in state["steps"]:
        mid = job["module"]
        if mid in locked:
            continue
        if job["elite"] != 2 or job["level"] < job["required"]:
            if (projected or {}).get(job["operator"], 0) < job["required"]:
                notes.append(f"{job['name']} {job['code']} 需精二 {job['required']} 级，跳过")
                locked.add(mid)
                continue
            # Include future routes in the preview and its binding, never in live jobs.
            waiting.add(mid)
        action = "unlock" if job["to"] == 1 else "upgrade"
        if action not in p.module_actions:
            locked.add(mid)
            tasks = state["progress"].get(mid)
            if not any(not tasks or tasks[i - 1][0] < tasks[i - 1][1] for i in routes(p, job)):
                continue
        jobs.append(job)
    # Include the full route in the authorization even for an existing locked replay.
    # Keep it stable while tasks finish within a single confirmed batch.
    navigation = {}
    active = {g["module"] for g in state["targets"] if g["priority"] <= p.module_priority}
    if (original := state["restore"]) and (
        not p.module_switch_form
        or not p.module_restore_form
        or original["job"]["module"] not in active
    ):
        raise ValueError("上轮阿米娅原职业待恢复，请核实原目标和恢复授权。")
    if recovery and original:
        # A new run after an interruption has a separate, restoration-only grant.
        # No public job query, battle resources or currency limits are required.
        fingerprint, templates = (
            template_files(account.maa_dir, [], REGIONS) if account.maa_dir else ("", {})
        )
        return {
            **state,
            "templates": templates,
            "jobs": [],
            "notes": [],
            "copilots": {},
            "alternatives": {},
            "push_jobs": {},
            "navigation": {},
            "digest": module_jobs.digest(
                ["restore", original, state["revision"], fingerprint, p.model_dump()]
            ),
        }
    pending = {j["module"] for j in jobs if j["current"] == 0}
    if "mission" in p.module_actions:
        for route in p.module_routes:
            if route.module not in active:
                continue
            rule = module_conditions.condition(route)
            if rule.get("navigation"):
                navigation[module_jobs.key(route)] = module_conditions.index()["stages"][
                    rule["stage"]
                ]
            if route.module in pending and rule:
                progress = state["progress"].get(route.module)
                if not progress or progress[route.mission - 1][0] < progress[route.mission - 1][1]:
                    module_conditions.navigation(route, p)
    state["navigation"] = navigation
    copilots, binding = module_jobs.prepare(account, data, state, jobs, refresh)
    for label, info in navigation.items():
        state["limits"][label] = info["cost"]
    stages = set()
    for goal in state["targets"]:
        if goal["priority"] <= p.module_priority and "mission" in p.module_actions:
            stages.update(
                module_jobs.effective(state, r).stage
                for r in p.module_routes
                if r.module == goal["module"] and module_jobs.effective(state, r).stage != "AUTO"
            )
    paths, regions = [], REGIONS.copy()
    if stages or p.module_unlock_roles:
        paths = [COST, "StageNavigation/Episode/StageTheme"]
        episodes = set()
        for stage in stages:
            kind = module_conditions.index()["stages"].get(stage, {}).get("kind")
            if kind not in ("side", "intermezzi"):
                episodes.add(
                    "08" if kind == "special" else stage.split("-")[0].removeprefix("S").zfill(2)
                )
        for prefix in sorted(episodes):
            key = prefix + "@EnterEpisodeNew"
            paths.append("StageNavigation/Episode/" + key)
            regions[key] = (0, 0, 1280, 720)
    # Let an offline dry run show exact costs and routes even without recognition resources.
    fingerprint, templates = (
        template_files(account.maa_dir, paths, regions) if account.maa_dir else ("", {})
    )
    basis = [
        state["revision"],
        p.model_dump(),
        fingerprint,
        [catalog()[g["module"]] for g in state["targets"]],
    ]
    if navigation:
        basis.append(navigation)
    if binding:
        basis.append(binding)
    digest = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
    return {
        **state,
        "digest": digest,
        "templates": templates,
        "jobs": [job for job in jobs if job["module"] not in waiting],
        "conditional": [job for job in jobs if job["module"] in waiting],
        "notes": notes,
        "copilots": copilots,
    }


def available(state, p, usage, job, i):
    route = route_for(p, job, i, state)
    if route.mode != "proxy" and module_jobs.key(route) not in state["resolved"]:
        return False
    return (
        route.mode == "proxy"
        or module_jobs.receipt(state, route, p) is not None
        or (
            module_jobs.key(route) in state["copilots"]
            and usage["module_prts_runs"] < p.module_prts_runs
            and module_jobs.within(p, usage, state["copilots"][module_jobs.key(route)][0])
        )
    )


def actionable(state, p, usage):
    if state["restore"]:
        return True
    if not state["jobs"]:
        return False
    job = state["jobs"][0]
    kind = "unlock" if job["current"] == 0 else "upgrade"
    if (
        kind in p.module_actions
        and usage["module_steps"] < p.module_limit
        and usage["module_lmd"] + job["costs"]["4001"] <= p.module_lmd_limit
    ):
        return True
    tasks = state["progress"].get(job["module"])
    return usage["module_runs"] < p.module_mission_runs and any(
        (not tasks or tasks[i - 1][0] < tasks[i - 1][1])
        and available(state, p, usage, job, i)
        and title(job, "mission", i, stage) not in usage["module_stalled"]
        for i, stage in routes(p, job, state).items()
    )


def title(job, kind, index=None, stage=None):
    base = f"{job['name']} · {job['code']} · "
    if kind == "mission":
        return base + f"模组任务 {index} · {stage}"
    return base + f"{LABELS[kind]}至 {job['to']} 级"


def describe(state, p, *, prerequisites_only=False):
    lines = [] if prerequisites_only else [
        f"干员同步 {state['at'].isoformat()}，保留 {state['reserve']} 龙门币、{p.module_block_reserve} 模组数据块"
    ]
    for job in [*state["jobs"], *state.get("conditional", [])]:
        for i, stage in routes(p, job, state).items():
            route = route_for(p, job, i, state)
            method = module_jobs.describe(state, route, p)
            lines.append(
                f"{deadlines.label(job)} · {title(job, 'mission', i, stage)} · "
                f"{module_conditions.instruction(route)} · {method}"
            )
        kind = "unlock" if job["to"] == 1 else "upgrade"
        if kind in p.module_actions and not prerequisites_only:
            cost = "、".join(f"{item_name(k)} × {n}" for k, n in job["costs"].items())
            lines.append(
                f"{deadlines.label(job)} · {title(job, kind)} · 信赖 ≥ {job['trust']}% · {cost}"
            )
    return lines + module_access.describe(state, p) + state["notes"]


def valid_progress(values, job, previous=None):
    if not isinstance(values, list) or len(values) != job["missions"]:
        return False
    for i, pair in enumerate(values):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not _int(pair[1], 1, 9999999)
            or not _int(pair[0], 0, pair[1])
        ):
            return False
        if previous:
            old, total = previous[i]
            if pair[0] != pair[1] and (pair[1] != total or pair[0] < old or old == total):
                return False
    return True


def affordable(p, stage, before, cost):
    if _int(cost, 0, 0):
        info = module_conditions.index()["stages"].get(stage)
        return bool(
            info
            and info.get("kind") in p.module_stage_kinds
            and info["cost"] == 0
            and p.module_allow_zero_cost
            and _int(before, p.sanity_reserve, 999)
        )
    return sanity_policy.affordable(p, STEP, before, cost)


def allowed(p, u, target, f):
    kind = f.get("kind")
    if "copilot" in f and not module_jobs.within(p, u, f["copilot"]):
        return False
    if kind in module_access.KINDS:
        return module_access.allowed(p, u, target, f)
    if (
        not p.module_training
        or kind not in p.module_actions
        or not _int(f.get("quantity"), 1, 1)
        or not _int(f.get("cost"))
    ):
        return False
    if kind == "mission":
        return (
            u["module_runs"] < p.module_mission_runs
            and (f.get("method") != "copilot" or u["module_prts_runs"] < p.module_prts_runs)
            and f["cost"] == 0
            and target not in u["module_stalled"]
            and affordable(p, f.get("stage"), f.get("before"), f.get("sanity"))
        )
    return (
        u["module_steps"] < p.module_limit and 0 < f["cost"] <= p.module_lmd_limit - u["module_lmd"]
    )


def _method(state, p, job, i, f):
    route = route_for(p, job, i, state)
    label = module_jobs.key(route)
    if route.mode != "proxy" and label not in state["resolved"]:
        return False
    if label in state["limits"] and f.get("sanity") != state["limits"][label]:
        return False
    if not _same(f.get("navigation"), state["navigation"].get(label)):
        return False
    extra = {k: f[k] for k in ("switch_on", "attempt", "replay", "verify_failure") if k in f}
    if not _same(extra, module_jobs.instructions(state, route, p)):
        return False
    if route.mode == "proxy" or module_jobs.receipt(state, route, p):
        return f.get("method") == "auto_deploy" and "copilot" not in f
    item = state["copilots"].get(module_jobs.key(route))
    return (
        item is not None
        and f.get("method") == "copilot"
        and _same(f.get("copilot"), item[0])
        and (
            f.get("previous") == "empty"
            or route.mode == "replace"
            and f.get("previous") == "existing"
        )
    )


def check(state, p, target, f):
    if f.get("kind") in module_access.KINDS:
        return module_access.check(state, p, target, f)
    if not state["jobs"] or not state["templates"] or f.get("templates") != state["digest"]:
        return False
    job = state["jobs"][0]
    kind = f.get("kind")
    progress = f.get("progress")
    if (
        kind not in p.module_actions
        or f.get("name") != job["name"]
        or f.get("code") != job["code"]
        or not _same(f.get("current"), job["current"])
        or not _same(job, f.get("job"))
        or not _int(f.get("trust"), 0, 200)
        or not valid_progress(progress, job, state["progress"].get(job["module"]))
    ):
        return False
    if kind == "mission":
        i = f.get("mission")
        return (
            _int(i, 1, job["missions"])
            and routes(p, job, state).get(i) == f.get("stage")
            and bool(f.get("stage"))
            and progress[i - 1][0] < progress[i - 1][1]
            and target == title(job, kind, i, f["stage"])
            and _method(state, p, job, i, f)
            and f.get("difficulty") == "normal"
            and f.get("squad") == job["name"]
            and f.get("cost") == 0
        )
    if "copilot" in f or "method" in f:
        return False
    stock = f.get("stock")
    cost = job["costs"]
    return (
        kind == ("unlock" if job["to"] == 1 else "upgrade")
        and target == title(job, kind)
        and f["trust"] >= job["trust"]
        and all(a == b for a, b in progress)
        and _same(f.get("paid"), cost)
        and f["cost"] == cost["4001"]
        and isinstance(stock, dict)
        and stock.keys() == cost.keys()
        and all(_int(stock[k], v) for k, v in cost.items())
        and stock["4001"] - cost["4001"] >= state["reserve"]
        and (BLOCK not in cost or stock[BLOCK] - cost[BLOCK] >= p.module_block_reserve)
    )


def authorize(account, data, db, target, f):
    try:
        state = prepare(account, data, db=db, recovery=f.get("recovery") is True)
        if check(state, account.autopilot.daily, target, f):
            return
    except (ValueError, KeyError, TypeError, OSError, IndexError) as exc:
        raise SafetyViolationError("模组档案或计划已变更。") from exc
    raise SafetyViolationError("模组型号、等级、任务、授权关卡或材料与本号计划不符。")


def problem(f, e):
    if e.get("failure"):
        return "failure"
    i = f["mission"] - 1
    if e["progress"][i] == f["progress"][i]:
        return "stalled"
    return None


def settled(target, f, e):
    if "live" in e or (f.get("copilot") or {}).get("plan", {}).get("live"):
        from core.automation.module_live import valid_report

        if not valid_report(f.get("copilot") or {}, e.get("live"), e.get("failure") == "rejected"):
            return False
    if "defeated_enemies" in e:
        meta = f.get("copilot") or {}
        total = meta.get("enemy_total")
        if not (
            meta.get("complex")
            and e.get("failure") == "defeat"
            and _int(total, 1, 999)
            and _int(e["defeated_enemies"], 0, total - 1)
        ):
            return False
    if f.get("kind") in module_access.KINDS:
        return module_access.settled(target, f, e)
    job, kind = f["job"], f["kind"]
    mission = kind == "mission"
    if (
        e.get("home") is not True
        or e.get("name") != job["name"]
        or e.get("code") != job["code"]
        or not _int(e.get("trust"), f["trust"], 200)
        or not _same(e.get("current"), job["current"] if mission else job["to"])
        or not valid_progress(e.get("progress"), job, f["progress"])
    ):
        return False
    if mission:
        info = module_conditions.index()["stages"].get(f["stage"])
        if (
            info
            and info.get("kind")
            and (
                not _same(f.get("navigation"), info)
                or not _same(info["cost"], f["sanity"])
                or e.get("stage_id") != info["id"]
            )
        ):
            return False
        if e.get("failure"):
            stage = module_conditions.index()["stages"].get(f["stage"])
            return (
                f.get("method") == "copilot"
                and f.get("verify_failure") is True
                and _same(e.get("stars"), 0)
                and target == title(job, kind, f["mission"], f["stage"])
                and e.get("stage") == f["stage"]
                and e.get("difficulty") == "normal"
                and e.get("recorded") is False
                and e.get("job_sha256") == f["copilot"]["sha256"]
                and e.get("progress") == f["progress"]
                and _int(e.get("after"), 0, 999)
                and (
                    (
                        e["failure"] == "defeat"
                        and stage is not None
                        and stage["cost"] == f["sanity"]
                        and e["after"] == f["before"] - f["sanity"] + stage["refund"]
                    )
                    or (e["failure"] == "rejected" and e["after"] == f["before"])
                )
            )
        return (
            target == title(job, kind, f["mission"], f["stage"])
            and (
                f.get("method") == "auto_deploy"
                or (f.get("method") == "copilot" and module_jobs.battle_receipt(f, e, job["name"]))
            )
            and e.get("stage") == f["stage"]
            and e.get("stars") == 3
            and e.get("difficulty") == "normal"
            and _int(e.get("after"), 0, 999)
            and e["after"] == f["before"] - f["sanity"]
        )
    return target == title(job, kind) and _same(
        e.get("stock"), {k: v - f["paid"][k] for k, v in f["stock"].items()}
    )


def record(u, f, e, manual):
    if f.get("method") == "copilot":
        meta = f["copilot"]
        u["module_support_runs"] += int(bool(meta.get("support")))
        u["module_generated_runs"] += int(bool(meta.get("generated")))
        u["module_complex_runs"] += int(bool(meta.get("complex")))
        u["module_optimized_runs"] += int(bool(meta.get("complex") and meta.get("variant")))
        u["module_replacements"] += len(meta.get("replacements", []))
    if f.get("kind") in module_access.KINDS:
        if manual or f["kind"] != "restore" or e.get("changed") is not False:
            module_access.record(u, f, e)
        return
    if f["kind"] == "mission":
        if not _int(f["sanity"], 1, 99) and not (
            _int(f["sanity"], 0, 0)
            and module_conditions.index()["stages"].get(f.get("stage"), {}).get("cost") == 0
        ):
            raise ValueError
        u["module_runs"] += 1
        if f.get("method") == "copilot":
            u["module_prts_runs"] += 1
        u["module_switches"] += int(bool(f.get("attempt")))
        reason = None if manual else problem(f, e)
        u["module_failures"] += int(reason == "failure")
        u["combat"]["spent"] += f["before"] - e["after"] if reason == "failure" else f["sanity"]
        if manual or (
            reason and reason not in f.get("switch_on", []) and not module_jobs.optimize(f, e)
        ):
            u["module_stalled"].append(title(f["job"], "mission", f["mission"], f["stage"]))
    elif f["kind"] in ("unlock", "upgrade") and _int(f["cost"], 1, 10000000):
        u["module_steps"] += 1
        u["module_lmd"] += f["cost"]
        u["module_blocks"] += f["paid"].get(BLOCK, 0)
    else:
        raise ValueError


def targets(p, u):
    runs = (
        max(0, p.module_mission_runs - u["module_runs"])
        if "mission" in p.module_actions or p.module_unlock_roles
        else 0
    )
    steps = (
        max(0, p.module_limit - u["module_steps"])
        if {"unlock", "upgrade"}.intersection(p.module_actions)
        else 0
    )
    if not runs and not steps and not (p.module_switch_form and p.module_restore_form):
        return []
    selection = []
    if runs and (p.module_unlock_roles or any(r.mode != "proxy" for r in p.module_routes)):
        cap = min(runs, max(0, p.module_prts_runs - u["module_prts_runs"]))
        selection.append(
            f"其中 PRTS 自动编队最多 {cap} 场，"
            + ("" if p.module_support else "不借助战、")
            + ("按培养缺口共用药剂额度" if p.growth_sanity and p.growth_auto_train and p.expiring_medicine
               else "不补理智")
        )
        if p.module_low_cost:
            selection.append(
                f"低配优先，偏好 {p.module_low_rarity} 星及以下，仍需满足任务与练度要求"
            )
        if p.module_substitute != "off":
            mode = "指定映射及同分支" if p.module_substitute == "similar" else "仅指定映射"
            selection.append(
                f"缺员替换 · {mode} · 每场最多 {p.module_substitute_limit} 人，技能效果可能不同"
            )
        if p.module_support:
            names = "、".join(p.module_support_names) or "作业中唯一缺失干员"
            selection.append(
                f"助战最多再尝试 {min(cap, max(0, p.module_support_limit - u['module_support_runs']))} 场 · {names} · 不保存代理"
            )
        if p.module_generate:
            team = min(p.module_generate_team, p.module_prts_team)
            selection.append(
                f"无可用作业时本地生成（实验性）· 最多 {team} 人，再试 {min(cap, max(0, p.module_generate_limit - u['module_generated_runs']))} 场，可能战败"
            )
        if p.module_wave_analysis:
            selection.append("按关卡资料估算路线与波次，实际出敌时刻受清场及阻挡影响")
        if p.module_live:
            note = f"本地复杂作业每 {p.module_live_interval} 毫秒采样歼敌、费用和生命值"
            if p.module_live_deploy or p.module_live_skill:
                note += (
                    f" · 击杀停滞 {p.module_live_stall} 秒可调整，每场最多 {p.module_live_limit} 次"
                    " · 仅用演练编队与格位，识别不明不追加指令"
                )
                if p.module_live_rescue:
                    note += f" · 确认生命下降后补救最多 {min(p.module_rescue_limit, p.module_live_limit)} 次，计入调整额度"
            elif not (p.module_mechanism or p.module_device_card or p.module_roadblock):
                note += " · 仅观察，不更改作业"
            selection.append(note)
            if p.module_mechanism or p.module_device_card or p.module_roadblock:
                from core.automation import module_field_policy
                selection.append(module_field_policy.scope(p))
            if p.module_tracking:
                track = f"移动轨迹连续 {p.module_track_frames} 帧确认，距防守点 {p.module_intercept_distance} 格内预警"
                if p.module_barless:
                    track += f" · 无血条运动阈值 {p.module_motion_threshold}"
                    track += "，可用于已授权的选位或拦截" if p.module_motion_actions else "，仅预警"
                if p.module_moving_camera:
                    if p.module_camera_calibration:
                        from core.automation import module_calibration

                        track += f" · 连续 {p.module_camera_frames} 帧校准，未定位时暂停下令"
                        track += " · " + module_calibration.describe(module_calibration.options(p))
                        track += " · 镜头移动后" + ("可部署" if p.module_pan_deploy else "不部署")
                        track += "、" + ("可检查释放技能" if p.module_pan_skill else "不释放技能")
                    else:
                        track += " · 跟随移动镜头，位置不明或偏移时暂停下令"
                if p.module_reposition:
                    track += f" · 允许在演练的 {p.module_shift_radius} 格范围内为未部署干员选位"
                if p.module_intercept:
                    track += f" · 提前拦截上限 {min(p.module_live_limit, p.module_intercept_limit)} 次，计入调整额度"
                selection.append(track)
        if p.module_special:
            selection.append("可为特殊机制关卡生成自有编队作业，避开禁用、预设和装置占用格")
        if p.module_complex:
            air = "可规划对空" if p.module_allow_air else "仅地面"
            selection.append(
                f"复杂作业 · {air} · 最多 {p.module_lane_limit} 条防线、{p.module_wave_limit} 波，拒绝无法覆盖的路线"
            )
        if p.module_optimize:
            retries = min(
                cap,
                max(0, p.module_optimize_limit - u["module_optimized_runs"]),
                max(0, p.module_generate_limit - u["module_generated_runs"]),
            )
            selection.append(
                f"战败优化今日还可尝试 {retries} 场，含在本地生成额度内。核实战败后仅用同关候选，歼敌不足一半优先加强防守，达到一半优先输出，缺少数据时按演练顺序"
            )
    cap = min(p.module_priority, p.growth_priority) if p.growth_auto_train else p.module_priority
    return [
        f"优先级至 P{cap} · 模组最高 {p.module_max_level} 级 · 今日还可解锁或升级 {steps} 步，最多再花 {max(0, p.module_lmd_limit - u['module_lmd'])} 龙门币",
        f"今日最多再作战 {runs} 场，单场 ≤ {p.sanity_cost_limit} 理智，保留 {p.sanity_reserve}",
        *selection,
    ]
