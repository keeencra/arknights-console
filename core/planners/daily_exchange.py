"""Tentative event packs. This never creates an observed balance or a shop claim."""

from collections import Counter, defaultdict
from datetime import timedelta

from core.planners.daily_budget import local
from core.planners.drop_cost import EPS, credit


class Exchanges:
    """Account separately for each event, shop stock and each game day's spend cap."""

    def __init__(self, policy, offers, today, days):
        self.reserve = policy.growth_event_reserve
        self.limits = [policy.growth_event_limit] * len(days)
        self.limits[0] = max(0, self.limits[0] - today["event"])
        self.offers = offers
        self.stock = {k: v["activity"]["stock"] for k, v in offers.items()}
        self.wallet = Counter()
        self.packs = defaultdict(Counter)

    def eligible(self, finish):
        # One representative per material unit keeps XP packs unambiguous.
        offers = {}
        for name, source in self.offers.items():
            row = source["activity"]
            if self.stock[name] and finish < local(row["shop_end"]) - timedelta(minutes=1):
                key = (row["id"], source.get("unit", name))
                if key not in offers:
                    offers[key] = (name, {**source, "activity": {**row, "stock": self.stock[name]}})
        return dict(offers.values())

    def apply(self, option, day, index, count, gaps, cover, offers):
        cid = option.get("activity_id")
        if not cid or not offers or not option.get("gain"):
            return
        # Backwards placement can earn coins on a later day than the next
        # task. Never borrow from the future or share a coin between events.
        self.wallet[cid, day] += count * min(99, option["gain"])
        balance = min(self.limits[day], self.wallet[cid, day] - self.reserve)
        priced = {k: n for k, n in gaps.items() if k in cover.unit and n > EPS}
        # Keep the existing small knapsack bound even for very long forecasts.
        funded = credit(priced, offers, cid, min(99, balance), cover)
        for name, source in offers.items():
            row = source["activity"]
            key = source.get("unit", name)
            if row["id"] != cid or key not in funded:
                continue
            n = funded[key] // (row["pack"] * source.get("multiplier", 1))
            cost = n * row["price"]
            self.stock[name] -= n
            self.limits[day] -= cost
            self.wallet[cid, day] -= cost
            self.packs[index, day][name] += n
            gaps[key] -= funded[key]
