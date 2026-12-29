"""Reserve dated RIIC receipts for farming estimates only. Never mutate warehouse counts."""

from collections import Counter
from datetime import timedelta
from math import ceil

from core.automation.growth_resources import EXP, LMD
from core.automation.income_policy import category
from core.planners.daily_budget import MARGIN, local, reset
from core.planners.monthly_card import game_date

GOLD, TRADE = "赤金", "龙门商法"
BASE = {GOLD: 4320, "基础作战记录": 2700, "初级作战记录": 4800, "中级作战记录": 10800}
KEYS = {LMD: "lmd", EXP: "xp", GOLD: "gold"}


def shift(at):
    return reset(at) - timedelta(hours=8 * ceil((reset(at) - at).total_seconds() / 28800))


def duration(room):
    if room.get("seconds_per_unit"):
        return room["seconds_per_unit"]
    base = room.get("base_seconds") or BASE.get(room["product"])
    if base and room.get("efficiency") is not None:
        return ceil(base / (1 + room["efficiency"] / 100))
    return None


def _groups(report, now):
    ranks = report.get("growth_ranks", {}).get("gaps", {})
    buckets = {}
    for key, amount in report["training"].get("farm_gaps", {}).items():
        if amount and key in (EXP, LMD) and key in ranks:
            rank = tuple(ranks[key])
            bucket = buckets.setdefault(rank, {"rank": list(rank), "gaps": Counter()})
            bucket["gaps"][key] = amount
    return [(buckets[k], reset(now) + timedelta(days=1)) for k in sorted(buckets)]


