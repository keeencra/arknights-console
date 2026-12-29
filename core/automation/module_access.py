"""Exact mission grants and receipts for chapter, first-clear and profession actions."""

from core.automation import module_jobs
from core.services import module_conditions

KINDS = {"form", "restore", "chapter", "prerequisite", "story"}
ROLES = {"CASTER": "术师", "WARRIOR": "近卫", "MEDIC": "医疗"}


def desired(job):
    if job["operator"] == "char_002_amiya" and job["name"] == "阿米娅":
        entries = module_conditions.conditions(job["module"])
        return entries[0].get("profession", "CASTER") if entries else None
    return None


def title(f):
    job = f["job"]
    base = f"{job['name']} · {job['code']} · "
    if f["kind"] in ("form", "restore"):
        what = "切换" if f["kind"] == "form" else "恢复"
        return base + f"{what}职业 · {ROLES[f['from_role']]} → {ROLES[f['to_role']]}"
    if f["kind"] == "chapter":
        return base + "解锁常驻章节 · " + f["chapter"]
    if f.get("unlock_role") and f["stage"] == f["goal"]:
        return base + "解锁" + ROLES[f["unlock_role"]] + "职业 · " + f["stage"]
    return (
        base
        + ("跨章" if f.get("cross") else "")
        + (
            {"story": "通过前置剧情", "tutorial": "教学关", "fixed": "固定编队"}.get(
                f.get("node_type"), "通过前置剧情" if f["kind"] == "story" else "前置首通"
            )
        )
        + f" · {f['stage']} → {f['goal']}"
    )


def number(v, low=0, high=999):
    return type(v) is int and low <= v <= high


def allowed(p, u, target, f):
    kind = f["kind"]
    if (
        not p.module_training
        or not number(f.get("quantity"), 1, 1)
        or not number(f.get("cost"), 0, 1)
    ):
        return False
    if kind in ("form", "restore"):
        return (
            p.module_switch_form
            and (kind == "form" or p.module_restore_form)
            and not f["cost"]
            and f.get("from_role") in ROLES
            and f.get("to_role") in ROLES
            and f["from_role"] != f["to_role"]
            and target == title(f)
        )
    if (
        ("mission" not in p.module_actions and not f.get("unlock_role"))
        or u["module_runs"] >= p.module_mission_runs
        or (f.get("method") in ("copilot", "preset") or kind == "chapter" and f.get("needs_prts"))
        and u["module_prts_runs"] >= p.module_prts_runs
        or f.get("cross")
        and (not p.module_cross_chapter or u["module_cross"] >= p.module_cross_limit)
    ):
        return False
    if kind == "chapter":
        return (
            f["cost"] == 1
            and u["module_chapters"] < p.module_chapter_limit
            and number(f.get("before"), p.module_crystal_reserve + 1, 99)
            and f.get("category") in p.module_unlock_kinds
            and f["category"] in p.module_stage_kinds
            and f.get("currency") == "retro"
            and target == title(f)
        )
    if (
        not p.module_push
        or f["cost"]
        or not f.get("needs_prts")
        or u["module_pushes"] >= p.module_push_limit
    ):
        return False
    if kind == "story":
        return p.module_push_story and target == title(f)
    return (
        kind == "prerequisite"
        and number(f.get("before"))
        and number(f.get("sanity"), 0, p.sanity_cost_limit)
        and f["before"] - f["sanity"] >= p.sanity_reserve
        and (
            f["sanity"] > 0
            or p.module_allow_zero_cost
            or f.get("node_type") in ("tutorial", "fixed")
        )
        and target == title(f)
    )


