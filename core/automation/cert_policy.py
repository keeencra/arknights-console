"""Monthly certificate allowances derived exclusively from the bound character's receipts."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import datetime

from core.automation.safety import SafetyViolationError
from core.config import AutopilotAccountPolicy
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.items import ITEMS

STEP = "cert_redeem"
YELLOW_PACKS = (
    ("寻访凭证", 1, 10),
    ("寻访凭证", 2, 18),
    ("寻访凭证", 5, 40),
    ("十连寻访凭证", 1, 70),
    ("十连寻访凭证", 2, 120),
)


def compact(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


MATERIALS = {
    compact(name): int(code[-1])
    for code, (name, group, _) in ITEMS.items()
    if group == "material" and code[-1] in "345"
}
RECORDS = {compact(name) for name, group, _ in ITEMS.values() if group == "record"}
BOOKS = {compact(name) for name, group, _ in ITEMS.values() if group == "book"}
GREEN = {
    "寻访凭证": "headhunt",
    "合成玉": "orundum",
    "招聘许可": "recruit",
    "龙门币": "lmd",
    "家具零件": "furniture",
    **dict.fromkeys(RECORDS, "exp"),
    **dict.fromkeys(BOOKS, "books"),
}


def max_tier(p: AutopilotAccountPolicy) -> int:
    return min(p.green_cert_max_tier, {"off": 0, "tier1": 1, "tier1_tier2": 2,
                                      "all": 3, "custom": 3}[p.green_cert_mode])


def green_targets(p: AutopilotAccountPolicy) -> list[str]:
    packs = "每种只换一份" if p.green_cert_quantity == "single" else "限量商品在预算内优先换完"
    limit = f"最多 {p.green_cert_count_limit} 种" if p.green_cert_count_limit else "不限种数"
    items = [k for k in p.green_cert_items if any(
        k.startswith(f"tier{t}_") for t in range(1, max_tier(p) + 1))]
    return [f"绿票最多到第 {max_tier(p)} 层，{packs}，{limit}", *items]


def allowed_green(policy: AutopilotAccountPolicy, name: str, tier: int) -> bool:
    if not 1 <= tier <= max_tier(policy):
        return False
    group = GREEN.get(name)
    if tier == 2 and MATERIALS.get(name) == 3:
        group = "t3_materials"
    elif tier == 3 and name in MATERIALS:
        group = "materials"
    return bool(group and f"tier{tier}_{group}" in policy.green_cert_items)


def selected(p: AutopilotAccountPolicy) -> bool:
    return (
        p.cert_rotation
        and p.allow_cert_redeem
        and (p.green_cert_mode != "off" or p.yellow_cert_mode == "pulls_258")
    )


def next_reset(period: str) -> str:
    year, month = map(int, period.split("-"))
    return datetime(year + (month == 12), month % 12 + 1, 1, 4, tzinfo=BEIJING_TZ).isoformat()


def matches_pack(tier: int, name: str, facts: dict) -> bool:
    if not 1 <= tier <= len(YELLOW_PACKS):
        return False
    item, units, price = YELLOW_PACKS[tier - 1]
    return (
        name == item
        and facts["tier"] == tier
        and facts["cost"] == price
        and facts["quantity"] * facts["per_pack"] == units
    )


def valid_bill(f: dict) -> bool:
    return (
        isinstance(f, dict)
        and f.get("currency") in ("green", "yellow")
        and all(
            type(f.get(k)) is int and f[k] > 0
            for k in ("tier", "quantity", "cost", "unit_price", "per_pack", "before")
        )
        and f["quantity"] * f["unit_price"] == f["cost"] <= f["before"]
        and f.get("expected") == f["before"] - f["cost"]
    )


def usage(db: sqlite3.Connection | None, owner: str, period: str) -> dict:
    """A new month selects new rows. Never clear receipts or release pending claims."""
    state = {
        "period": period,
        "resets_at": next_reset(period),
        "green_spent": 0,
        "green_paid": [],
        "yellow_tiers": 0,
        "yellow_spent": 0,
        "yellow_pulls": 0,
        "yellow_manual": False,
        "last_receipt": None,
    }
    if db is None:
        return state
    for row in db.execute(
        """SELECT target,facts,outcome,evidence,resolved_at FROM actions
           WHERE owner=? AND step=? AND game_day LIKE ?
             AND outcome IN ('verified','manual_applied') ORDER BY rowid""",
        (owner, STEP, period + "-%"),
    ):
        state["last_receipt"] = row["resolved_at"]
        f = json.loads(row["facts"])
        if not valid_bill(f) or f.get("cert_period", period) != period:
            raise ValueError("本游戏月凭证扣款记录不完整，暂停自动兑换。")
        if row["outcome"] == "verified":
            e = json.loads(row["evidence"])
            if (
                not isinstance(e, dict)
                or e.get("item") != row["target"]
                or e.get("after") != f["expected"]
                or any(e.get(k) != f[k] for k in ("currency", "tier", "before", "cost", "quantity"))
            ):
                raise ValueError("本游戏月凭证扣款与结算不符，暂停自动兑换。")
        if f["currency"] == "green":
            state["green_spent"] += f["cost"]
            state["green_paid"].append([f["tier"], row["target"]])
        else:
            if not matches_pack(state["yellow_tiers"] + 1, row["target"], f):
                raise ValueError("黄票档位回执缺失、重复或顺序不符，暂停自动兑换。")
            state["yellow_tiers"] += 1
            state["yellow_spent"] += f["cost"]
            state["yellow_pulls"] += f["per_pack"] * f["quantity"] * (10 if f["tier"] >= 4 else 1)
            if row["outcome"] == "manual_applied":
                state["yellow_manual"] = True
    return state


def has_green(p: AutopilotAccountPolicy, paid: set[tuple[int, str]], skipped=()) -> bool:
    if p.green_cert_count_limit and len(paid) >= p.green_cert_count_limit:
        return False
    return any(
        (tier, name) not in paid and (tier, name) not in skipped and allowed_green(p, name, tier)
        for tier in (1, 2, 3)
        for name in (*GREEN, *MATERIALS)
    )


def scope(p: AutopilotAccountPolicy, state: dict) -> dict:
    paid = {(tier, name) for tier, name in state["green_paid"]}
    available = has_green(p, paid)
    yellow = p.yellow_cert_mode == "pulls_258" and not state["yellow_manual"]
    return {
        **state,
        "green_left": max(0, p.max_green_spend - state["green_spent"]) if available else 0,
        "yellow_left": 258 - state["yellow_spent"] if yellow else 0,
        "green_reserve": p.green_cert_reserve,
        "yellow_reserve": p.yellow_cert_reserve,
    }


def actionable(month: dict) -> bool:
    return bool(month["green_left"] or month["yellow_left"])


def preview(account, ledger, row, day, slots, limit):
    p = account.autopilot
    periods = (
        sorted({game_date(datetime.fromisoformat(s))[:7] for s in slots}) if slots else [day[:7]]
    )
    months = [scope(p, ledger.cert_usage(account, m)) for m in periods]
    row["cert_months"] = months
    row["summary"] = "凭证商店 · 按游戏月核对已购商品与剩余档位"
    if p.max_green_spend and p.green_cert_mode != "off" and not has_green(p, set()):
        raise ValueError("绿票商品未选择或与允许的商店层级不符。")
    if not (
        p.max_green_spend
        and p.green_cert_mode != "off"
        and p.green_cert_items
        or p.yellow_cert_mode == "pulls_258"
    ):
        raise ValueError("请设置绿票商品与额度，或开启黄票整套兑换。")
    targets = []
    if any(m["yellow_left"] for m in months):
        if any(m["yellow_left"] and len(YELLOW_PACKS) - m["yellow_tiers"] > limit for m in months):
            raise ValueError("操作额度不足以完成剩余黄票档位。")
        targets.append(f"黄票整套 258 换 38 抽，另留 {p.yellow_cert_reserve} 黄票")
    if any(m["green_left"] for m in months):
        targets.extend(
            [
                f"每游戏月最多 {p.max_green_spend} 绿票，保留 {p.green_cert_reserve}",
                *green_targets(p),
            ]
        )
    row["targets"] = targets
    if targets:
        return None
    if any(m["yellow_manual"] for m in months):
        return "黄票含人工核实的扣款，本月不自动补档。绿票无剩余目标。"
    return "本游戏月已无可兑换的凭证商品或额度。"


def permits(approved: dict, current: dict) -> bool:
    return (
        approved["period"] == current["period"]
        and all(approved[key] == current[key] for key in ("green_reserve", "yellow_reserve"))
        and all(approved[key] >= current[key] for key in ("green_left", "yellow_left"))
        and all(item in current["green_paid"] for item in approved["green_paid"])
        and approved["yellow_tiers"] <= current["yellow_tiers"]
    )


def matches_slot(review: dict, row: dict, slot: str) -> bool:
    months = row.get("cert_months", [])
    return (
        len(months) == 1
        and months[0]["period"] == game_date(datetime.fromisoformat(slot))[:7]
        and any(permits(m, months[0]) for m in review.get("cert_months", []))
        and set(row["targets"]).issubset(review["targets"])
    )


def authorize(p: AutopilotAccountPolicy, state: dict, name: str, f: dict):
    """Run inside the SQLite claim transaction, after checking the live bill."""
    if not selected(p) or not valid_bill(f) or f.get("cert_period") != state["period"]:
        raise SafetyViolationError("凭证授权、游戏月或账单不符。")
    if f["currency"] == "green":
        if (
            not allowed_green(p, name, f["tier"])
            or (p.green_cert_quantity == "single" and f["quantity"] != 1)
            or (p.green_cert_count_limit and len(state["green_paid"]) >= p.green_cert_count_limit)
            or (name in ("寻访凭证", "招聘许可") and f["per_pack"] != 1)
            or (f["tier"] == 3 and f["quantity"] != 1)
            or [f["tier"], name] in state["green_paid"]
            or f["cost"] + state["green_spent"] > p.max_green_spend
            or f["expected"] < p.green_cert_reserve
        ):
            raise SafetyViolationError("绿票商品重复、未授权或突破月额度及保底。")
    elif (
        p.yellow_cert_mode != "pulls_258"
        or state["yellow_manual"]
        or not matches_pack(state["yellow_tiers"] + 1, name, f)
        or f["before"] < 258 - state["yellow_spent"] + p.yellow_cert_reserve
    ):
        raise SafetyViolationError("黄票档位、整套余额或保底不符。")
