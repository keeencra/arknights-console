"""Coordinate parallel rooms without treating a pending receipt as available inventory."""

from collections import Counter
from datetime import timedelta
from math import ceil

from core.automation import growth_special, production_journal
from core.automation.growth_resources import EXP, LMD
from core.planners import production_staff
from core.planners.daily_budget import local, reset
from core.planners.income_budget import BASE, GOLD, TRADE, Projection, shift
from core.planners.monthly_card import game_date


def _morale(supply, room):
    staff = supply.get("staff") or {}
    names = staff.get("rooms", {}).get(room, {}).get("staff", [])
    values = [staff.get("people", {}).get(n, {}).get("mood") for n in names]
    return min(values) if values and None not in values else None


def _idle(r):
    return (r.get("idle") is True and r.get("ready") == r.get("queued") == 0
            and r.get("refill_off") is not False and r.get("staffed", True) is True)


def select_factory(p, supply, report, usage, counts):
    """Reserve one station for the next affordable chip. The claim repeats this selection."""
    if not p.growth_factory or not report.get("growth_ranks"):
        return
    first = growth_special.next_job(p, supply, report, counts, {"factory": 0, "red": 0, "event": 0})
    if not first or first["kind"] != "factory":
        return
    name = first["name"]
    ranks = report["growth_ranks"]
    chip_rank = ranks["special"][name]
    earlier = {k for k, rank in ranks["gaps"].items() if rank < chip_rank}
    ranked = []
    for room in supply.get("income", {}).get("rooms", ()):
        i, product = room["station"], room["product"]
        if product == TRADE or i not in p.growth_factories or not _idle(room):
            continue
        if name != product and i in usage.get("switch_rooms", ()):
            continue
        bonus = production_staff.efficiency(p, supply, room["room"], name)
        mood = _morale(supply, room["room"])
        needed = (EXP in earlier and product in supply.get("record_xp", {})
                  or LMD in earlier and p.deliver_orders and product == GOLD)
        ranked.append((needed, mood is not None and mood < 5, product != name, -(bonus or 0),
                       -(mood or 0), i != p.growth_station, i))
    report["factory_station"] = min(ranked)[-1] if ranked else None
    report["factory_product"] = name


