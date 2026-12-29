"""Local observations for the combined budget. Only a confirmed replay can earn a sample."""

import json
from datetime import datetime, timedelta

from core.automation import growth_currency, material_policy, sanity_policy
from core.planners.monthly_card import game_date
from core.services.items import ITEMS

WINDOW = timedelta(days=30)
MAX_RUNS = 50
PRIOR = 20
_INVALID = (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)


def bind(db, owner, token, step, stage, facts, supply, report):
    """Freeze approved item identities before a refreshed feed can change the route."""
    job = facts.get("job", {})
    source = {}
    if step == material_policy.FARM:
        source = report["choice"]
    elif job.get("activity"):
        cid = job["activity"]["id"]
        source = next((r for event in report["activity"]["events"] if event["id"] == cid
                       for r in event["stages"] if r["stage"] == stage and r["cost"] == facts["cost"]), {})
    ids = supply["item_ids"]
    items = {name: ids[name] for name in source.get("drops", ()) if name in ids}
    if optional := supply.get("padding_only"):
        # This metadata lives only until the immediate post-battle read.
        # A missing optional item is not an observed zero drop.
        items["$padding_only"] = optional
    db.execute("""CREATE TABLE IF NOT EXISTS growth_runs(
        token TEXT PRIMARY KEY, owner TEXT NOT NULL, stage_id TEXT, items TEXT NOT NULL, drops TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS growth_runs_owner ON growth_runs(owner)")
    db.execute("INSERT INTO growth_runs(token,owner,stage_id,items) VALUES(?,?,?,?)",
               (token, owner, source.get("stage_id"), json.dumps(items)))


def _valid_drop(name, n):
    return type(n) is int and 0 <= n <= (100000 if name == "龙门币" else 10)


def attach(db, owner, token, counts, now):
    """Consume only the immediate, complete post-battle read from the running session."""
    scan = material_policy.latest(db, owner)
    if not scan or not scan["used"] or scan["day"] != game_date(now):
        return False
    row = db.execute("""SELECT r.items,a.facts,a.game_day,a.resolved_at FROM growth_runs r
        JOIN actions a ON a.id=r.token AND a.owner=r.owner
        WHERE r.owner=? AND r.token=? AND r.drops IS NULL AND a.outcome='verified'
          AND NOT EXISTS(SELECT 1 FROM actions b WHERE b.owner=a.owner AND b.rowid>a.rowid)""",
                     (owner, token)).fetchone()
    if not row:
        return False
    facts = json.loads(row["facts"])
    if (scan["token"] != facts.get("scan") or scan["digest"] != facts.get("templates")
            or scan["day"] != row["game_day"]
            or not timedelta() <= now - datetime.fromisoformat(row["resolved_at"]) <= timedelta(minutes=5)):
        return False
    before, items = scan["counts"], json.loads(row["items"])
    optional = set(items.pop("$padding_only", ()))
    if (counts.keys() ^ before.keys()) - optional:
        return False
    for name in optional - (counts.keys() & before.keys()):
        items.pop(name, None)
    if not items.keys() <= counts.keys():
        return False
    drops = {}
    for name, n in counts.items():
        if name not in before:
            continue
        if not material_policy.valid_count(n, name) or not _valid_drop(name, n - before[name]):
            return False
        # Display useful by-products but only learn from the bound normal drops.
        if name in items or n > before[name]:
            drops[name] = n - before[name]
    db.execute("UPDATE growth_runs SET items=?,drops=? WHERE token=? AND owner=? AND drops IS NULL",
               (json.dumps(items), json.dumps(drops), token, owner))
    return True


def _scope(job):
    if job["kind"] == "red":
        return ("red",)
    a = job.get("activity", {})
    return ("event", a.get("id"), job["event"], job["shop"], a.get("currency"), a.get("shop_end"))


def _decode(row, now):
    at = datetime.fromisoformat(row["resolved_at"])
    if not now - WINDOW < at <= now or game_date(at) != row["game_day"]:
        return
    stage = row["target"]
    f, e = json.loads(row["facts"]), json.loads(row["evidence"])
    cost = f["cost"]
    if (type(cost) is not int or not 1 <= cost <= 99 or type(f["before"]) is not int
            or not cost <= f["before"] <= 999 or f["game_day"] != row["game_day"]
            or type(e["after"]) is not int or f["before"] - e["after"] != cost
            or f["method"] != "auto_deploy" or f["difficulty"] != "normal"
            or type(f["quantity"]) is not int or f["quantity"] != 1):
        return
    items = json.loads(row["items"])
    items.pop("$padding_only", None)
    if not all(ITEMS[key][0] == name for name, key in items.items()):
        return
    drops = None
    if row["drops"] is not None:
        drops = json.loads(row["drops"])
        if not items.keys() <= drops.keys() or not all(_valid_drop(k, n) for k, n in drops.items()):
            drops = None
    view = {"stage": stage, "cost": cost, "at": row["resolved_at"], "drops": drops}
    scope, expiry, cid = None, "", f.get("activity_id")
    if row["step"] == material_policy.FARM:
        if not sanity_policy.settled(row["step"], stage, f, e):
            return
    elif row["step"] == "growth_special" and f.get("action") == "farm":
        if not growth_currency.settled(stage, f, e):
            return
        job = f["job"]
        scope, cid = _scope(job), job.get("activity", {}).get("id")
        if job["kind"] == "event" and not cid:
            expiry = f["quote"]["expiry"]
            if datetime.fromisoformat(expiry).utcoffset() is None:
                return
        view.update(currency=growth_currency.LABELS[job["kind"]], gain=e["gain"])
    else:
        return
    return view, row["stage_id"], cid, items, int(at.timestamp() * 1000), scope, expiry


def read(db, owner, now):
    if (not owner or db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_runs'").fetchone()):
        return Samples()
    rows = db.execute("""SELECT a.step,a.target,a.game_day,a.resolved_at,a.facts,a.evidence,
                                r.stage_id,r.items,r.drops
        FROM growth_runs r JOIN actions a ON a.id=r.token AND a.owner=r.owner
        WHERE r.owner=? AND a.outcome='verified' ORDER BY r.rowid DESC LIMIT ?""", (owner, MAX_RUNS))
    observations = []
    for row in rows:
        try:
            if entry := _decode(row, now):
                observations.append(entry)
        except _INVALID:
            continue
    return Samples(observations)


class Samples:
    """A per-allocation snapshot. Never edit public statistics or the signed stage catalog."""

    def __init__(self, observations=()):
        self.observations = observations
        self.rates = {}

    def summary(self):
        recent = [r[0] for r in self.observations]
        return {"runs": len(recent), "spent": sum(r["cost"] for r in recent),
                "matched": sum(r["drops"] is not None for r in recent),
                "recent": recent, "rates": list(self.rates.values())}

    def _blend(self, stage, name, cost, base, quantities, identity):
        if not quantities:
            return base
        n, total = len(quantities), sum(quantities)
        # Treat the reference as a prior with bounded weight. Spent sanity is
        # exact because every included bill has the current stage's cost.
        spent = cost * n
        efficiency = (PRIOR * base + total) / (PRIOR * cost + spent)
        adjusted = (PRIOR * base + total) / (PRIOR + n)
        self.rates[stage, name, identity] = {
            "stage": stage, "name": name, "runs": n, "spent": spent, "quantity": total,
            "public_yield": base, "adjusted_yield": adjusted, "sanity_per_item": 1 / efficiency,
        }
        return adjusted

    def material(self, option, row):
        name, cost, stage = row["name"], row["cost"], row["stage"]
        quantities = [
            view["drops"][name] for view, sid, cid, items, at, _, _ in self.observations
            if view["stage"] == stage and view["cost"] == cost and sid and sid == row["stage_id"]
            and option.get("activity_id") == cid and items.get(name) == row["item_id"]
            and view["drops"] is not None and at >= row["start"] and (row["end"] is None or at < row["end"])
        ]
        return self._blend(stage, name, cost, row["quantity"] / row["times"], quantities, row["stage_id"])

    def currency(self, job, stage, now):
        scope, base, code, cost = _scope(job), stage["gain"], stage["stage"], stage["cost"]
        quantities, match = [], None
        for view, _, _, _, _, key, expiry in self.observations:
            if (key != scope or view["stage"] != code or view["cost"] != cost
                    or not 0 < view["gain"] <= 9999 or match is not None and expiry != match):
                continue
            if expiry and datetime.fromisoformat(expiry) <= now:
                continue
            match = expiry
            quantities.append(view["gain"])
        if quantities:
            gain = self._blend(code, growth_currency.LABELS[job["kind"]], cost, base, quantities, scope)
            return {"gain": gain, "expiry": match}

    def jobs(self, p, report, now):
        for job in report["training"].get("special", ()):
            if job["kind"] not in growth_currency.LABELS:
                continue
            estimates = {}
            # Hand-entered offers receive their names only when next_job()
            # prepares the bill. Scope estimates to that same shop now.
            source = job
            if job["kind"] == "event" and "activity" not in job:
                source = {**job, "event": p.growth_event_name, "shop": p.growth_shop_name}
            for row in growth_currency.stages(p, job["kind"], job):
                if result := self.currency(source, row, now):
                    estimates[row["stage"]] = result
            if estimates:
                job["observed_gains"] = estimates