def check(state, p, target, f, *, planning=False):
    from core.automation import module_policy as policy

    kind = f["kind"]
    job = f.get("job")
    if (
        not job
        or not state["templates"]
        or f.get("templates") != state["digest"]
        or target != title(f)
    ):
        return False
    if kind == "restore":
        original = state["restore"]
        return bool(
            original
            and p.module_restore_form
            and p.module_switch_form
            and policy._same(job, original["job"])
            and f.get("from_role") == original["to_role"]
            and f.get("to_role") == original["from_role"]
        )
    if not state["jobs"] or not policy._same(job, state["jobs"][0]):
        return False
    if kind == "form":
        return (
            p.module_switch_form
            and not state["restore"]
            and desired(job) == f.get("to_role")
            and f.get("return") is p.module_restore_form
            and f.get("from_role") in ROLES
        )
    i = f.get("mission")
    if f.get("unlock_role"):
        role = desired(job)
        route = module_jobs.role_route(job, p)
        if not (
            route
            and i == 0
            and f["unlock_role"] == role
            and f.get("goal") == route.stage
            and f.get("from_role") in ROLES
            and f["from_role"] != role
            and f.get("to_role") == role
            and f.get("return") is p.module_restore_form
            and f.get("needs_prts") is True
            and not state["restore"]
            and role not in state["unlocked_roles"]
        ):
            return False
        return _stage(state, p, f, route, planning=planning)
    if (
        job["current"]
        or not number(i, 1, job["missions"])
        or not policy.valid_progress(f.get("progress"), job, state["progress"].get(job["module"]))
        or f["progress"][i - 1][0] >= f["progress"][i - 1][1]
        or policy.routes(p, job, state).get(i) != f.get("goal")
    ):
        return False
    route = policy.route_for(p, job, i, state)
    key = module_jobs.key(route)
    if f.get("navigation") != state["navigation"].get(key) or f.get("needs_prts") is not (
        key in state["copilots"]
    ):
        return False
    if kind == "chapter":
        nav = module_conditions.navigation(route, p)
        return bool(
            nav
            and nav["kind"] in p.module_unlock_kinds
            and nav["kind"] == f.get("category")
            and nav["title"] == f.get("chapter")
            and nav["title"] not in state["opened"]
            and f.get("stage_id") == nav["id"]
        )
    return _stage(state, p, f, route, planning=planning)


def _stage(state, p, f, route, *, planning=False):
    from core.automation import module_policy as policy

    key = module_jobs.key(route)
    kind = f["kind"]
    data = module_conditions.index()
    code = f.get("stage")
    final = bool(f.get("unlock_role") and code == route.stage)
    path = module_conditions.path(route.stage, p)
    cross = code in data["cross_paths"].get(route.stage, [])
    if (
        route.mode == "proxy"
        or not p.module_push
        or (not final and code not in path)
        or code in state["cleared"]
        or f.get("cross") is not cross
        or not isinstance(f.get("locked_chain"), list)
    ):
        return False
    chain = f["locked_chain"]
    info = data["prerequisite_stages"][code]
    if (
        (chain != [] if final else not chain or chain[0] != route.stage)
        or len(chain) > len(path) + 1
        or any(
            a not in data["prerequisite_stages"]
            or (
                b not in module_conditions.parents(a, p)
                and not (
                    p.module_cross_chapter
                    and (
                        b == data["prerequisite_stages"][a].get("gate")
                        or b in data["prerequisite_stages"][a].get("archive_gates", [])
                    )
                )
            )
            for a, b in zip(chain, chain[1:] + [code])
        )
        or info["id"] != f.get("stage_id")
        or info["type"] != f.get("node_type")
        or (info["advanced"] and not p.module_allow_ex)
        or (
            info["kind"] != "main"
            and info["kind"] not in p.module_stage_kinds
            and not (info["kind"] == "special" and f.get("unlock_role") == "WARRIOR")
        )
    ):
        return False
    if kind == "story":
        return info["type"] == "story" and p.module_push_story and not f.get("method")
    selected = state["push_jobs"].get((key, code))
    if (
        kind != "prerequisite"
        or f.get("sanity") != info["cost"]
        or f.get("first") is not True
        or f.get("difficulty") != "normal"
    ):
        return False
    if info["type"] in ("tutorial", "fixed"):
        if not (p.module_tutorial if info["type"] == "tutorial" else p.module_fixed):
            return False
        if not selected:
            scripted = final and code == "14-22" and f.get("unlock_role") == "MEDIC"
            return bool(
                "copilot" not in f
                and (
                    scripted
                    and f.get("method") == "scripted"
                    or info["type"] == "tutorial"
                    and f.get("method") == "guided"
                )
            )
        return f.get("method") == "preset" and policy._same(f.get("copilot"), selected[0])
    if code in ("JT8-2", "14-21") and (
        not f.get("unlock_role")
        or not selected
        or not any(n == "阿米娅" for n, _ in selected[0]["team"])
        or selected[0].get("source_role") != f["from_role"]
    ):
        return False
    return bool(
        kind == "prerequisite"
        and info["type"] == "battle"
        and selected
        and f.get("sanity") == info["cost"]
        and f.get("method") == "copilot"
        and f.get("difficulty") == "normal"
        # The proxy slot is inspected during formation, after the shortage
        # check. Only a real battle submission must already have that proof.
        and (planning or f.get("previous") == "empty")
        and (planning or f.get("verify_failure") is (True if selected[0].get("complex") else None))
        and f.get("first") is True
        and policy._same(f.get("copilot"), selected[0])
    )


