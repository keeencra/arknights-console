"""Plan a finite, owned Copilot squad against the verified routes of one stage."""

import math
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from core.automation import module_generate, module_jobs
from core.services import module_conditions as conditions
from core.services.combat_stats import operators

# Limit anti-air assignments to branches that can normally hit flying enemies.
_ANTI_AIR = {
    "SNIPER": {"fastshot", "longrange"},
    "CASTER": {"corecaster", "splashcaster", "chain", "funnel"},
    "SUPPORT": {"slower"},
}
_FORMS = {
    "char_002_amiya": ("CASTER", "RANGED"),
    "char_1001_amiya2": ("WARRIOR", "MELEE"),
    "char_1037_amiya3": ("MEDIC", "RANGED"),
}
_MODES = ("balanced", "defense", "rush")
_LABELS = {
    "balanced": "按出敌先后布防，兼顾费用和火力",
    "defense": "收紧防线，优先阻挡与治疗",
    "rush": "前移拦截，优先部署低费输出",
}


@dataclass
class _Operator:
    unit: dict
    role: str
    position: str
    score: tuple
    cost: int
    block: int
    air: bool
    manual: bool
    ranges: tuple


@dataclass
class _Post:
    operator: _Operator
    point: tuple
    facing: str
    lanes: frozenset
    essential: bool = False
    barriers: tuple = ()
    assists: tuple = ()


@lru_cache(maxsize=256)
def _rotations(offsets):
    result = {}
    for direction in ("Right", "Down", "Left", "Up"):
        result[direction] = offsets
        offsets = tuple((-dy, dx) for dx, dy in offsets)
    return result


def _team(route, target, box, p, rule, maximum):
    result = {}
    stats = operators()
    for name, op in module_generate._candidates(route, target, box, p, rule).items():
        own = box[name]
        cid = own.get("id") or own.get("charId")
        active = rule.get("form", cid) if name == target else cid
        if cid == "char_002_amiya":
            if _FORMS.get(active) != (op.role, op.position):
                continue
            if own.get("currentTmpl", active) != active and not rule.get("switch_form"):
                continue
        elif active != cid:
            continue
        # The mission index omits alternate forms. Never inherit the base
        # caster branch when a guard or medic is going to be deployed.
        branch = conditions.index()["operators"].get(active, {}).get("branch")
        detail = stats.get(active)
        elite = own["elite"]
        if not detail or elite >= len(detail["costs"]):
            continue
        cost = detail["costs"][elite]
        if type(cost) is not int or not 0 <= cost <= maximum:
            continue
        block = detail["blocks"][elite] if op.blocker and branch != "librator" else 0
        ranges = tuple(tuple(point) for point in detail["ranges"][elite])
        skill = op.unit["skill"]
        if skill > len(detail["skills"]) or not ranges:
            continue
        result[name] = _Operator(
            op.unit,
            op.role,
            op.position,
            op.score,
            cost,
            block,
            op.position == "RANGED" and branch in _ANTI_AIR.get(op.role, ()),
            detail["skills"][skill - 1] == "manual",
            ranges,
        )
    return result


def _cover(paths, choices, limit, interchangeable=None):
    """Bounded exact set cover. Try a shared lane before committing a second operator."""
    # Each choice is (route set, tile, operator or None, payload, preference).
    by_lane = defaultdict(list)
    for choice in choices:
        for lane in choice[0]:
            by_lane[lane].append(choice)
    work = 0

    def fit(need, remaining, points, names):
        nonlocal work
        if not need:
            return []
        if remaining == 0:
            return None
        lane = min(need, key=lambda r: (len(by_lane[r]), r))
        work += len(by_lane[lane])
        if work > 100000:
            raise ValueError("路线组合超过规划上限。")
        candidates = sorted(
            (c for c in by_lane[lane] if c[1] not in points and c[2] not in names),
            key=lambda c: (-len(c[0] & need), c[4]),
        )
        tried = set()
        for choice in candidates:
            mask, point, name, _, _ = choice
            if interchangeable:
                # Renaming two interchangeable shooters cannot uncover new
                # routes. Bound repeated searches for large operator lists.
                signature = (point, interchangeable[name], mask & need)
                if signature in tried:
                    continue
                tried.add(signature)
            if remaining == 1 and not need <= mask:
                continue
            rest = fit(
                need - mask, remaining - 1, points | {point}, names | {name} if name else names
            )
            if rest is not None:
                return [choice, *rest]
        return None

    for size in range(limit + 1):
        solution = fit(paths, size, set(), set())
        if solution is not None:
            return solution
    raise ValueError("现有编队无法在允许的防线数内覆盖全部路线。")


