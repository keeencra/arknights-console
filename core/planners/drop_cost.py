"""Expected sanity for joint material deficits. Estimates never update inventory."""

from dataclasses import dataclass

EPS = 1e-8


@dataclass(frozen=True)
class Route:
    stage: dict
    yields: dict[str, float]
    samples: dict[str, int]


def subtract(gaps, quantities):
    return {key: n - quantities.get(key, 0) for key, n in gaps.items() if n - quantities.get(key, 0) > EPS}


class Cover:
    """Minimize expected sanity under joint drop constraints.

    For the continuation after a real first run we allow fractional expected
    runs. The dual maximizes the value of the outstanding inventory, with one
    inequality per stage: value of its average bundle <= its sanity cost.
    The initial zero prices are feasible. A dictionary simplex keeps one
    column per missing item, even when there are hundreds of stages.
    """

    def __init__(self, routes):
        self.routes = routes
        self.unit = {}
        self._costs = {}
        self._groups = {}
        for r in routes:
            for key, qty in r.yields.items():
                price = r.stage["cost"] / qty
                self.unit[key] = min(price, self.unit.get(key, price))
        self._bundles = [
            {k: self.unit[k] * qty / r.stage["cost"] for k, qty in r.yields.items()}
            for r in routes if len(r.yields) > 1
        ]

    def _components(self, keys):
        """Only a useful shared drop couples two deficits in the linear program."""
        groups = {key: {key} for key in keys}
        for row in self._bundles:
            common = keys.intersection(row)
            if len(common) > 1 and sum(row[k] for k in sorted(common)) > 1 + EPS:
                joined = set().union(*(groups[k] for k in common))
                for k in joined:
                    groups[k] = joined
        return sorted({tuple(sorted(group)) for group in groups.values()})

    def cost(self, gaps):
        """Return None rather than price an unsupported material at zero."""
        if not gaps:
            return 0.0
        if any(k not in self.unit for k in gaps):
            return None
        keys = frozenset(gaps)
        if keys not in self._groups:
            self._groups[keys] = self._components(keys)
        total = 0.0
        for group in self._groups[keys]:
            if len(group) == 1:
                total += gaps[group[0]] * self.unit[group[0]]
                continue
            if len(group) > 18:
                return None
            key = tuple((k, gaps[k]) for k in group)
            if key not in self._costs:
                self._costs[key] = self._joint_cost(dict(key))
            if self._costs[key] is None:
                return None
            total += self._costs[key]
        return total

    def first_cost(self, gaps):
        """A purchase can avoid the entire last run, even with a high-yield drop."""
        if not gaps:
            return 0.0
        estimates = []
        for route in self.routes:
            if gaps.keys().isdisjoint(route.yields):
                continue
            tail = self.cost(subtract(gaps, route.yields))
            if tail is not None:
                estimates.append(route.stage["cost"] + tail)
        return min(estimates, default=None)

    def _joint_cost(self, gaps):
        keys = sorted(gaps)
        # Normalize prices by the solo cost. Only multi-drop bundles can
        # improve on the initial solo bounds. Deduplicate equal constraints.
        width = len(keys)
        matrix = [[float(i == j) for j in range(width)] + [1.0] for i in range(width)]
        seen = set()
        for bundle in self._bundles:
            row = tuple(bundle.get(k, 0) for k in keys)
            if sum(row) > 1 + EPS and row not in seen:
                matrix.append([*row, 1.0])
                seen.add(row)
        objective = [-gaps[k] * self.unit[k] for k in keys] + [0.0]
        for _ in range(6 * width + 16):
            col = min(range(width), key=objective.__getitem__)
            if objective[col] >= -EPS:
                return max(0.0, objective[-1])
            pivot = min((r for r in matrix if r[col] > EPS),
                        key=lambda r: r[-1] / r[col], default=None)
            if pivot is None:
                break
            scale = pivot[col]
            pivot[col] = 1.0
            pivot[:] = [v / scale for v in pivot]
            for r in (*matrix, objective):
                if r is pivot or abs(r[col]) <= EPS:
                    continue
                factor = r[col]
                r[col] = 0.0
                r[:] = [a - factor * b for a, b in zip(r, pivot, strict=True)]
        # Degenerate or overly large problems must not delay the claim.
        return None


