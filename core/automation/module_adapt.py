"""Local formation matching for module PRTS jobs. No online roster or support lookup."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from operator import add, sub

from core.automation import module_jobs as jobs
from core.automation.copilot import _check_unit_fields, _unique_keys, validate_job
from core.planners.training import catalog
from core.services import module_conditions as conditions


@cache
def _operators():
    entries = catalog()["operators"]
    counts = Counter(spec["name"] for spec in entries.values())
    return {spec["name"]: cid for cid, spec in entries.items() if counts[spec["name"]] == 1}


def _cost(unit, p):
    if not p.module_low_cost:
        return (0, 0, 0)
    spec = catalog()["operators"].get(_operators().get(unit["name"]), {})
    rarity = spec.get("rarity", 7)
    req = unit.get("requirements", {})
    elite = max(0, unit.get("skill", 0) - 1, req.get("elite", 0))
    level = max(1, req.get("level", 1))
    skill = max(0, req.get("skill_level", 0), req.get("skillLevel", 0))
    mastery = max(
        0,
        skill - 7,
        req.get("skill_mastery", 0),
        req.get("skillMastery", 0),
        req.get("skill_usage_mastery", 0),
    )
    demand = 100 * max(elite, 2 if mastery else 0) + level + skill + 10 * mastery
    return (int(rarity > p.module_low_rarity), rarity, demand)


def rank(compiled, extra, p):
    """Prefer owned teams. Ignore rarity and training cost unless explicitly enabled."""
    team = compiled["opers"]
    costs = [_cost(unit, p) for unit in team]
    return (
        int(bool(extra["support"])),
        *(sum(column) for column in zip(*costs, strict=True)),
        len(extra["replacements"]),
        len(team),
    )


@dataclass(frozen=True)
class _Choice:
    unit: dict
    source: str = ""
    similar: bool = False
    support: dict | None = None


def _options(unit, box, p, target, manual, branches):
    """Original group members cost no substitutions, even for multi-member groups."""
    _check_unit_fields(unit)
    name = unit["name"]
    if name in box:
        yield _Choice(unit)
        return
    if name in getattr(box, "uncertain", ()):
        return
    cid = _operators().get(name)
    if not cid or name in (target, "阿米娅"):
        return
    info = conditions.index()["operators"]
    src = info.get(cid, {})
    spec = catalog()["operators"][cid]
    slots = len(spec["mastery"])
    skill = unit.get("skill", 0)
    if not src.get("role") or not src.get("position") or skill > slots:
        return

    mapped = manual.get(name, set())
    similar = branches.get(src.get("branch"), set())
    for dest in sorted(mapped | similar):
        if dest not in box or dest in (target, "阿米娅"):
            continue
        other = info.get(_operators().get(dest), {})
        if src["role"] == other.get("role") and src["position"] == other.get("position"):
            yield _Choice({**unit, "name": dest}, name, similar=dest not in mapped)

    if (
        p.module_support
        and (not p.module_support_names or name in p.module_support_names)
        and skill
        and len(spec["caps"]) == 3
    ):
        # Missing-member mode requests a name and skill, not a verified friend's
        # stats. Accept only minima implied by the availability of that skill slot.
        minimum = {
            "id": cid,
            "name": name,
            "elite": skill - 1,
            "level": 1,
            "potential": 1,
            "skill_level": 1,
            "skills": [0] * slots,
            "_slots": slots,
        }
        yield _Choice(unit, support=minimum)


def _minimum(rows, target, limit):
    """Min-cost matching via shortest augmenting paths. O(slots² × edges)."""
    held = {}
    for start in range(len(rows)):
        # An occupied owner can be moved: subtract its old cost and find a
        # replacement for its slot. Relax negative reverse edges with Bellman-Ford.
        dist = {start: (0,) * 6}
        previous = {}
        best = None
        for _ in range(start + 1):
            changed = False
            for i, distance in list(dist.items()):
                for owner, (cost, _) in rows[i].items():
                    step = tuple(map(add, distance, cost))
                    if owner not in held:
                        if best is None or step < best[0]:
                            best = (step, i, owner)
                        continue
                    j = held[owner]
                    step = tuple(map(sub, step, rows[j][owner][0]))
                    if j not in dist or step < dist[j]:
                        dist[j] = step
                        previous[j] = (i, owner)
                        changed = True
            if not changed:
                break
        if best is None:
            return None
        _, i, owner = best
        while True:
            held[owner] = i
            if i == start:
                break
            i, owner = previous[i]
    if target is not None and target not in held:
        return None
    selection = [rows[i][owner] for owner, i in sorted(held.items(), key=lambda pair: pair[1])]
    total = tuple(map(sum, zip(*(cost for cost, _ in selection), strict=True)))
    if total[1] <= limit:
        return total, [choice for _, choice in selection]
    return None


def _assign(rows, target, box, p):
    """All loans share one capacity-one owner. Try a fully owned team first."""
    owned, borrowed = [], []
    elite = {name for name, op in box.items() if op["elite"] == 2}
    for choices in rows:
        edges = {}
        for choice in choices:
            owner = None if choice.support else choice.unit["name"]
            cost = (
                int(owner != target),
                int(bool(choice.source)),
                int(choice.similar),
                *_cost(choice.unit, p),
            )
            if owner not in edges or cost < edges[owner][0]:
                edges[owner] = (cost, choice)
        loan = edges.pop(None, None)
        order = sorted(edges, key=lambda name: edges[name][0])
        # At most n-1 owners can be taken by other slots. The target, if
        # available, always sorts first. Keep E2 alternatives for support.
        names = order[: len(rows)]
        if p.module_support and target not in elite:
            names += [n for n in order if n in elite][: len(rows)]
        row = {name: edges[name] for name in names}
        owned.append(row)
        borrowed.append({**row, None: loan} if loan else row)

    if result := _minimum(owned, target, p.module_substitute_limit):
        return result[1]
    if elite and any(None in row for row in borrowed):
        # A module target is usually E2. Otherwise try each possible E2 slot,
        # so a lower rarity choice cannot accidentally block a valid support.
        if target in elite:
            if result := _minimum(borrowed, target, p.module_substitute_limit):
                return result[1]
        else:
            feasible = []
            for i, row in enumerate(borrowed):
                required = {n: edge for n, edge in row.items() if n in elite}
                if required:
                    fixed = [*borrowed[:i], required, *borrowed[i + 1 :]]
                    if result := _minimum(fixed, target, p.module_substitute_limit):
                        feasible.append(result)
            if feasible:
                return min(feasible, key=lambda pair: pair[0])[1]
    raise ValueError("没有符合目标、替换上限或助战条件的编队。")


def _select(job, route, target, box, p, rule):
    groups = [{"name": u["name"], "opers": [u]} for u in job.get("opers", [])] + job.get(
        "groups", []
    )
    if not 1 <= len(groups) <= min(p.module_prts_team, (rule or {}).get("team", 12)):
        raise ValueError("编队人数不符。")
    if sum(len(g["opers"]) for g in groups) > 1000:
        raise ValueError("作业候选干员超过 1000 项。")
    labels = [g["name"] for g in groups]
    if len(set(labels)) != len(groups) or any(g.keys() - {"name", "opers"} for g in groups):
        raise ValueError("作业编队组重复或无效。")

    # Search results can omit actions. Only full jobs will be allowed to execute.
    allowed = set(labels)
    if target is not None and job.get("actions"):
        allowed = set()
        for label in labels:
            try:
                conditions.verify(rule or {"deploys": 1}, {**job, "opers": groups}, label)
            except ValueError:
                continue
            allowed.add(label)
    manual, branches = defaultdict(set), defaultdict(set)
    if p.module_substitute != "off":
        for sub_rule in p.module_substitutions:
            manual[sub_rule.source].add(sub_rule.replacement)
    if p.module_substitute == "similar":
        info = conditions.index()["operators"]
        for name in box:
            if branch := info.get(_operators().get(name), {}).get("branch"):
                branches[branch].add(name)
    rows = []
    for group in groups:
        options = []
        for unit in group["opers"]:
            if unit["name"] == target and group["name"] not in allowed:
                continue
            for choice in _options(unit, box, p, target, manual, branches):
                roster = {unit["name"]: choice.support} if choice.support else box
                if jobs._usable(choice.unit, roster, target, route.skill, rule):
                    options.append(choice)
        if not options:
            raise ValueError("编队缺人或不满足作业要求。")
        rows.append(options)
    chosen = _assign(rows, target, box, p)
    extra = {
        "replacements": [[c.source, c.unit["name"]] for c in chosen if c.source],
        "support": next((c.unit["name"] for c in chosen if c.support), ""),
    }
    return labels, chosen, extra


def estimate(raw, route, target, box, p, rule=None):
    """Rank a search result by its possible formation, without approving its actions."""
    try:
        job = json.loads(raw, object_pairs_hook=_unique_keys) if isinstance(raw, str) else raw
        _, chosen, extra = _select(job, route, target, box, p, rule)
        return rank({"opers": [c.unit for c in chosen]}, extra, p)
    except (AttributeError, TypeError, KeyError, IndexError, RecursionError) as exc:
        raise ValueError("无效的 PRTS 编队。") from exc


def adapt(raw, route, target, box, p, maa_dir, rule=None):
    """Recompile under current policy and roster. Only the compiler resolves action names."""
    try:
        if isinstance(box, jobs.Preset) or (
            p.module_substitute == "off" and not p.module_support and not p.module_low_cost
        ):
            compiled = jobs.compile_job(raw, route, target, box, p.module_prts_team, maa_dir, rule)
            return compiled, {"replacements": [], "support": ""}
        job = json.loads(raw, object_pairs_hook=_unique_keys) if isinstance(raw, str) else raw
        validate_job(route.stage, jobs.encode(job), maa_dir)
        labels, chosen, extra = _select(job, route, target, box, p, rule)
        # Preserve the original action labels for the compiler, including Deploy,
        # Retreat, Skill and SkillUsage. Do not mutate the PRTS source used for replay.
        groups = [
            {"name": label, "opers": [c.unit]} for label, c in zip(labels, chosen, strict=True)
        ]
        roster = {**box, **{c.unit["name"]: c.support for c in chosen if c.support}}
        compiled = jobs.compile_job(
            {**job, "opers": [], "groups": groups},
            route,
            target,
            roster,
            p.module_prts_team,
            maa_dir,
            rule,
        )
        return compiled, extra
    except (AttributeError, TypeError, KeyError, IndexError, RecursionError) as exc:
        raise ValueError("无效的 PRTS 作业。") from exc