class _Layout:
    def __init__(self, data, team, target, mode, limit, variant):
        self.team, self.target, self.mode = team, target, mode
        self.limit = limit
        self.posts = []
        self.used = set()
        self.routes = {r["id"]: r for r in data["routes"]}
        self.air = {i for i, r in self.routes.items() if r["air"]}
        self.tiles = {
            "MELEE": sorted(map(tuple, data["ground"])),
            "RANGED": sorted(map(tuple, data["ranged"])),
        }
        self.fire = self.air.copy()
        if data.get("special"):
            # A path may cross hazards or unbuildable cells all the way into
            # the objective. Require actual ranged coverage on such lanes.
            ground = set(self.tiles["MELEE"])
            self.fire.update(
                i
                for i, route in self.routes.items()
                if ground.isdisjoint(map(tuple, route["path"]))
            )
        self.cells = defaultdict(set)
        self.distance = {}
        self.arrivals = {}
        for i, r in self.routes.items():
            # A waiting enemy may pass the same cell twice. Measure distance
            # to the exit at its last visit, not at its initial spawn.
            for distance, point in enumerate(reversed(r["path"])):
                xy = tuple(point)
                if distance or not data.get("special"):
                    # An attack only on the blue box arrives too late.
                    self.cells[xy].add(i)
                self.distance.setdefault((i, xy), distance)
            waits = defaultdict(float)
            for index, seconds in r.get("waits", ()):
                waits[index] += seconds
            first = r["first"]
            for j, point in enumerate(r["path"]):
                self.arrivals.setdefault((i, tuple(point)), first)
                first += waits[j]
        self.ideal = 3 if variant == 3 else {"balanced": 2, "defense": 1, "rush": 4}[mode]
        self.initial = data["initial_dp"]
        self.budget = math.inf if data["dp_rate"] > 0 else self.initial
        self.spots = {}
        self.support_cells = set()

    def pressure(self, lanes):
        return sum(self.routes[i]["count"] for i in lanes)

    def deadline(self, post):
        return min(self.arrivals.get((i, post.point), self.routes[i]["first"]) for i in post.lanes)

    def place(self, name, point, direction, lanes, essential=False):
        operator = self.team.pop(name)
        self.budget -= operator.cost
        if len(self.posts) >= self.limit or self.budget < 0 or point in self.used:
            raise ValueError
        self.posts.append(_Post(operator, point, direction, frozenset(lanes), essential))
        self.used.add(point)

    def ground(self, lane_limit, first_required):
        ground = self.routes.keys() - self.fire
        choices = []
        for point in self.tiles["MELEE"]:
            lanes = ground & self.cells.get(point, set())
            if lanes:
                penalty = sum(
                    self.routes[i]["count"] * abs(self.distance[i, point] - self.ideal)
                    for i in lanes
                )
                choices.append((lanes, point, None, None, (penalty, point)))
        anchors = _cover(ground, choices, min(lane_limit, self.limit))
        anchors.sort(
            key=lambda c: (min(self.arrivals[i, c[1]] for i in c[0]), -self.pressure(c[0]), c[1])
        )

        def ranking(name):
            op = self.team[name]
            defense = self.mode == "defense"
            return (
                name != self.target,
                op.score[0],
                not defense and op.cost > self.initial,
                -op.block if defense else op.cost,
                op.score,
            )

        for lanes, point, *_ in anchors:
            eligible = [n for n, op in self.team.items() if op.block > 0]
            # On a split opening the target can hold the second lane. Use
            # an affordable blocker first if the normal choice would wait.
            if not first_required and len(anchors) > 1 and not self.posts:
                eligible = [n for n in eligible if self.team[n].cost <= self.initial] or eligible
            name = min(eligible, key=ranking)
            op = self.team[name]

            def reach(direction, op=op, point=point, lanes=lanes):
                return sum(
                    self.pressure(self.cells.get((point[0] + dx, point[1] + dy), set()) & lanes)
                    for dx, dy in _rotations(op.ranges)[direction]
                )

            # Prefer facing approaching enemies in case of a symmetric lane.
            flow = defaultdict(int)
            for i in sorted(lanes):
                path = self.routes[i]["path"]
                j = len(path) - 1 - path[::-1].index(list(point))
                if j:
                    vector = tuple(path[j - 1][k] - point[k] for k in (0, 1))
                    flow[vector] += self.routes[i]["count"]
            options = {"Right": (1, 0), "Down": (0, 1), "Left": (-1, 0), "Up": (0, -1)}
            facing = max(options, key=lambda d: (flow[options[d]], reach(d)))
            self.place(name, point, facing, lanes, True)

    def coverage(self, op):
        key = (op.position, op.ranges)
        if key not in self.spots:
            values = []
            for point in self.tiles[op.position]:
                x, y = point
                for facing, offsets in _rotations(op.ranges).items():
                    cells = {(x + dx, y + dy) for dx, dy in offsets}
                    mask = set()
                    pressure = 0
                    for xy in cells:
                        if xy in self.cells:
                            mask.update(self.cells[xy])
                            pressure += self.pressure(self.cells[xy])
                    values.append((point, facing, cells, mask, pressure))
            self.spots[key] = values
        return self.spots[key]

    def aerial(self, lane_limit):
        if not self.fire:
            return
        spare = min(lane_limit, self.limit) - len(self.posts)
        if spare < 1:
            raise ValueError
        choices = []
        # Operators with identical ranges can substitute for each other. A
        # solution with k available slots never needs a (k+1)th such unit.
        by_range = defaultdict(int)
        groups = {}
        order = sorted(
            self.team,
            key=lambda n: (
                n != self.target,
                self.team[n].score[0],
                self.team[n].cost,
                self.team[n].score,
            ),
        )
        for name in order:
            op = self.team[name]
            if not op.air and not (
                self.fire - self.air and op.position == "RANGED" and op.role in ("CASTER", "SNIPER")
            ):
                continue
            group = (op.ranges, op.air)
            groups[name] = group
            if by_range[group] >= spare:
                continue
            by_range[group] += 1
            possible = self.fire if op.air else self.fire - self.air
            # Keep distinct tiles in case another lane needs the best spot.
            best = {}
            for point, facing, cells, mask, _ in self.coverage(op):
                lanes = frozenset(mask & possible)
                if not lanes or point in self.used:
                    continue
                pressure = sum(self.pressure(self.cells.get(xy, set()) & possible) for xy in cells)
                price = (name != self.target, op.score[0], -pressure, op.cost, op.score, point)
                if (point, lanes) not in best or price < best[point, lanes][-1]:
                    best[point, lanes] = (lanes, point, name, facing, price)
            used_masks = defaultdict(int)
            for row in sorted(best.values(), key=lambda item: item[-1]):
                if used_masks[row[0]] < spare:
                    choices.append(row)
                    used_masks[row[0]] += 1
        selected = _cover(self.fire, choices, spare, groups)
        for lanes, point, name, direction, _ in selected:
            self.place(name, point, direction, lanes, True)

    def share_fire(self):
        # Some waves spawn across more disjoint short approaches than there
        # are deployment slots. Only accept a substitute firing line where a
        # real, available damage dealer has range before the objective.
        for op in self.team.values():
            if op.position == "RANGED" and op.role in ("SNIPER", "CASTER"):
                for _, _, _, mask, _ in self.coverage(op):
                    self.fire.update(mask)

    def extra(self, name):
        op = self.team[name]
        heal = op.role == "MEDIC"
        best = None
        for point, facing, cells, mask, pressure in self.coverage(op):
            if point in self.used:
                continue
            covered = [post for post in self.posts if post.point in cells]
            if heal:
                lanes = set().union(*(post.lanes for post in covered))
                score = (
                    sum(post.essential for post in covered),
                    len(covered),
                    self.pressure(lanes),
                )
            else:
                lanes = mask if op.air else mask - self.air
                score = (
                    sum(post.operator.block > 0 for post in covered),
                    self.pressure(lanes),
                    pressure,
                )
            # If a facility has just one possible activation tile, assign
            # a spare melee operator there before allocating other backups.
            activation = (
                point in self.support_cells and op.position == "MELEE" and name != self.target
            )
            score = (activation, *score)
            if (lanes or activation) and (best is None or score > best[0]):
                best = score, point, facing, lanes
        if best is None:
            return False
        self.place(name, *best[1:])
        return True

    def complete(self):
        if self.target in self.team and not self.extra(self.target):
            raise ValueError
        phases = {
            "defense": ("heal", "attack", "block"),
            "balanced": ("attack", "heal", "block"),
            "rush": ("attack", "attack", "heal"),
        }
        for wanted in (*phases[self.mode], *("any" for _ in range(self.limit))):
            if len(self.posts) >= self.limit:
                break
            candidates = []
            for name, op in self.team.items():
                if op.cost > self.budget:
                    continue
                group = "heal" if op.role == "MEDIC" else "block" if op.block else "attack"
                if group == "attack" and op.role not in ("SNIPER", "CASTER"):
                    continue
                if wanted == "any" and group == "heal" or wanted not in ("any", group):
                    continue
                candidates.append(name)
            candidates.sort(
                key=lambda name: (
                    self.team[name].score[0],
                    self.team[name].cost if self.mode == "rush" else 0,
                    self.team[name].score,
                )
            )
            placed = any(self.extra(name) for name in candidates)
            if wanted == "any" and not placed:
                break