def settled(target, f, e):
    if target != title(f) or e.get("home") is not True or e.get("kind") != f["kind"]:
        return False
    if f["kind"] in ("form", "restore"):
        return (
            e.get("role") == f["to_role"]
            and e["role"] in ROLES
            and e.get("operator") == f["job"]["operator"] == "char_002_amiya"
        )
    if e.get("stage_id") != f["stage_id"]:
        return False
    if f["kind"] == "chapter":
        return (
            e.get("chapter") == f["chapter"]
            and e.get("opened") is True
            and number(e.get("after"))
            and e["after"] == f["before"] - 1
        )
    if e.get("stage") != f["stage"]:
        return False
    if e.get("failure"):
        info = module_conditions.index()["prerequisite_stages"].get(f["stage"])
        return bool(
            f["kind"] == "prerequisite"
            and f.get("node_type") == "battle"
            and not f.get("unlock_role")
            and f.get("method") == "copilot"
            and f.get("verify_failure") is True
            and f["copilot"].get("complex") is True
            and info
            and info["id"] == f["stage_id"]
            and e.get("difficulty") == "normal"
            and e.get("recorded") is False
            and not e.get("cleared")
            and not e.get("unlocked")
            and e.get("job_sha256") == f["copilot"]["sha256"]
            and number(e.get("stars"), 0, 0)
            and number(e.get("after"))
            and info["cost"] == f["sanity"]
            and (
                (
                    e["failure"] == "defeat"
                    and e["after"] == f["before"] - f["sanity"] + info["refund"]
                )
                or (e["failure"] == "rejected" and e["after"] == f["before"])
            )
        )
    if f["kind"] == "story":
        return e.get("read") is True
    if f.get("unlock_role") and f["stage"] == f["goal"]:
        if (
            e.get("unlocked") is not True
            or e.get("role") not in (f["from_role"], f["to_role"])
            or e.get("unlock_role") != f["to_role"]
        ):
            return False
    elif e.get("unlocked"):
        return False
    if f.get("node_type") in ("tutorial", "fixed"):
        return bool(
            e.get("cleared") is True
            and e.get("difficulty") == "normal"
            and type(e.get("stars")) is int
            and e["stars"] in (0, 3)
            and number(e.get("after"))
            and e["after"] == f["before"] - f["sanity"]
            and not e.get("recorded")
            and not e.get("replaced")
            and (f["method"] != "preset" or e.get("job_sha256") == f["copilot"]["sha256"])
        )
    return (
        e.get("difficulty") == "normal"
        and number(e.get("stars"), 3, 3)
        and number(e.get("after"))
        and e["after"] == f["before"] - f["sanity"]
        and module_jobs.battle_receipt(f, e, f["copilot"]["team"][0][0])
    )


def record(u, f, e):
    kind = f["kind"]
    if f.get("cross"):
        u["module_cross"] += 1
    if kind in ("form", "restore"):
        u["module_forms"] += 1
    elif kind == "chapter":
        u["module_chapters"] += 1
        u["module_crystals"] += 1
    elif kind == "story":
        u["module_stories"] += 1
    elif kind == "prerequisite":
        u["module_pushes"] += 1
        u["module_runs"] += 1
        u["module_prts_runs"] += int(f.get("method") in ("copilot", "preset"))
        u["module_tutorials"] += int(f.get("node_type") == "tutorial")
        u["module_fixed"] += int(f.get("node_type") == "fixed")
        if e.get("unlocked"):
            u["module_role_unlocks"] += 1
            u["module_forms"] += int(e["role"] == f["to_role"])
        u["module_failures"] += int(bool(e.get("failure")))
        u["combat"]["spent"] += f["before"] - e["after"] if e.get("failure") else f["sanity"]


