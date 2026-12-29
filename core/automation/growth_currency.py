"""Only fund a currently purchasable pack, with one verified replay per claim."""

import json
from datetime import UTC, datetime, timedelta

from core.automation import activity_policy
from core.automation.growth_resources import RED_PRICES
from core.planners.currency import AP, choose

LABELS = {"red": "红票", "event": "活动币"}


def stages(p, kind, job=None):
    if not (p.growth_special and p.growth_resources and p.material_mode == "growth"):
        return []
    if kind == "red" and p.growth_red_items and p.growth_red_runs:
        return [{"stage": k, "cost": AP[k][0], "gain": AP[k][1]} for k in p.growth_red_stages]
    if kind == "event" and p.growth_event_items and p.growth_event_runs:
        return [row.model_dump() for row in p.growth_event_stages]
    if (kind == "event" and p.growth_activity and p.growth_event_runs
            and job and activity_policy.matches(p, job)):
        return job["activity"]["stages"]
    return []


def remaining(p, kind, usage):
    own = getattr(p, f"growth_{kind}_runs") - usage.get(kind + "_runs", 0)
    return max(0, min(own, usage.get("growth_left", own)))


def targets(p, kind, usage):
    options = stages(p, kind)
    if not options:
        return []
    routes = "、".join(f"{r['stage']}（{r['cost']} 理智，预计 {r['gain']} {LABELS[kind]}）"
                      for r in options)
    return [
        f"{LABELS[kind]}不足才刷{'（按开放日筛选）' if kind == 'red' else ''} · {routes}",
        (f"今日还可刷 {remaining(p, kind, usage)} 场，单场 ≤ {p.sanity_cost_limit} 理智，"
         f"保留 {p.sanity_reserve} 理智。"),
    ]