def _reach(op, point, facing):
    return {(point[0] + x, point[1] + y) for x, y in _rotations(op.ranges)[facing]}


def _demolition(layout, analysis, p):
    """Attack enemy barricades from normal posts. Never retreat a player or a device."""
    from core.automation.module_field_plan import barriers

    targets = barriers(analysis, p)
    limit = p.module_field_limit
    if not targets:
        return
    healing = [
        _reach(post.operator, post.point, post.facing)
        for post in layout.posts
        if post.operator.role == "MEDIC"
    ]
    remaining = set(targets)
    for target in targets:
        if not limit:
            break
        if target not in remaining:
            continue
        best = None
        for i, post in enumerate(layout.posts):
            op = post.operator
            if post.barriers or op.role not in {"CASTER", "SNIPER", "PIONEER", "WARRIOR", "TANK"}:
                continue
            # Default melee posts also block the lane. A replacement must keep
            # that exact blocking assignment and every planned healer's reach.
            for point, facing, cells, mask, pressure in layout.coverage(op):
                if target not in cells or (point in layout.used and point != post.point):
                    continue
                if any(post.point in h and point not in h for h in healing):
                    continue
                if op.block:
                    lanes = layout.cells.get(point, set()) - layout.air
                else:
                    lanes = mask if op.air else mask - layout.air
                if not lanes or (post.essential and not post.lanes <= lanes):
                    continue
                hits = tuple(t for t in targets if t in remaining and t in cells)[:limit]
                rank = (
                    -len(hits),
                    not post.lanes <= lanes,
                    point != post.point,
                    facing != post.facing,
                    -pressure,
                    i,
                    point,
                    facing,
                )
                if best is None or rank < best[0]:
                    best = rank, post, point, facing, frozenset(lanes), hits
        if best:
            _, post, point, facing, lanes, hits = best
            layout.used.remove(post.point)
            post.point, post.facing, post.lanes, post.barriers = point, facing, lanes, hits
            layout.used.add(point)
            remaining.difference_update(hits)
            limit -= len(hits)