def credit(gaps, offers, event_id, coins, cover):
    """Value only complete packs funded by this route, never the same coin twice.

    Bounded knapsack over a single event and its remaining daily allowance.
    The result is a proposal, not evidence of a purchase or a balance.
    """
    if not event_id or coins <= 0:
        return {}
    # A single replay earns at most 99 estimated tokens. No search over a
    # user's full wallet or their entire multi-day plan is necessary here.
    initial = cover.cost(gaps)
    if initial is None or not gaps:
        return {}
    states = [(0, initial, {})]
    for name, source in offers.items():
        row = source["activity"]
        key = source.get("unit", name)
        if row["id"] != event_id or key not in gaps:
            continue
        pack, price = row["pack"] * source.get("multiplier", 1), row["price"]
        following = list(states)
        for spent, _, bundle in states:
            held = bundle.get(key, 0)
            maximum = min(row["stock"], int((gaps[key] - held + EPS) / pack), (coins - spent) // price)
            for qty in range(1, maximum + 1):
                total = spent + qty * price
                new = {**bundle, key: held + qty * pack}
                residual = cover.cost(subtract(gaps, new))
                if residual is not None:
                    following.append((total, residual, new))
        # Keep alternative bundles at the same spend: two individually
        # worthless purchases may jointly eliminate a multi-drop stage.
        states = sorted(following, key=lambda s: (s[1], s[0]))[:64]
        if not any(s[0] == 0 for s in states):
            states.append((0, initial, {}))
    return min(states, key=lambda s: (s[1], s[0]))[2]


def compare(cover, gaps, focus, offers, allowance, reserve):
    """Force one whole first run, then minimize the remaining expected cost."""
    result = []
    for route in cover.routes:
        stage = route.stage
        hits = sorted(focus.intersection(route.yields))
        if not hits:
            continue
        rest = subtract(gaps, route.yields)
        estimate = cover.cost(rest)
        if estimate is None:
            return []
        benefit = 0
        available = min(allowance, min(99, stage.get("gain", 0)) - reserve)
        pack = credit(rest, offers, stage.get("activity_id"), available, cover)
        if pack:
            reduced = cover.cost(subtract(rest, pack))
            if reduced is not None:
                benefit = max(0, estimate - reduced)
        result.append({
            "stage": stage["stage"], "cost": stage["cost"],
            "expected_sanity": round(stage["cost"] + estimate - benefit, 4),
            "samples": min(route.samples[k] for k in hits),
            "materials": hits,
            **({"event": stage["event"]} if "event" in stage else {}),
            **({"activity_id": stage["activity_id"]} if "activity_id" in stage else {}),
            **({"shop_credit": round(benefit, 4)} if benefit > EPS else {}),
        })
    return sorted(result, key=lambda r: (r["expected_sanity"], r["cost"], -r["samples"], r["stage"]))


def top_up(options, missing, runs, available, savings):
    """Price one complete pack using integer battles and the observed wallet.

    Estimate co-drops on the first run only. Index the suffix by integer
    sanity so fractional observed gains cannot cause exponential growth.
    """
    candidates = [r for r in options if 0 < r["cost"] <= available]
    if not candidates or missing <= 0 or runs <= 0:
        return None
    best, first = None, None
    frontier = {0: 0}
    for n in range(1, runs + 1):
        following = {}
        for spent, income in frontier.items():
            for row in candidates:
                cost = spent + row["cost"]
                if cost > available:
                    continue
                total = income + row["gain"]
                if total + EPS >= missing:
                    net = cost - savings.get(row["stage"], 0)
                    rank = (net, cost, n, row["stage"])
                    if best is None or rank < best:
                        best, first = rank, row
                elif total > following.get(cost, 0):
                    following[cost] = total
        if not following:
            break
        frontier = following
    return (best[0], first) if best else None