def _int(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def valid_quote(p, job, q, usage):
    if not isinstance(q, dict) or q.keys() != {"price", "pack", "balance", "stock", "expiry"}:
        return False
    kind, name = job.get("kind"), job.get("name")
    if not (
        (kind == "red" and name in p.growth_red_items or kind == "event" and activity_policy.matches(p, job))
        and _int(job.get("gap"), 1, 999_999_999 if name == "龙门币" and p.growth_activity else 999_999)
        and _int(q["pack"], 1, min(9999, job["gap"]))
        and _int(q["price"], 1, 50000) and _int(q["balance"], 0, 9999999)
        and job.get("reserve") == getattr(p, f"growth_{kind}_reserve")
        and job.get("budget") == getattr(p, f"growth_{kind}_limit") - usage[kind]
        and q["price"] <= job["budget"] and job["reserve"] + q["price"] <= 9999999
    ):
        return False
    if kind == "red":
        return (
            job.get("event") == job.get("shop") == q["expiry"] == ""
            and q["price"] == job.get("price_limit") == RED_PRICES[name] and q["pack"] == 1
            and (_int(q["stock"], 0, 0) if name == "芯片助剂" else _int(q["stock"], 1, 4))
        )
    try:
        return (
            q["price"] <= p.growth_event_price == job.get("price_limit")
            and _int(q["stock"], 1, 9999)
            and activity_policy.card(job, q["price"], q["pack"], q["stock"], q["expiry"])
            and datetime.fromisoformat(q["expiry"]) > datetime.now(UTC) + timedelta(minutes=1)
        )
    except (TypeError, ValueError, OverflowError):
        return False


def gap(job, quote):
    return max(0, quote["price"] + job["reserve"] - quote["balance"])


def time_for_battle(quote):
    # The stage reader waits up to 60 x 8 seconds before navigation and payment.
    return not quote["expiry"] or datetime.fromisoformat(quote["expiry"]) > (
        datetime.now(UTC) + timedelta(minutes=10)
    )


def select(p, usage, kind, missing, before=999, *, job=None, quote=None):
    options = stages(p, kind, job)
    if p.growth_penguin and job and "observed_gains" in job:
        corrected = job["observed_gains"]
        if not isinstance(corrected, dict):
            return None
        # Keep only stages from the approved catalog. The ledger rebuilds
        # the entire job (including estimates) before spending or dosing.
        manual = kind == "event" and not job.get("activity")
        expiry = (quote or {}).get("expiry") if manual else ""
        options = [row.copy() for row in options]
        for row in options:
            entry = corrected.get(row["stage"])
            if isinstance(entry, dict) and entry.get("expiry") == expiry and (not manual or expiry):
                gain = entry.get("gain")
                if type(gain) not in (float, int) or not 0 < gain <= 9999:
                    return None
                row["gain"] = gain
    runs = remaining(p, kind, usage)
    available = before - p.sanity_reserve
    if p.growth_penguin and kind == "event" and job and "economy" in job:
        from core.planners.drop_cost import top_up

        # A lower live sanity balance must not authorize a more expensive
        # substitute. Wait for the costed first run, or replan the supply.
        economy = job["economy"]
        if (not isinstance(economy, dict) or type(economy.get("alternative")) not in (float, int)
                or not isinstance(economy.get("co_drops"), dict)
                or not all(type(n) in (float, int) and 0 <= n <= 99 for n in economy["co_drops"].values())):
            return None
        planned = top_up(options, missing, runs, 999, economy["co_drops"])
        if not planned or planned[0] >= economy["alternative"]:
            return None
        return planned[1] if planned[1]["cost"] <= available else None
    return choose(options, missing, runs, available)


def allowed(p, usage, target, f):
    if f.keys() != {
        "action", "job", "scan", "templates", "game_day", "quote", "gap", "stage", "cost",
        "before", "difficulty", "method", "quantity",
    }:
        return False
    job, quote = f["job"], f["quote"]
    if not (
        f["action"] == "farm" and f["method"] == "auto_deploy" and f["difficulty"] == "normal"
        and f["stage"] == target and _int(f["quantity"], 1, 1)
        and _int(f["cost"], 1, p.sanity_cost_limit) and _int(f["before"], f["cost"] + p.sanity_reserve, 999)
        and isinstance(job, dict) and valid_quote(p, job, quote, usage)
        and time_for_battle(quote)
        and _int(f["gap"], 1, 9999999) and f["gap"] == gap(job, quote)
    ):
        return False
    choice = select(p, usage, job["kind"], f["gap"], f["before"], job=job, quote=quote)
    return bool(choice and choice["stage"] == target and choice["cost"] == f["cost"])


def settled(target, f, e):
    # Never compare a real gain against the planning estimate. Re-read the same
    # offer and reject changes to anything except the balance.
    if not isinstance(e, dict) or not _int(e.get("balance"), f["quote"]["balance"] + 1, 9999999):
        return False
    expected = {
        "kind": f["job"]["kind"], "name": f["job"]["name"], "action": "farm",
        "stage": target, "stars": 3, "after": f["before"] - f["cost"], "home": True,
        "quote": f["quote"] | {"balance": e["balance"]}, "balance": e["balance"],
        "gain": e["balance"] - f["quote"]["balance"],
    }
    return target == f["stage"] and json.dumps(e, sort_keys=True) == json.dumps(expected, sort_keys=True)


def record(usage, f, e, manual):
    kind = f["job"]["kind"]
    if (
        kind not in LABELS or not _int(f["cost"], 1, 99) or not _int(f["quantity"], 1, 1)
        or not manual and not settled(f["stage"], f, e)
    ):
        raise ValueError("刷币作战回执异常。")
    key = kind + "_runs"
    usage[key] = usage.get(key, 0) + 1


def farm(s, templates, facts, quote, usage):
    """Submit at most one replay. A changed quote leaves the claim pending."""
    from core.automation import growth_currency_battle, growth_shop
    from core.automation.shop_screen import require

    p, job = s.account.autopilot.daily, facts["job"]
    kind = job["kind"]
    missing = gap(job, quote)
    s.log(f"[{s.account.name}] {job['name']}每份 {quote['pack']} 件，价格 {quote['price']}，"
          f"余额 {quote['balance']}，保留 {job['reserve']}，还缺 {missing} {LABELS[kind]}。")
    if not remaining(p, kind, usage):
        if p.growth_sanity:
            from core.automation.growth_rest import reset

            reset(s, f"{LABELS[kind]}刷取或培养作战已达今日上限")
        return f"{LABELS[kind]}仍缺 {missing}，已达今日刷取上限。"
    if not time_for_battle(quote):
        return "距关店不足十分钟，停止刷币。"
    s.ledger.bind_currency_quote(s.account, facts, quote)
    available = 999
    previous_stages = set()
    while choice := select(p, usage, kind, missing, available, job=job, quote=quote):
        stage = choice["stage"]
        require(stage not in previous_stages, "理智或选关结果反复变化，停止补币。")
        previous_stages.add(stage)
        facts.update(action="farm", stage=stage, cost=choice["cost"], quote=quote, gap=missing,
                     quantity=1, method="auto_deploy", difficulty="normal")
        result = growth_currency_battle.run(s, templates, stage, facts)
        if type(result) is int:
            # The detail page provides the authoritative balance before submission.
            require(not s.pending and 0 <= result <= 999,
                    "未核实当前理智，停止补币。")
            available = result
            continue
        require(s.pending, "缺少本场刷币提交记录。")
        current = growth_shop.quote(s, job)
        actual = current["balance"] - quote["balance"]
        require(actual > 0 and current == quote | {"balance": current["balance"]},
                "战后未确认到账或商品信息变化，请人工核对刷币结果。")
        s.verified(dict(result, action="farm", kind=kind, name=job["name"], home=True,
                        quote=current, balance=current["balance"], gain=actual))
        s.log(f"[{s.account.name}] {stage} 三星，实收 {actual} {LABELS[kind]}，余额 {current['balance']}。")
        return current
    if p.growth_sanity:
        from core.automation.growth_rest import recovery

        cost = facts["cost"] if "economy" in job else min(r["cost"] for r in stages(p, kind, job))
        recovery(s, available, getattr(s, "growth_capacity", 999), cost,
                 source=kind, stage=facts.get("stage"), origin=facts.copy())
    return f"{LABELS[kind]}仍缺 {missing}，保留 {p.sanity_reserve} 理智后不足一场。"