def _assist(layout, analysis, p):
    """Link an existing defender to an adjacent or attackable mechanism."""
    from core.automation.module_field_plan import _ASSIST, objectives

    slots = p.module_field_limit - sum(len(m.barriers) for m in layout.posts)
    points = objectives(analysis, p)
    if not points or slots <= 0:
        return
    codes = {tuple(v["at"]): v["id"] for v in analysis["special"]["devices"] if v["id"] in _ASSIST}
    healers = [
        _reach(m.operator, m.point, m.facing) for m in layout.posts if m.operator.role == "MEDIC"
    ]
    for target in points:
        if not slots:
            break
        code = codes[target]
        mode = _ASSIST[code][0]
        best = None
        for i, post in enumerate(layout.posts):
            op = post.operator
            if (mode == "attack" or code == "trap_122_stmpq") and op.role not in {
                "CASTER",
                "SNIPER",
                "PIONEER",
                "WARRIOR",
                "TANK",
            }:
                continue
            for xy, facing, cells, mask, pressure in layout.coverage(op):
                if mode == "attack":
                    if target not in cells:
                        continue
                elif (
                    mode != "cross" or sum(abs(a - b) for a, b in zip(xy, target, strict=True)) != 1
                ):
                    continue
                same = xy == post.point and facing == post.facing
                lanes = post.lanes
                if not same:
                    if (
                        op.role == "MEDIC"
                        or post.assists
                        or post.barriers
                        or (xy != post.point and xy in layout.used)
                    ):
                        continue
                    if any(post.point in area and xy not in area for area in healers):
                        continue
                    lanes = (
                        layout.cells.get(xy, set()) - layout.air
                        if op.block
                        else (mask if op.air else mask - layout.air)
                    )
                    # Only a supporting post may trade redundant coverage for an
                    # adjacent activation tile. Never lose a required lane.
                    if not post.lanes <= lanes and (
                        post.essential
                        or op.unit["name"] == layout.target
                        or mode != "cross"
                        or not post.lanes
                        <= set(lanes).union(*(p.lanes for p in layout.posts if p.essential))
                    ):
                        continue
                rank = (not same, xy != post.point, -pressure, i, xy, facing)
                if not best or rank < best[0]:
                    best = rank, post, xy, facing, frozenset(lanes)
        if best:
            _, post, xy, facing, lanes = best
            layout.used.remove(post.point)
            post.point, post.facing, post.lanes = xy, facing, lanes
            layout.used.add(xy)
            post.assists += (target,)
            slots -= 1


