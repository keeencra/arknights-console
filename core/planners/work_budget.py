"""Reserve real facility time and account-specific mission runs before material deadlines."""

from collections import Counter, defaultdict
from datetime import timedelta
from math import ceil

from core.planners.daily_budget import MARGIN, local, reset
from core.planners.monthly_card import game_date


def iso(at):
    return at.isoformat() if at else None


def _new(order, kind, seconds, source, count=1):
    due = order.get("deadline")
    return {"kind": kind, "name": order["operator"] + " · " + order["step"],
            "priority": order["priority"], "deadline": iso(local(due)) if due else None,
            "start": None, "finish": None, "count": count, "seconds": seconds,
            "source": source, "status": "planned" if seconds else "unknown"}


def mastery(order):
    return _new(order, "mastery", order["seconds"], "技能目录基础时间，开训后按实际倒计时复核")


def active(order, history):
    timer = history.get("active", {}).get(tuple(order["active"]))
    start, finish = timer or (None, None)
    room = history.get("rooms", {}).get("training", {})
    if start and room.get("trainee") == order["active"] and room["at"] >= start:
        finish = room["free_at"]
    task = _new(order, "mastery", ceil((finish - start).total_seconds()) if finish and start else None,
                "已付款 · 训练倒计时，到时仍须核实结训" if timer else "已付款 · 需进训练室核对倒计时")
    task.update(start=iso(start), finish=iso(finish), status="active")
    return task


def mission(order, history):
    key = tuple(order["mission"])
    pair = order["progress"]
    source = f"进度 {pair[0]}/{pair[1]}" if pair else "任务进度待核实"
    if key[2]:
        source += f" · {key[2]}"
    sample = history.get("mission", {}).get(key)
    if not sample or not pair:
        return _new(order, "mission", None, source + " · 缺少同关实测用时")
    seconds, gain, n = sample
    runs = ceil((pair[1] - pair[0]) / gain)
    return _new(order, "mission", seconds * runs,
                f"{source} · 本号 {n} 场中位耗时 {seconds} 秒，每场进度 {gain:g}，单场 {key[3]} 理智", runs)


def factory(bucket, name, history):
    count = bucket["gaps"][name]
    data = history.get("factory", {}).get(name)
    seconds, n = data or (None, 0)
    source = f"指定站同一配方 {n} 次实测，中位耗时 {seconds} 秒/件" if n else "指定站暂无该配方的实测耗时"
    row = _new({"operator": "制造", "step": name, "deadline": bucket["deadline"],
                "priority": bucket["rank"][0]}, "factory", seconds * count if seconds else None, source, count)
    row["name"] = name
    return row


def room_info(history, kind, station):
    info = history.get("rooms", {}).get(kind, {})
    return {"name": "训练室" if kind == "training" else f"制造站 {station}",
            "state": info.get("state", "unknown"), "at": iso(info.get("at")), "free_at": iso(info.get("free_at"))}