class Network(Projection):
    def __init__(self, p, supply, report, counts, now, usage):
        super().__init__(p, supply, report, counts, now, usage)
        self.supply, self.usage = supply, usage
        self.reserved = report.get("factory_station")
        self.chip_rank = (report["growth_ranks"]["special"][report["factory_product"]]
                          if self.reserved else None)
        self.notes[:] = [n for n in self.notes if "预留给双芯片" not in n]
        self.originals = supply.get("originals", {})
        self.rooms[:] = [r for r in self.rooms if r["station"] in (
            p.growth_trades if r["product"] == TRADE else p.growth_factories
        )]
        self.lines = [r for r in self.lines if r["station"] in p.growth_factories]
        self.trades = [r for r in self.trades if r["station"] in p.growth_trades]
        self.switched = {(i, shift(self.now)) for i in usage.get("switch_rooms", ())}
        self.spent = Counter({self.day: usage.get("drones", 0)})
        self.boosted = {(room, self.day) for room in usage.get("drone_rooms", ())}
        self.multi = self.view["multi"] = {
            "factories": p.growth_factories, "trades": p.growth_trades, "products": p.growth_products,
            "restore": production_journal.public(self.originals), "notes": [],
        }
        for room in self.rooms:
            label = room["room"]
            room["morale"] = _morale(supply, label)
            room["crew"] = (supply.get("staff") or {}).get("rooms", {}).get(label, {}).get("staff", [])
            room["original"] = self.originals.get(label, {}).get("original", room["product"])
        if report.get("factory_product") and not self.reserved:
            self.multi["notes"].append("双芯片等待空闲且已进驻的授权站，不中断在制订单。")
        if self.originals:
            self.multi["notes"].append("达标后逐站恢复原配方和班组，遇到人工变动会暂停核实。")

    def _key(self, kind, at, r):
        return kind, shift(at), r["station"]

    def _slot(self, kind, at, r=None):
        records = self.usage.get("harvest_rooms" if kind == "harvest" else "order_rooms", ())
        if shift(at) == shift(self.now) and (
            r["station"] in records or kind in self.usage.get("supply", ()) and not records
        ):
            at = shift(at) + timedelta(hours=8)
        return super()._slot(kind, at, r)

    def _boost(self, r, start, finish, cutoff):
        if (not self.urgent or not self.p.base_drone or finish <= cutoff or self.level is None
                or not self.drone.get("capacity") or self.usage.get("drones") and not self.usage.get("drone_rooms")):
            return None
        gain = r.get("boost_seconds")
        if not gain and r.get("efficiency") is not None:
            gain = ceil(180 / (1 + r["efficiency"] / 100))
        if not gain:
            return None
        n = ceil((finish - cutoff).total_seconds() / gain)
        required = n + self.p.drone_reserve
        if required > self.drone["capacity"] or n > self.p.drone_limit:
            return None
        at = max(start, self.measured + timedelta(seconds=self.tick * max(0, required - self.level)))
        while at <= cutoff:
            day = game_date(at)
            if (r["room"], day) not in self.boosted and n + self.spent[day] <= self.p.drone_limit:
                return at, n, max(at, finish - timedelta(seconds=n * gain))
            at = reset(at)
        return None

    def _speed(self, r, boost):
        day = game_date(boost[0])
        self.boosted.add((r["room"], day))
        self.spent[day] += boost[1]
        super()._speed(r, boost)

    def _price(self, room, earliest, cutoff, need):
        order = room["orders"][0]
        at = self._slot("orders", earliest, room)
        missing = max(0, order["gold"] - self.gold - self.free[GOLD])
        # An immediately deliverable bill that covers this rank avoids both
        # another visit and an unnecessary gold batch. Prefer cheaper ties.
        return (at > cutoff, bool(missing), at, missing, -min(need, order["lmd"]),
                order["gold"], room["station"])

    def _variants(self, line, key):
        product = line["product"]
        if ((product == GOLD and key == GOLD or key == EXP and product in self.rates)
                and (not line.get("idle") or _idle(line))):
            yield line
        if not _idle(line) or not self.p.growth_production_limit or line["station"] == self.reserved:
            return
        at = max(self.now, line.get("available", self.now))
        if (line["station"], shift(at)) in self.switched:
            at = shift(at) + timedelta(hours=8)
        for target in self.p.growth_products:
            if target == product or (target == GOLD) != (key == GOLD) or target not in BASE:
                continue
            # The old product's efficiency, unit weight and active timer do not transfer.
            bonus = production_staff.efficiency(self.p, self.supply, line["room"], target) or 0
            yield {**line, "product": target, "available": at, "capacity": None,
                   "seconds_per_unit": ceil(BASE[target] / (1 + bonus / 100)), "boost_seconds": None,
                   "efficiency": bonus, "remaining": None, "base_seconds": BASE[target]}

    def _choices(self, key, amount, cutoff):
        choices = []
        for line in self.lines:
            for variant in self._variants(line, key):
                value = 1 if key == GOLD else self.rates.get(variant["product"])
                if not value:
                    continue
                offer = self._candidate(variant, ceil(amount / value), value, cutoff)
                if not offer:
                    continue
                _, room, qty, start, end, new, boost, _ = offer
                mood = _morale(self.supply, room["room"])
                low = bool(new and mood is not None and mood < 5)
                swap = line["product"] != room["product"]
                score = (bool(boost), bool(new), low, start, swap, -min(qty * value, amount),
                         end, -(mood or 0), room["station"])
                choices.append((score, offer, line, value))
        return choices

    def _offer(self, key, amount, cutoff):
        choices = self._choices(key, amount, cutoff)
        if not choices and self.reserved and tuple(self.rank) < tuple(self.chip_rank):
            # A later chip must not force the current operator to farm CE/LS.
            # Release its reservation only if the line can meet the earlier cutoff.
            reserved, self.reserved = self.reserved, None
            choices = self._choices(key, amount, cutoff)
            if not choices:
                self.reserved = reserved
        if not choices:
            return None
        score, offer, line, value = min(choices, key=lambda c: c[0])
        _, r, _, start, _, new, boost, _ = offer
        if new and new > 1 and not boost:
            # Balance simultaneous runs by assigning each piece to its earliest finish.
            # The daily cap, residual need and station capacity still apply.
            batches = []
            for other, candidate, _, rate in choices:
                other_room = candidate[1]
                if (other[:5] == score[:5] and candidate[5] and not candidate[6] and rate == value
                        and other_room["product"] == r["product"]):
                    for k in range(candidate[5]):
                        done = candidate[7] + timedelta(seconds=k * other_room["seconds_per_unit"])
                        batches.append((done, other_room["station"]))
            assigned = sorted(batches)[:min(ceil(amount / value),
                                             self.p.growth_production_limit - self.produced[game_date(start)])]
            n = sum(i == r["station"] for _, i in assigned)
            if 0 < n < new:
                offer = self._candidate(r, n, value, cutoff)
        if line is not r:
            self._add(start, r, "switch", 1, f"空闲后切换 {line['product']} → {r['product']}")
            self.actions[-1]["previous"] = line["product"]
            self.switched.add((r["station"], shift(start)))
            self.lines[self.lines.index(line)] = r
        return offer

    def _order(self, gaps):
        # Keep a lone record line for experience if cash already has its own supply.
        if gaps[EXP] and any(r["product"] == GOLD for r in self.lines):
            return EXP, LMD
        return LMD, EXP

    def project(self, report, groups=None):
        adjusted, arrivals = super().project(report, groups)
        if report.get("factory_station") and not self.reserved:
            report["factory_station"] = None
            self.multi["notes"].append("空闲站先补较高优先级的缺口，收货后重新选择双芯片站。")
        if self.reserved:
            name = report["factory_product"]
            self.multi["notes"].append(f"制造站{self.reserved} 优先制造{name}。")
            rank = report["growth_ranks"]["special"][name]
            room = next(r for r in self.rooms if r["product"] != TRADE and r["station"] == self.reserved)
            if room["product"] != name:
                self.rank = rank
                self._add(self.now, {**room, "product": name}, "switch", 1,
                          f"备齐材料后切换 {room['product']} → {name}")
                self.actions[-1]["previous"] = room["product"]
            self.rank = rank
            self._add(self.now, {**room, "product": name}, "check", 1, f"按双芯片专项额度制造并收取 {name}")
        self.actions.sort(key=lambda a: (a["at"], a["rank"]))
        jobs = [row for row in self.actions if row["kind"] in ("produce", "check", "accelerate")]
        for job in jobs:
            room = next(r for r in self.rooms if r["room"] == job["room"])
            if job["kind"] == "produce":
                finish = next((a["at"] for a in self.actions if a["room"] == job["room"]
                               and a["kind"] == "harvest" and a["at"] > job["at"]), None)
                if finish:
                    job["seconds"] = int((local(finish) - local(job["at"])).total_seconds())
            elif room.get("remaining"):
                job["seconds"] = room["remaining"]
        staff = production_staff.plan(self.p, self.supply, jobs, self.usage.get("rooms", ()), self.originals)
        self.multi["notes"].extend(staff["notes"])
        for row in staff["rooms"]:
            if row.get("assignment"):
                action = next(a for a in jobs if a["room"] == row["room"])
                self.actions.insert(self.actions.index(action), {
                    **action, "kind": "staff", "quantity": 1, "detail": row["detail"],
                })
        return adjusted, arrivals