def _coverage(layout, post, point, facing):
    """Only attackable lane cells can justify changing an order."""
    op = post.operator
    if op.role == "MEDIC":
        return []
    if op.block:
        return [list(point)] if layout.cells.get(point, set()) - layout.air else []
    return [
        list(xy)
        for xy in sorted(_reach(op, point, facing))
        if layout.cells.get(xy) and (op.air or layout.cells[xy] - layout.air)
    ]


def _alternatives(layout, post, radius, healers):
    op = post.operator
    if op.role == "MEDIC" or post.assists:
        return []
    best = {}
    for point, facing, cells, mask, pressure in layout.coverage(op):
        if not cells.issuperset(post.barriers):
            continue
        distance = abs(point[0] - post.point[0]) + abs(point[1] - post.point[1])
        # Preserve an existing medic's reach even when that medic deploys later.
        if (
            point in layout.used
            or distance > radius
            or any(post.point in reach and point not in reach for reach in healers)
        ):
            continue
        if op.block:
            lanes = layout.cells.get(point, set()) - layout.air
        else:
            lanes = mask if op.air else mask - layout.air
        if not lanes or not post.lanes <= lanes:
            continue
        # Prefer a facing which covers the incoming approach, then high traffic.
        upstream = sum(
            layout.routes[i]["count"]
            for xy in cells
            for i in layout.cells.get(xy, set()) & lanes
            if layout.distance[i, xy] > layout.distance.get((i, point), -1)
        )
        rank = (-upstream, -pressure, distance, point, facing)
        if point not in best or rank < best[point][0]:
            best[point] = (rank, point, facing, lanes)
    return sorted(best.values())


def _positions(layout, posts, p):
    """Seal alternate positions into the preview. No competing or occupied tiles."""
    healers = [
        _reach(m.operator, m.point, m.facing) for m in layout.posts if m.operator.role == "MEDIC"
    ]
    options = []
    for post, entry in zip(layout.posts, posts, strict=True):
        entry["air"] = post.operator.air
        entry["coverage"] = _coverage(layout, post, post.point, post.facing)
        if p.module_reposition:
            entry["alternatives"] = []
            choices = _alternatives(layout, post, p.module_shift_radius, healers)
            if choices:
                options.append((post, entry, choices))
    # Allocate one per pass. Positions with fewer choices claim their tiles first.
    options.sort(key=lambda item: (not item[0].essential, len(item[2])))
    reserved = set(layout.used)
    for _ in range(4):
        for post, entry, choices in options:
            for _, point, facing, lanes in choices:
                if point in reserved:
                    continue
                reserved.add(point)
                entry["alternatives"].append(
                    {
                        "location": list(point),
                        "direction": facing,
                        "lanes": sorted(lanes),
                        "coverage": _coverage(layout, post, point, facing),
                    }
                )
                break