class Projection:
    """Simulate whole batches and single-order deliveries in the same windows as the journal."""

    def __init__(self, p, supply, report, counts, now, usage):
        self.p, self.now = p, local(now)
        self.rates = supply.get("record_xp", {})
        self.day = game_date(self.now)
        self.taken = {(k, shift(self.now)) for k in usage.get("supply", ())}
        self.started = {(i, shift(self.now)) for i in usage.get("production_rooms", ())}
        self.produced = Counter({self.day: usage.get("produced", 0)})
        self.used = {self.day} if usage.get("drones") else set()
        self.free = Counter()
        self.received = {}
        self.notes = []
        self.stock = counts.get(GOLD)
        self.gold = (self.stock or 0) - p.growth_gold_reserve
        self.gold_committed = 0
        snap = supply.get("income") or {}
        self.drone = d = snap.get("drones") or {}
        self.level = d.get("count")
        self.measured = local(d.get("at") or self.now)
        self.tick = d.get("seconds_per_unit") or 360
        self.rooms = [{**room, "seconds_per_unit": duration(room)} for room in snap.get("rooms", ())]
        self.lines = [dict(room) for room in self.rooms if room["product"] != TRADE
                      and room.get("refill_off") is not False]
        self.reserved = p.growth_station if any(
            r["kind"] == "factory" for r in report["training"].get("special", ())
        ) else None
        self.trades = [{**r, "orders": list(r.get("orders") or [])}
                       for r in self.rooms if r["product"] == TRADE and p.deliver_orders]
        rows = {r["name"]: r["gap"] for r in report["rows"]}
        self.gaps = {KEYS[k]: rows.get(k, 0) for k in (LMD, EXP)}
        self.gaps["gold"] = None if p.deliver_orders and self.gaps["lmd"] and self.stock is None else 0
        self.total = {"lmd": 0, "gold": 0, "xp": 0}
        self.actions = []
        self.view = {
            "linked": True, "at": snap.get("at"), "source": snap.get("source") or "待现场复核",
            "gaps": self.gaps, "projected": self.total, "notes": self.notes,
            "drones": {"count": self.level, "capacity": d.get("capacity"),
                       "seconds_per_unit": self.tick if self.level is not None else None,
                       "reserve": p.drone_reserve, "limit": p.drone_limit if p.base_drone else 0,
                       "used": usage.get("drones", 0)}, "rooms": self.rooms, "actions": self.actions,
        }
        if not snap:
            self.notes.append("缺少本号近期产出记录，现场核实前不抵扣刷取量。")
        if self.reserved and any(r["station"] == self.reserved for r in self.lines):
            self.notes.append(f"制造站{self.reserved} 预留给双芯片，不追加赤金或作战记录。")
        if self.trades and self.stock is None and self.gaps["lmd"]:
            self.notes.append("赤金库存待核实，暂不安排交付或补产赤金。")
        if any(r.get("refill_off") is False for r in self.rooms):
            self.notes.append("自动补货未关闭或状态不明的制造站不安排收货和生产。")
        if p.base_drone and self.level is not None and not d.get("seconds_per_unit"):
            self.notes.append("恢复速度未知，按基础每 360 秒一架试算，加速前复核实有数量。")

    def _slot(self, kind, at, r=None):
        while self._key(kind, at, r) in self.taken:
            at = shift(at) + timedelta(hours=8)
        return at

    def _key(self, kind, at, r):
        return kind, shift(at)

    def _add(self, at, r, kind, n, text, *, gold=0, income=0):
        self.actions.append({
            "at": at.isoformat(), "room": r["room"], "station": r["station"], "kind": kind,
            "product": r["product"], "quantity": n, "priority": self.rank[0], "rank": self.rank,
            "detail": text, "gold": gold, "income": income,
        })
        if kind in ("harvest", "orders"):
            self.taken.add(self._key(kind, at, r))

    def _boost(self, r, start, finish, cutoff):
        """Spend only the shortfall. Wait for recovery if it still fits this batch."""
        p = self.p
        if (not self.urgent or not p.base_drone or self.level is None or not self.drone.get("capacity")
                or p.drone_product != category(r["product"]) or finish <= cutoff):
            return None
        gain = r.get("boost_seconds")
        if not gain and r.get("efficiency") is not None:
            gain = ceil(180 / (1 + r["efficiency"] / 100))
        if not gain:
            return None
        n = ceil((finish - cutoff).total_seconds() / gain)
        if n > p.drone_limit or n + p.drone_reserve > self.drone["capacity"]:
            return None
        at = max(start, self.measured + timedelta(seconds=self.tick * max(0, n + p.drone_reserve - self.level)))
        if game_date(at) in self.used:
            at = reset(at)
        if at > cutoff or game_date(at) in self.used:
            return None
        return at, n, max(at, finish - timedelta(seconds=n * gain))

    def _speed(self, r, boost):
        at, n, _ = boost
        recovered = (at - self.measured).total_seconds() // self.tick
        self.level = min(self.drone["capacity"], self.level + int(recovered)) - n
        self.measured = at
        self.used.add(game_date(at))
        self._add(at, r, "accelerate", n, f"加速{r['product']}，使用 {n} 架无人机")

    def _candidate(self, r, required, value, cutoff):
        start = max(self.now, r.get("available", self.now))
        ready, queued = r.get("ready"), r.get("queued")
        if ready is None or start > cutoff:
            return None
        unit = r["seconds_per_unit"]
        new = 0
        if r.get("idle") and not ready and not queued:
            if not unit or not self.p.growth_production_limit or r["station"] == self.reserved:
                return None
            while start <= cutoff:
                left = self.p.growth_production_limit - self.produced[game_date(start)]
                if left <= 0:
                    start = reset(start)
                elif (r["station"], shift(start)) in self.started:
                    start = shift(start) + timedelta(hours=8)
                else:
                    break
            if start > cutoff:
                return None
            new = queued = min(required, left, r.get("capacity") or 99)
            first = start + timedelta(seconds=unit)
        elif queued and r.get("remaining") is not None:
            first = max(start, local(r.get("at") or start) + timedelta(seconds=r["remaining"]))
        else:
            queued, first = 0, start
        # A single harvest collects the whole shelf. Delay it when the same
        # station can finish the rest of this rank within the current window.
        space = (r["capacity"] - ready) if r.get("capacity") else queued
        count = max(0, min(required - ready, queued, space))
        natural = 0
        if count and first <= cutoff:
            natural = min(count, 1 + (int((cutoff - first).total_seconds()) // unit if unit else 0))
        boost = self._boost(r, start, first, cutoff) if count and not ready and not natural else None
        qty = ready + (1 if boost else natural)
        if not qty:
            return None
        end = boost[2] if boost else (
            first + timedelta(seconds=(natural - 1) * (unit or 0)) if natural else start
        )
        when = self._slot("harvest", end, r)
        if when > cutoff:
            return None
        # A later shift can have additional completed pieces from this queue.
        if not new and not boost and unit and queued and first <= when:
            qty = ready + min(queued, 1 + int((when - first).total_seconds()) // unit)
            if r.get("capacity"):
                qty = min(qty, max(ready, r["capacity"]))
        score = (bool(boost), bool(new), -min(qty, required) * value, when, (unit or 0) / value, r["station"])
        return score, r, qty, start, when, min(new, qty), boost, first

    def _offer(self, key, amount, cutoff):
        options = []
        for r in self.lines:
            product = r["product"]
            value = int(product == GOLD) if key == GOLD else self.rates.get(product, 0)
            if value:
                offer = self._candidate(r, ceil(amount / value), value, cutoff)
                if offer:
                    options.append(offer)
        return min(options, key=lambda o: o[0], default=None)

    def _manufacture(self, key, need, cutoff):
        available = self.free[key]
        while available < need:
            offer = self._offer(key, need - available, cutoff)
            if not offer:
                break
            _, r, qty, start, when, new, boost, first = offer
            if new:
                self.started.add((r["station"], shift(start)))
                self.produced[game_date(start)] += new
                verb = "生产" if self.p.growth_multi else "按原配方生产"
                self._add(start, r, "produce", new, f"{verb}{r['product']} × {new}")
            if boost:
                self._speed(r, boost)
            amount = qty * self.rates.get(r["product"], 1)
            self._add(when, r, "harvest", qty, f"收取{r['product']} × {qty}")
            available += amount
            self.total[KEYS[key]] += amount
            self.received[key] = max(when, self.received.get(key, when))
            ready = r["ready"]
            stalled = r.get("remaining") is None or (r.get("capacity") and r["capacity"] <= qty)
            left = max(0, (r.get("queued") or 0) - (qty - r["ready"]))
            r.update(ready=0, queued=left, available=when, idle=not left and r.get("queued") is not None)
            if left:
                if not r["seconds_per_unit"]:
                    self.lines.remove(r)
                else:
                    r.update(at=when, remaining=r["seconds_per_unit"] if boost or stalled else max(
                        0, (first - when).total_seconds() + (r["seconds_per_unit"] * (qty - ready))
                    ))
        self.free[key] = available

    def _price(self, room, earliest, cutoff, need):
        order = room["orders"][0]
        at = self._slot("orders", earliest, room)
        return (at > cutoff, max(0, order["gold"] - self.gold - self.free[GOLD]),
                at, -order["lmd"], room["station"])

    def _trade(self, need, cutoff):
        orders = [r for r in self.trades if r["orders"]]
        while self.free[LMD] < need and orders:
            earliest = self.received.get(LMD, self.now)
            room = min(orders, key=lambda r: self._price(r, earliest, cutoff, need - self.free[LMD]))
            if self._slot("orders", earliest, room) > cutoff:
                break
            order = room["orders"][0]
            cost, amount = order["gold"], order["lmd"]
            if self.stock is None:
                break
            short = max(0, cost - self.gold)
            # A blocked order can recur at several cutoffs. Count its price once.
            self.gaps["gold"] = max(self.gaps["gold"], self.gold_committed + short)
            if short:
                self._manufacture(GOLD, short, cutoff)
            if short > self.free[GOLD]:
                break
            at = self._slot("orders", max(earliest, self.received.get(GOLD, self.now)) if short else earliest, room)
            if at > cutoff:
                break
            self.gold = max(0, self.gold - cost)
            self.free[GOLD] -= short
            self.gold_committed += short
            self._add(at, room, "orders", 1, f"交付赤金 × {cost}，预计获得 {amount:,} 龙门币",
                      gold=cost, income=amount)
            self.free[LMD] += amount
            self.total["lmd"] += amount
            self.received[LMD] = at
            room["orders"].pop(0)
            if not room["orders"]:
                orders.remove(room)
        if self.free[LMD] >= need or not self.trades or any(r["orders"] for r in self.trades):
            return
        for r in self.trades:
            if r.get("checked"):
                continue
            r["checked"] = True
            if r.get("ready"):
                if not self.total["lmd"]:
                    self._add(self.now, r, "check", 1, "核对本单赤金和龙门币，不预支未知收益")
                continue
            if not r.get("remaining"):
                continue
            due = max(self.now, local(r.get("at") or self.now) + timedelta(seconds=r["remaining"]))
            if (self.stock is not None and self.gold > 0 and self._slot("orders", self.now, r) <= cutoff
                    and (boost := self._boost(r, self.now, due, cutoff))):
                self._speed(r, boost)
                due = boost[2]
            if due <= cutoff:
                self._add(due, r, "check", 1, "订单完成后核价，未计入预计龙门币")
                break

    def project(self, report, groups=None):
        self.urgent = groups is not None
        adjusted, arrivals = [], {}
        covered = {}
        for i, (bucket, due) in enumerate(groups if self.urgent else _groups(report, self.now)):
            gaps = Counter(bucket["gaps"])
            self.rank = bucket["rank"]
            cutoff = max(self.now, due - MARGIN)
            for key in self._order(gaps):
                if not gaps[key]:
                    continue
                if key == LMD:
                    self._trade(gaps[key], cutoff)
                else:
                    self._manufacture(EXP, gaps[key], cutoff)
                paid = min(gaps[key], self.free[key])
                if paid:
                    arrivals[i] = max(arrivals.get(i, self.now), self.received[key])
                    self.free[key] -= paid
                    gaps[key] -= paid
                    if not gaps[key] and self.rank == report.get("growth_ranks", {}).get("gaps", {}).get(key):
                        covered[key] = self.received[key].isoformat()
            adjusted.append(({**bucket, "gaps": gaps}, due))
        self.actions.sort(key=lambda action: action["at"])
        self.view["covered"] = covered
        report["income"] = self.view
        return adjusted, arrivals

    def _order(self, gaps):
        return LMD, EXP


def projection(p, supply, report, counts, now, usage):
    if p.growth_multi:
        from core.planners.multi_budget import Network

        return Network(p, supply, report, counts, now, usage)
    return Projection(p, supply, report, counts, now, usage)