class Work:
    """Plan in cultivation order. Counts and receipts stay separate from estimates."""

    def __init__(self, p, history, today, now):
        self.p, self.history, self.now = p, history, now
        self.limits = {"factory": p.growth_factory_limit, "mission": p.module_mission_runs,
                       "training": p.training_limit}
        self.usage = defaultdict(Counter)
        self.usage[game_date(now)] = Counter(today)
        self.rooms = {}
        self.unknown = self.risk = False
        self.latest = None
        self.sanity = 0
        self.unknown_cost = False
        self.earlier = Counter()
        self.incomplete = False
        self.staff = None

    def arrange(self, supply, timeline):
        if supply.get("staff") or self.p.growth_staff:
            from core.planners.staff_budget import Rota

            self.staff = Rota(self.p, supply, self.history.get("shifted", []))
            self.staff.plan(timeline, self.history, self.now)

    def add(self, bucket, task, mission_key=None):
        room = {"mastery": "training", "factory": "factory"}.get(task["kind"])
        if room:
            self.rooms[room] = room_info(self.history, room, self.p.growth_station)
        bucket.setdefault("work", []).append((task, room, mission_key))

    @staticmethod
    def _steps(task):
        if task["kind"] == "mastery":
            return 1 if task["status"] == "active" else 2
        if task["kind"] == "mission" and not task["seconds"]:
            return 0
        return task["count"]

    def protect(self, timeline):
        """Even in an impossible plan, leave scarce daily slots for the first goal."""
        for bucket in timeline:
            for task, room, _ in bucket.get("work", ()):
                self.earlier[room or "mission"] += self._steps(task)

    def _slot(self, at, kind):
        # A start and a later collection each consume one operator step.
        if self.earlier[kind]:
            days = (reset(at) - reset(self.now)).days + 1
            used = sum(n[kind] for day, n in self.usage.items() if day <= game_date(at))
            if self.limits[kind] * days - used <= self.earlier[kind]:
                self.risk = True
                return None
        while at >= self.now:
            at = min(at, reset(at) - MARGIN)
            if at < self.now:
                break
            day = game_date(at)
            if self.usage[day][kind] < self.limits[kind]:
                self.usage[day][kind] += 1
                return at
            at = reset(at) - timedelta(days=1) - MARGIN
        self.risk = True
        return None

    def _collection(self, at):
        # The calendar ends just before 04:00. A check due exactly at reset
        # has to fit in the closing day, including its quota and safety margin.
        if at == reset(at - timedelta(seconds=1)):
            at -= MARGIN
        return self._slot(at, "training")

    def reserve(self, bucket, due):
        """Latest payment times, with one lane per authorized role and daily limits."""
        finish = due
        for task, room, key in reversed(bucket.get("work", [])):
            self.earlier[room or "mission"] -= self._steps(task)
            if task["status"] == "active":
                done = local(task["finish"]) if task["finish"] else None
                check = self._collection(finish)
                self.risk |= bool(done and check and done > check)
                self.unknown |= not done or done <= self.now
                continue
            count, duration = task["count"], task["seconds"]
            limit = finish
            if not duration:
                self.unknown = True
                if key:
                    self.unknown_cost = True
                    continue
            if room:
                info = self.rooms[room]
                if info["state"] == "unknown" or info["state"] == "busy" and not info["free_at"]:
                    self.unknown = True
                    task["status"] = "unknown"
            if key:
                self.sanity += key[3] * count
            if room == "training":
                finish = self._collection(finish) or self.now
            slots = []
            per_unit = timedelta(seconds=(duration or 0) // count)
            for _ in range(count):
                start = self._slot(finish - per_unit, room or "mission")
                if start is None:
                    self.risk = True
                    self.incomplete = True
                    if not slots:
                        finish = limit
                    break
                slots.append(start)
                finish = start
            slots.reverse()
            if room and info["state"] == "busy":
                if info["free_at"] and local(info["free_at"]) > finish:
                    task["source"] += " · 预计空闲晚于最晚开工"
                    self.risk = True
                    task["status"] = "risk"
                    slots.clear()
                elif not info["free_at"]:
                    slots.clear()
            if len(slots) != count and (task["status"] == "planned" or self.incomplete):
                task["status"] = "risk"
            if slots:
                task["start"] = iso(slots[0]) if duration else None
                task["finish"] = iso(slots[-1] + per_unit) if duration and len(slots) == count else None
                bucket.setdefault("reservations", []).append((task, key, slots))
                self.latest = min(self.latest, finish) if self.latest else finish
        return finish

    def book(self, groups, cal):
        """Charge mission sanity separately from material-run limits, without creating a stage grant."""
        days = {game_date(day.start): day for day in cal.days}
        for index, (bucket, _) in enumerate(groups):
            for task, key, stamps in reversed(bucket.get("reservations", [])):
                if not key:
                    continue
                for at in stamps:
                    day = days.get(game_date(at))
                    if day:
                        day.plays.append([day.start, at, {"stage": key[2], "cost": key[3], "_mission": True,
                                                          "_bucket": index}, 1])

    def describe(self, groups, cal, notes):
        tasks = []
        days = {game_date(day.start): day for day in cal.days}
        for bucket, _ in groups:
            for task, _, _ in bucket.get("work", []):
                tasks.append(task)
                if task["status"] == "active":
                    stamp = local(task["finish"]) if task["finish"] else self.now
                    day = days.get(game_date(max(self.now, stamp)), cal.days[-1])
                    day.actions.append(f"{task['name']} · 核实结训，不重复支付")
                elif not task["start"] and not any(row[0] is task for row in bucket.get("reservations", ())):
                    cal.days[0].actions.append(task["name"] + " · 先核实进度与可用时间")
            for task, key, stamps in reversed(bucket.get("reservations", [])):
                by_day = Counter(game_date(at) for at in stamps)
                for day, n in by_day.items():
                    if day not in days:
                        continue
                    at = next(t for t in stamps if game_date(t) == day)
                    if self.staff and at == stamps[0]:
                        days[day].actions.extend(self.staff.actions(task))
                    verb = "制造" if task["kind"] == "factory" else "执行" if key else "开始训练"
                    when = f"最迟 {at:%H:%M:%S}" if task["seconds"] else "空闲且核实耗时后"
                    days[day].actions.append(f"{when} {verb} {task['name']} × {n}")
                if task["kind"] == "mastery" and task["finish"]:
                    end = local(task["finish"])
                    if game_date(end) in days:
                        days[game_date(end)].actions.append(f"{end:%H:%M} 复核 {task['name']} 结训")
        if not tasks:
            return None
        if self.unknown:
            notes.add("工时或设施空档尚未核实，按条件试排，执行前重新检查。")
        if self.risk:
            notes.add("按实测工时、基建空档和当日额度，部分步骤可能无法按期完成。")
        finishes = [t["finish"] for t in tasks]
        result = {"rooms": list(self.rooms.values()), "tasks": tasks,
                  "latest_supply": None if self.incomplete or any(not t["seconds"] for t in tasks) else iso(self.latest),
                  "finish": max(finishes) if all(finishes) and not self.risk else None}
        if self.staff:
            result["staff"] = self.staff.describe(tasks)
        return result