def _gate(post, sections, lead):
    # Open manual skill use for the densest relevant group of enemies. MAA
    # checks skill readiness; never stall a later action waiting for SP.
    def density(section):
        return sum(
            spawn["count"] / (1 + (spawn["count"] - 1) * spawn["interval"])
            for spawn in section["spawns"]
            if spawn["route"] in post.lanes
        )

    peak = max(sections, key=density)
    at = min((s["at"] for s in peak["spawns"] if s["route"] in post.lanes), default=0)
    return max(0, peak["before"] - lead), at


def _schedule(layout, data, p, rule, variant):
    posts = layout.posts

    def order(post):
        op = post.operator
        return (
            bool(rule.get("first") and op.unit["name"] != layout.target),
            data.get("camera_order", {}).get(post.point, 0),
            not post.essential,
            layout.deadline(post) if post.essential else 0,
            op.cost if post.essential else 0,
        )

    posts.sort(key=order)
    actions, units, skills, dp = [], [], [], []
    seconds = spent = 0
    for post in posts:
        op = post.operator
        name = op.unit["name"]
        spent += op.cost
        if spent > data["initial_dp"]:
            seconds = math.ceil((spent - data["initial_dp"]) / data["dp_rate"])
        dp.append([name, op.cost, seconds])
    # Mandatory posts must never wait for a kill counter. Once they are down,
    # open skills before an optional, high-cost reinforcement could miss the
    # peak. If even the core team would be too late, allow use from placement.
    core = max(
        i
        for i, post in enumerate(posts)
        if post.essential or post.operator.unit["name"] == layout.target
    )
    gates = []
    for i, post in enumerate(posts):
        op = post.operator
        name = op.unit["name"]
        usage = 0
        if op.manual and p.module_skill_timing != "off":
            threshold = 0
            if p.module_skill_timing == "burst":
                threshold, at = _gate(
                    post,
                    data.get("sections") or data["waves"],
                    min(10, p.module_skill_lead + variant),
                )
                if dp[max(core, i)][2] >= at:
                    threshold = 0
                elif threshold:
                    before = next((n for n, row in enumerate(dp) if row[2] >= at), len(dp))
                    gates.append((threshold, before, name))
            skills.append([name, threshold])
            usage = int(threshold == 0)
        units.append({**op.unit, "skill_usage": usage})
        actions.append(
            {
                "type": "Deploy",
                "name": name,
                "location": list(post.point),
                "direction": post.facing,
                "costs": op.cost,
            }
        )
    # Preserve ascending kill gates even if spawn sections overlap. A trigger
    # must stay after its owner and after all indispensable deployments.
    previous = core + 1
    for n, (kills, before, name) in enumerate(sorted(gates)):
        previous = max(previous, before)
        actions.insert(
            previous + n, {"type": "SkillUsage", "name": name, "kills": kills, "skill_usage": 1}
        )
    actions.append({"type": "SkillDaemon"})
    return units, actions, skills, dp


