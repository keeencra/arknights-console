"""A bounded backwards calendar of whole runs, followed by a forward sanity check."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.planners.monthly_card import BEIJING_TZ, game_date

TICK = timedelta(minutes=6)
MARGIN = timedelta(minutes=10)
MAX_DAYS = 90


def local(value):
    at = datetime.fromisoformat(value) if isinstance(value, str) else value
    return at.astimezone(BEIJING_TZ) if at.tzinfo else at.replace(tzinfo=BEIJING_TZ)


def reset(now):
    at = now.replace(hour=4, minute=0, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


@dataclass
class Slot:
    start: datetime
    end: datetime
    limit: int
    doses: int
    # Each entry has a distinct legal play window, including mid-day closures.
    plays: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    medicine: int = 0

    @property
    def free(self):
        return self.limit - sum(r[3] for r in self.plays if not r[2].get("_mission"))

    @property
    def spent(self):
        return sum(row[2]["cost"] * row[3] for row in self.plays)

    def describe(self, natural):
        stages = Counter()
        for _, _, option, n in sorted(self.plays, key=lambda r: r[1]):
            stages[option["stage"], option["cost"]] += n
        return {
            "day": game_date(self.start), "until": self.end.isoformat(),
            "natural": natural, "medicine": self.medicine, "spent": self.spent,
            "runs": sum(stages.values()), "actions": self.actions,
            "stages": [{"stage": k, "cost": c, "runs": n} for (k, c), n in stages.items()],
        }


class Calendar:
    """Latest legal slots are reserved first. Each receipt rebuilds the remaining plan."""

    def __init__(self, now, end, p, energy, today):
        self.now = local(now)
        self.end = min(max(end, self.now), reset(self.now) + timedelta(days=MAX_DAYS - 1))
        self.balance = energy["available"]
        self.capacity = energy["capacity"]
        self.reserve = p.sanity_reserve
        self.known = self.balance is not None and self.capacity is not None
        self.batches = sorted(
            [(local(b["expires"]), local(b["usable_from"]), b["gain"], b["count"])
             for b in energy["medicines"] if b["count"] > 0 and p.expiring_medicine],
            key=lambda b: (b[0], b[2]),
        )
        self.days = []
        start = self.now
        while start < self.end or not self.days:
            finish = min(reset(start), self.end)
            runs = min(p.sanity_runs, p.material_runs) if self.days else today["runs"]
            bottles = p.growth_medicine_limit if self.days else today["doses"]
            self.days.append(Slot(start, finish, max(0, runs), max(0, bottles)))
            start = finish

    def ticks(self, start, end):
        # Do not grant a fresh six-minute interval on either side of midnight.
        return max(0, (end - self.now) // TICK - (start - self.now) // TICK)

    def place(self, option, runs, windows):
        """Place whole runs without exceeding a day's capacity, quota or a closing window."""
        remaining = runs
        for i, start, end in reversed(windows):
            day = self.days[i]
            n = min(remaining, day.free)
            if n <= 0:
                continue
            if self.known and (i or option.get("activity_id") and end < day.end):
                # Do not price a whole event batch on the strength of one
                # affordable run. Leave overflow for a regular route.
                opening = self.capacity if i else self.balance
                natural = self.ticks(day.start, end)
                available = sorted(
                    (gain for expiry, first, gain, n in self.batches
                     if max(first, start) < min(expiry, end) and gain <= self.capacity
                     for _ in range(min(day.doses, n))), reverse=True)
                energy = max(0, opening + natural + sum(available[:day.doses]) - self.reserve)
                committed = sum(row[2]["cost"] * row[3] for row in day.plays if row[1] <= end)
                n = min(n, max(0, energy - committed) // option["cost"])
            if n:
                day.plays.append([start, end, option, n])
                remaining -= n
            if not remaining:
                break
        return runs - remaining

    def _pull(self, i, need, windows):
        """Move useful runs forward to avoid losing regeneration or a usable expiring dose."""
        day = self.days[i]
        if need <= 0 or not day.free:
            return
        for later in self.days[i + 1:]:
            for play in later.plays[:]:
                option = play[2]
                if option.get("_mission"):
                    continue
                span = windows(option, day.end).get(i)
                if not span or span[0] > day.start:
                    continue
                n = min(day.free, play[3], (need + option["cost"] - 1) // option["cost"])
                day.plays.append([*span, option, n])
                play[3] -= n
                if not play[3]:
                    later.plays.remove(play)
                need -= n * option["cost"]
                if need <= 0 or not day.free:
                    return

    def _dose(self, day, begin, end, balance, cost):
        if day.doses <= 0:
            return None
        for i, (expiry, first, gain, n) in enumerate(self.batches):
            at = max(begin, first)
            if not n or at >= min(end, expiry):
                continue
            value = balance + self.ticks(begin, at)
            if value >= cost + self.reserve or value + gain > self.capacity:
                continue
            self.batches[i] = (expiry, first, gain, n - 1)
            day.doses -= 1
            day.medicine += gain
            return at, value + gain
        return None

    def _deficit(self, index, balance):
        # Recovery after an earlier deadline cannot fund a run due before it.
        # Check cumulative costs at each cutoff while a short-lived bottle can
        # still be used, even if a later deadline has ample recovery time.
        clock = self.days[index].start
        total = shortage = 0
        for day in self.days[index:]:
            for _, end, option, n in sorted(day.plays, key=lambda play: play[1]):
                total += n * option["cost"]
                shortage = max(shortage, total + self.reserve - balance - self.ticks(clock, end))
        return shortage

    def finish(self, windows):
        """Simulate earliest payment within each reserved day and use only necessary doses."""
        rows, shortage = [], 0
        balance = self.balance
        for i, day in enumerate(self.days):
            if not self.known:
                rows.append(day.describe(None))
                continue
            clock = day.start
            future = sum(d.spent for d in self.days[i:])
            refill = self.ticks(clock, day.end)
            spill = balance + refill - self.capacity - day.spent
            self._pull(i, spill, windows)
            # If natural recovery cannot cover the remaining bill, an expiring
            # batch may require a useful run today instead of a later day.
            deficit = self._deficit(i, balance) if self.batches and day.doses else 0
            if deficit > 0 and day.doses and any(
                n and start < day.end and clock < exp <= day.end and balance + gain <= self.capacity
                for exp, start, gain, n in self.batches
            ):
                self._pull(i, min(deficit, max(0, future - day.spent)), windows)
            opening_balance = balance
            missing = 0
            for start, end, option, runs in sorted(day.plays, key=lambda r: (r[1], r[0])):
                if start > clock:
                    balance = max(balance, min(self.capacity, balance + self.ticks(clock, start)))
                    clock = start
                cost = option["cost"]
                for _ in range(runs):
                    required = cost + self.reserve
                    if required > self.capacity and balance < required:
                        missing += cost
                        continue
                    if balance < required:
                        # Use a whole bottle only when waiting alone would miss
                        # this or a subsequent planned deadline.
                        while balance < required and (
                            required - balance > self.ticks(clock, end) or deficit > day.medicine
                        ):
                            dose = self._dose(day, clock, end, balance, cost)
                            if not dose:
                                break
                            clock, balance = dose
                        wait = min(max(0, required - balance), self.ticks(clock, end))
                        if wait:
                            clock = self.now + ((clock - self.now) // TICK + wait) * TICK
                            balance += wait
                    if balance < required:
                        missing += required - balance
                        balance = self.reserve
                    else:
                        balance -= cost
            balance = max(balance, min(self.capacity, balance + self.ticks(clock, day.end)))
            natural = balance - opening_balance + day.spent - day.medicine - missing
            rows.append(day.describe(max(0, natural)))
            shortage += missing
        return rows, shortage if self.known else None
