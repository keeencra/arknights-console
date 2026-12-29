"""Return only edits owned by this role, device, slot and original cultivation revision."""

from datetime import timedelta

from core.automation import (
    growth_rest,
    growth_supply,
    income_live,
    production_journal,
    production_staff,
    rotation,
)
from core.automation.shop_screen import require
from core.planners.income_budget import shift
from core.planners.monthly_card import BEIJING_TZ, game_date


def due(s, seconds, message):
    now = rotation.utc_now()
    return growth_rest._schedule(s, now + timedelta(seconds=max(60, seconds)), message)


def next_shift(s, message):
    now = rotation.utc_now().astimezone(BEIJING_TZ)
    return growth_rest._schedule(s, shift(now) + timedelta(hours=8), message)


def finish(s, message):
    if not s.account.autopilot.daily.growth_multi:
        return message
    account, data = s.account, s.ledger.data_dir
    revision = growth_supply.revision(account, data, rotation.utc_now())
    records = production_journal.state(account, data, revision=revision)
    if not records:
        return message
    day = game_date()
    while records:
        s.authorize()
        require(not s.pending and game_date() == day and not s.finish_requested(), "暂停恢复，保留原计划待核实。")
        if not s.remaining:
            return due(s, 60, "已达本轮提交上限，下一轮继续恢复原生产计划")
        usage = s.ledger.daily_usage(account, day)
        key = s.growth_binding["income"]
        before = s.verified_count
        with production_journal.restoration(account, revision, records, key):
            changed, _ = production_staff.restore(s, {"revision": revision}, usage, records)
            if not changed:
                room = next((r for r, item in records.items() if "current" in item), None)
                if not room:
                    return next_shift(s, "等待原班组恢复心情，下一班重新核实")
                item = records[room]
                i = int(room[-1])
                if i in usage["base"].get("restore_rooms", ()):
                    return next_shift(s, f"{room} 已达本班恢复上限")
                actual = income_live.inspect(s, i, item["current"])
                require(actual["station"] == i and actual["product"] == item["current"],
                        f"{room} 已被调整，保留原计划待核实。")
                if actual["queue"] and actual["remaining"]:
                    return due(s, actual["remaining"], f"{room} 尚有在制订单，完工后复核原计划")
                require(not actual["queue"] and actual.get("refill_off") is True,
                        f"{room} 有在制订单或自动补货状态不明，不覆盖原计划。")
                if actual["ready"]:
                    require(actual["ready"] == item.get("batch"),
                            f"{room} 的待收成品与本轮生产回执不符，保留原计划待核实。")
                    if i in usage["base"].get("harvest_rooms", ()):
                        return next_shift(s, f"{room} 已达本班收货上限")
                    job = {"kind": "harvest", "product": item["current"], "station": i,
                           "quantity": actual["ready"], "gold": 0, "income": 0}
                else:
                    require(actual["idle"], f"{room} 未核实空闲，不覆盖原计划。")
                    job = {"kind": "restore", "product": item["original"], "station": i, "quantity": 1,
                           "previous": item["current"], "gold": 0, "income": 0}
                require(income_live.apply(s, job), f"{room} 恢复未提交。")
        require(s.verified_count > before and not s.pending, "未能核对原计划恢复回执。")
        remaining = production_journal.state(account, data, revision=revision)
        require(remaining != records, "原计划回执未配对，停止重复提交。")
        records = remaining
    return message + "已核实恢复本次调整的生产配方和班组。"