def plan(route, target, box, p, rule, analysis, variant=0):
    """Rebuild a deterministic variant only from local, bound input data."""
    rule = rule or {}
    try:
        stage = conditions.index()["prerequisite_stages"].get(route.stage)
        special = None
        original = analysis
        if analysis.get("analysis_only") or "special" in analysis:
            from core.automation.module_special import prepare

            if not (
                p.module_special
                and p.module_complex
                and p.module_wave_analysis
                and p.module_generate
            ):
                return None
            analysis, special = prepare(analysis)
        if (
            type(variant) is not int
            or variant not in range(4)
            or not stage
            or stage["type"] != "battle"
            or route.mission == 0
            or analysis.get("stage", route.stage) != route.stage
            or analysis.get("stage_id", stage["id"]) != stage["id"]
            or route.mode == "proxy"
            or route.job_id
            or isinstance(box, module_jobs.Preset)
            or rule.get("unsupported")
            or rule.get("deploys", 1) > 1
            or rule.get("stage", route.stage) != route.stage
            or rule.get("stage_id", stage["id"]) != stage["id"]
            or not analysis["routes"]
            or not analysis["waves"]
            or len(analysis["waves"]) > p.module_wave_limit
            or any(r["air"] for r in analysis["routes"])
            and not p.module_allow_air
            or analysis["dp_rate"] < 0
        ):
            return None
        limit = min(
            p.module_prts_team,
            p.module_generate_team,
            analysis["deploy_limit"],
            rule.get("team", 12),
            rule.get("deployed", 12),
        )
        cap = special["dp_cap"] if special else analysis["max_dp"]
        team = _team(route, target, box, p, rule, cap)
        if special:
            excluded = set(analysis["special"]["excluded"])
            for name in list(team):
                cid = box[name].get("id") or box[name].get("charId")
                if cid in excluded or (name == target and rule.get("form") in excluded):
                    del team[name]
        if target is not None and target not in team:
            return None
        mode = _MODES[(_MODES.index(p.module_deploy) + variant) % 3]
        layout = _Layout(analysis, team.copy(), target, mode, limit, variant)
        try:
            layout.ground(p.module_lane_limit, rule.get("first", False))
            layout.aerial(p.module_lane_limit)
        except ValueError:
            if not special:
                return None
            layout = _Layout(analysis, team, target, mode, limit, variant)
            layout.share_fire()
            layout.ground(p.module_lane_limit, rule.get("first", False))
            layout.aerial(p.module_lane_limit)
        if special:
            special["fire_only"] = len(layout.fire - layout.air)
        lanes = len(layout.posts)
        if special and p.module_mechanism and p.module_live:
            from core.automation.module_field_plan import objectives

            targets = objectives(original, p)
            adjacent = {
                tuple(d["at"])
                for d in original["special"].get("devices", [])
                if d["id"] == "trap_038_dsbell"
            }
            for x, y in targets[: p.module_field_limit]:
                if (x, y) in adjacent:
                    neighbours = {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}
                    available = neighbours.intersection(layout.tiles["MELEE"])
                    if len(available) == 1 and not neighbours & layout.used:
                        layout.support_cells.update(available)
        layout.complete()
        if (
            special
            and (p.module_roadblock or p.module_mechanism)
            and p.module_live
            and (not p.module_field_stages or route.stage in p.module_field_stages)
        ):
            if p.module_roadblock:
                _demolition(layout, original, p)
            if p.module_mechanism:
                _assist(layout, original, p)
        units, actions, skills, dp = _schedule(layout, analysis, p, rule, variant)
        info = conditions.index()["operators"]
        for key in ("role", "position", "rarity"):
            if key not in rule:
                continue
            remaining = rule[key].copy()
            for unit in units:
                if unit["name"] == target:
                    continue
                own = box[unit["name"]]
                category = info[own.get("id") or own.get("charId")][key]
                remaining[category] -= 1
                if remaining[category] < 0:
                    return None
        job = module_jobs.compile_job(
            {"stage_name": route.stage, "opers": units, "actions": actions},
            route,
            target,
            box,
            limit,
            None,
            rule,
        )
        details = {
            "deployment": mode,
            "skills": skills,
            "dp": dp,
            "lanes": lanes,
            "reason": "调整拦截距离与高压波次提前量" if variant == 3 else _LABELS[mode],
        }
        if special:
            details["special"] = special
            if any(post.assists for post in layout.posts):
                special["assists"] = [
                    [i, *xy] for i, post in enumerate(layout.posts) for xy in post.assists
                ]
            if any(post.barriers for post in layout.posts):
                special["barriers"] = [
                    [i, *target] for i, post in enumerate(layout.posts) for target in post.barriers
                ]
        if p.module_live:
            from core.automation.module_live import controls

            details["live"] = controls(p, layout, analysis, rule)
            if p.module_tracking:
                _positions(layout, details["live"]["posts"], p)
        return job, details
    except (KeyError, ValueError, IndexError, OverflowError, TypeError, ZeroDivisionError):
        return None
