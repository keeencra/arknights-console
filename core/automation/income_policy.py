"""Validate a single supply action against current room readings and the daily journal."""

from core.automation.base_policy import integer
from core.services.items import ITEMS

RECORDS = frozenset(("基础作战记录", "初级作战记录", "中级作战记录", "高级作战记录"))
PRODUCTS = RECORDS | {"赤金", "龙门商法"}
CHIPS = frozenset(
    name for name, group, _ in ITEMS.values() if group == "chip" and name.endswith("双芯片")
)
RECIPES = (PRODUCTS - {"龙门商法", "高级作战记录"}) | CHIPS
CHANGE = ("switch", "restore")
ROOM_KEYS = {
    "harvest": "harvest_rooms",
    "orders": "order_rooms",
    "switch": "switch_rooms",
    "restore": "restore_rooms",
    "accelerate": "drone_rooms",
}


def category(product):
    return "作战记录" if product in RECORDS else product


def valid_job(job):
    if not isinstance(job, dict):
        return False
    fields = {"kind", "station", "product", "quantity", "gold", "income"}
    if job.get("kind") in CHANGE:
        fields.add("previous")
    if job.keys() != fields:
        return False
    kind, item, qty = job["kind"], job["product"], job["quantity"]
    if not (
        integer(job["station"], 1, 9)
        and isinstance(item, str)
        and integer(qty, 1, 99999)
        and integer(job["gold"], 0, 99999)
        and integer(job["income"])
    ):
        return False
    if kind in CHANGE:
        return (
            qty == 1
            and job["gold"] == job["income"] == 0
            and item in RECIPES
            and isinstance(job["previous"], str)
            and job["previous"] in RECIPES
            and item != job["previous"]
        )
    if item not in PRODUCTS:
        return False
    if kind == "orders":
        return item == "龙门商法" and qty == 1 and job["income"] > 0
    if job["gold"] or job["income"]:
        return False
    if kind == "accelerate":
        return qty <= 200
    return item != "龙门商法" and (kind == "harvest" or kind == "produce" and qty <= 99)


def target(job):
    if job["kind"] == "accelerate":
        return category(job["product"])
    return "龙门商法" if job["kind"] == "orders" else "制造站"


def _matches(step, name, facts):
    job = facts.get("income_job")
    return (
        valid_job(job)
        and facts.get("kind") == job["kind"]
        and name == target(job)
        and step == ("base_drone" if job["kind"] == "accelerate" else "base_collect")
    )


def room_id(job):
    if job["kind"] == "accelerate":
        return ("贸易站" if job["product"] == "龙门商法" else "制造站") + str(job["station"])
    return job["station"]


def permitted(p, job):
    """Allow restoration to the journal's original recipe, even outside the switch targets."""
    kind, product = job["kind"], job["product"]
    if not p.growth_multi:
        return kind not in CHANGE
    if product == "龙门商法":
        return p.deliver_orders and job["station"] in p.growth_trades
    if job["station"] not in p.growth_factories:
        return False
    if kind != "switch":
        return True
    if product in CHIPS:
        return p.growth_special and p.growth_factory and p.growth_station in p.growth_factories
    return product in p.growth_products


def allowed(p, usage, step, name, f):
    if not (
        p.growth_income
        and p.growth_sanity
        and p.base_collect
        and _matches(step, name, f)
        and f.get("period") == usage["period"]
    ):
        return False
    job = f["income_job"]
    qty, kind = job["quantity"], job["kind"]
    if not permitted(p, job):
        return False
    rooms = usage.get(ROOM_KEYS.get(kind), ())
    if p.growth_multi and room_id(job) in rooms:
        return False
    if kind in CHANGE:
        return (
            f.get("previous") == job["previous"]
            and f.get("idle") is True
            and f.get("refill_off") is True
            and integer(f.get("ready"), 0, 0)
            and integer(f.get("queue"), 0, 0)
        )
    if kind == "accelerate":
        remaining, seconds = f.get("remaining"), f.get("boost_seconds")
        return (
            p.base_drone
            and (p.growth_multi or p.drone_product == name)
            and (not usage["drones"] or p.growth_multi and bool(rooms))
            and integer(f.get("cost"), qty, qty)
            and usage["drones"] + qty <= p.drone_limit
            and integer(f.get("before"), 1, 200)
            and f["before"] - qty >= p.drone_reserve
            and integer(remaining, 1, 359999)
            and integer(seconds, 1, 359999)
            and (qty - 1) * seconds < remaining
        )
    if kind == "produce":
        return (
            f.get("idle") is True
            and f.get("refill_off") is True
            and job["station"] not in usage.get("production_rooms", ())
            and usage.get("produced", 0) + qty <= p.growth_production_limit
        )
    if kind in usage["supply"] and not (p.growth_multi and rooms):
        return False
    if kind == "harvest":
        return integer(f.get("ready"), qty, qty) and f.get("refill_off") is True
    return (
        p.deliver_orders
        and f.get("trade_checked") is True
        and integer(f.get("money"))
        and integer(f.get("gold"), job["gold"], job["gold"])
        and integer(f.get("income"), job["income"], job["income"])
        and integer(f.get("gold_stock"))
        and f["gold_stock"] - job["gold"] >= p.growth_gold_reserve
    )


def settled(step, name, f, e):
    """Elapsed time is never evidence of stock, an order payment or completed production."""
    if not (_matches(step, name, f) and e.get("kind") == f["kind"] and e.get("home") is True):
        return False
    job, kind = f["income_job"], f["kind"]
    qty = job["quantity"]
    if not (
        e.get("product") == job["product"]
        and integer(e.get("station"), job["station"], job["station"])
    ):
        return False
    if kind in CHANGE:
        return (
            e.get("previous") == job["previous"]
            and integer(e.get("queue"), 0, 0)
            and integer(e.get("ready"), 0, 0)
            and e.get("idle") is True
            and e.get("refill_off") is True
        )
    if kind == "produce":
        return (
            integer(e.get("queue"), qty, qty)
            and integer(e.get("ready"), 0, 0)
            and e.get("running") is True
            and e.get("refill_off") is True
        )
    if kind == "harvest":
        return integer(e.get("received"), qty, qty) and integer(e.get("ready"), 0, 0)
    if kind == "orders":
        return (
            integer(e.get("after"))
            and integer(e.get("gold_after"))
            and e["after"] == f["money"] + job["income"]
            and e["gold_after"] == f["gold_stock"] - job["gold"]
            and integer(e.get("income"), job["income"], job["income"])
        )
    return (
        e.get("confirmed") is True
        and integer(e.get("cost"), qty, qty)
        and integer(e.get("before"), 1, 200)
        and e["before"] == f["before"]
        and integer(e.get("after"), 0, 200)
        and e["after"] == f["before"] - qty
    )