def _route_preview(state, p, route, *, promotion=False):
    lines = []
    data = module_conditions.index()
    key = module_jobs.key(route)
    codes = module_conditions.path(route.stage, p)
    if promotion:
        codes.append(route.stage)
    missing = []
    for code in codes:
        if code in state["cleared"]:
            continue
        node = data["prerequisite_stages"][code]
        choice = state["push_jobs"].get((key, code))
        if choice:
            note = (
                (
                    "固定编队 · "
                    if node["type"] == "fixed"
                    else "教学 · "
                    if node["type"] == "tutorial"
                    else ""
                )
                + f"{node['cost']} 理智"
                + ("\n\n" if choice[0].get("complex") else " · ")
                + module_jobs._label(choice[0])
            )
            if details := state.get("forecasts", {}).get(code):
                note = details + " · " + note
            for backup in state.get("push_alternatives", {}).get((key, code), []):
                note += "\n\n战败优化候选 · " + module_jobs._label(backup)
        elif node["type"] == "story" and p.module_push_story:
            note = "允许跳过剧情"
        elif node["type"] == "tutorial" and p.module_tutorial:
            note = f"教学引导 · 至多 {p.module_tutorial_steps} 步"
        elif promotion and code == "14-22":
            note = "固定编队 · 0 理智 · 核实医疗升变演出"
        else:
            missing.append(code)
            continue
        label = "跨章" if code in data["cross_paths"].get(route.stage, []) else ""
        head = "职业锁定时才检查" if promotion else f"{route.stage} 锁定时才检查"
        lines.append(f"{head}{label}前置 {code} · {note}")
    if missing:
        lines.append(f"{route.stage} 未授权或无合适作业，遇到以下关卡暂停 · " + "、".join(missing))
    return lines


def describe(state, p):
    lines = []
    if original := state["restore"]:
        lines.append(f"上轮已切换职业，先核对并恢复阿米娅原职业 · {ROLES[original['from_role']]}")
    for job in state["jobs"]:
        if p.module_switch_form and (role := desired(job)):
            if (route := module_jobs.role_route(job, p)) and role not in state["unlocked_roles"]:
                gates = module_conditions.index()["form_stages"][role]
                lines.append(
                    f"阿米娅 · 若{ROLES[role]}职业锁定，按顺序核实 {' → '.join(gates)}，需本号精二阿米娅，战后回查升变"
                )
                lines.extend(_route_preview(state, p, route, promotion=True))
            lines.append(
                f"阿米娅 · 仅切换已解锁的{ROLES[role]}职业 · "
                + ("完成后恢复原职业" if p.module_restore_form else "保留目标职业")
            )
        if job["current"] or "mission" not in p.module_actions:
            continue
        for r in p.module_routes:
            if r.module != job["module"]:
                continue
            route = module_jobs.effective(state, r)
            key = module_jobs.key(route)
            info = state["navigation"].get(key)
            if info and info["kind"] in p.module_unlock_kinds:
                lines.append(
                    f"若未开放，解锁「{info['title']}」消耗 1 事相结晶 · 每日最多 {p.module_chapter_limit} 章，至少保留 {p.module_crystal_reserve} 个"
                )
            if route.mode != "proxy" and p.module_push:
                lines.extend(_route_preview(state, p, route))
    if p.module_push and lines and not state["restore"]:
        lines.append(
            f"前置首通每日最多 {p.module_push_limit} 场，计入模组总场次，使用作业时另计 PRTS 场次，不覆盖已有代理"
        )
        if p.module_cross_chapter:
            lines.append(f"跨章节前置每日最多 {p.module_cross_limit} 次，含剧情")
    return list(dict.fromkeys(lines))
