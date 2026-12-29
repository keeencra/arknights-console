"""One missing dualchip or one finite shop pack at a time, settled by a fresh inventory."""

import json
from collections import Counter
from datetime import UTC, datetime, timedelta

from core.automation import activity_policy, growth_calendar, growth_currency
from core.automation.growth_resources import RED_PRICES
from core.automation.safety import SafetyViolationError
from core.planners.monthly_card import game_date
from core.planners.training import item_name

STEP = "growth_special"
LABELS = {"factory": "制造", "red": "采购凭证兑换", "event": "活动币兑换"}


def targets(p, usage):
    lines = []
    if p.growth_factory:
        left = max(0, p.growth_factory_limit - usage["factory"])
        if left:
            stations = "、".join(map(str, p.growth_factories)) if p.growth_multi else p.growth_station
            lines.append(f"制造站 {stations} · 今日还可制造 {left} 件双芯片，空闲且有进驻才生产")
    if p.growth_red_items:
        left = max(0, p.growth_red_limit - usage["red"])
        names = "、".join(f"{name}（{RED_PRICES[name]}）" for name in p.growth_red_items)
        if any(RED_PRICES[name] <= left for name in p.growth_red_items):
            lines.append(f"采购凭证 · {names} · 今日还可花 {left}，保留 {p.growth_red_reserve}")
            lines.extend(growth_currency.targets(p, "red", usage))
    if p.growth_activity:
        lines.append("按掉落和兑换收益比较限时与常规关卡" if p.growth_penguin
                     else "同优先级优先已核实的限时普通关，结束后恢复常规关卡")
        if p.growth_event_limit:
            left = max(0, p.growth_event_limit - usage["event"])
            runs = max(0, p.growth_event_runs - usage.get("event_runs", 0))
            lines.append(f"活动限量材料每份 ≤ {p.growth_event_price}，今日还可花 {left}，"
                         f"保留 {p.growth_event_reserve} 活动币，最多再补币 {runs} 场")
    if p.growth_event_items:
        left = max(0, p.growth_event_limit - usage["event"])
        if left:
            lines.append(
                f"{p.growth_event_name} · {p.growth_shop_name} · {'、'.join(p.growth_event_items)}"
                f" · 每份 ≤ {p.growth_event_price} 活动币，今日还可花 {left}，保留 {p.growth_event_reserve}"
            )
            lines.extend(growth_currency.targets(p, "event", usage))
    if lines and (p.growth_red_runs or p.growth_event_runs):
        lines.append("每场回店核对实收，够一份就停刷并兑换。作战、兑换和制造各占一次提交额度。")
    if lines:
        lines.append("只补本号缺口，每次一件或一份，整包超出缺口不买，每笔回仓验货")
    return lines


def relevant(supply):
    # A configured source is not itself a reason to visit a shop.
    return bool(supply["item_ids"].keys() & supply["special_sources"].keys())


def _held_parts(supply, counts, product):
    """Keep direct ingredients and only the unfilled dualchips ahead of this order."""
    held, spent = Counter(), Counter()
    for order in supply["orders"]:
        held.update(order["item_costs"])
    for order in supply["orders"]:
        for key, amount in order["item_costs"].items():
            if key not in supply["dual_parts"]:
                continue
            available = max(0, counts[item_name(key)] - spent[key])
            spent[key] += amount
            missing = amount - min(available, amount)
            if missing and key == product:
                return held
            for part, qty in supply["dual_parts"][key].items():
                held[part] += qty * missing
    raise SafetyViolationError("未找到与制造任务相符的双芯片缺口。")


def next_job(p, supply, report, counts, usage):
    """The same function selects a job before navigation and under BEGIN IMMEDIATE."""
    if not (p.growth_special and p.growth_resources and p.material_mode == "growth"):
        return None
    for row in report["training"].get("special", []):
        name, kind = row["name"], row["kind"]
        job = {**row, "product_before": counts[name]}
        if kind == "factory":
            if not p.growth_factory or usage[kind] >= p.growth_factory_limit:
                continue
            key = supply["item_ids"][name]
            recipe = supply["dual_parts"][key]
            parts = {item_name(k): n for k, n in recipe.items()}
            stock = {k: counts[k] for k in parts}
            held = _held_parts(supply, counts, key)
            if all(stock[item_name(k)] >= n + held[k] for k, n in recipe.items()):
                station = report.get("factory_station") if p.growth_multi else None
                return {**job, "station": station or p.growth_station, "parts": parts, "stock": stock}
        elif kind == "red" and name in p.growth_red_items and not report.get("red_wait"):
            budget = p.growth_red_limit - usage[kind]
            if budget >= RED_PRICES[name]:
                return {
                    **job, "price_limit": RED_PRICES[name], "budget": budget,
                    "reserve": p.growth_red_reserve, "event": "", "shop": "",
                }
        elif kind == "event" and p.growth_activity:
            budget = p.growth_event_limit - usage[kind]
            if activity_policy.matches(p, job) and budget >= job["activity"]["price"]:
                return {**job, "price_limit": p.growth_event_price, "budget": budget,
                        "reserve": p.growth_event_reserve}
        elif kind == "event" and name in p.growth_event_items:
            budget = p.growth_event_limit - usage[kind]
            if budget > 0:
                return {
                    **job, "price_limit": p.growth_event_price, "budget": budget,
                    "reserve": p.growth_event_reserve, "event": p.growth_event_name,
                    "shop": p.growth_shop_name,
                }
    return None


def _integer(n, low, high):
    return type(n) is int and low <= n <= high


def _same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def allowed(p, usage, target, f):
    """Check the actual bill against the named source, not just its displayed price."""
    if f.get("action") == "farm":
        return growth_currency.allowed(p, usage, target, f)
    job = f.get("job")
    if not isinstance(job, dict) or job.get("name") != target:
        return False
    kind = job.get("kind")
    base = {"job", "quantity", "cost", "templates", "game_day", "scan"}
    qty, cost = f.get("quantity"), f.get("cost")
    cap = 999_999_999 if target == "龙门币" and p.growth_activity else 999_999
    if not _integer(job.get("gap"), 1, cap) or not _integer(qty, 1, job["gap"]):
        return False
    if kind == "factory":
        return (
            f.keys() == base and p.growth_factory and qty == 1 and _integer(cost, 0, 0)
            and usage[kind] < p.growth_factory_limit and type(job.get("station")) is int
            and job["station"] in (p.growth_factories if p.growth_multi else [p.growth_station])
        )
    base.update(("before", "remaining"))
    before, left = f.get("before"), f.get("remaining")
    if not _integer(before, 1, 9999999) or not _integer(cost, 1, before):
        return False
    if kind == "red":
        return (
            f.keys() == base and target in p.growth_red_items and qty == 1
            and cost == RED_PRICES[target] and cost + usage[kind] <= p.growth_red_limit
            and before - cost >= p.growth_red_reserve
            and (_integer(left, 0, 0) if target == "芯片助剂" else _integer(left, 1, 4))
        )
    if kind != "event" or not activity_policy.matches(p, job) or f.keys() != base | {"expiry"}:
        return False
    try:
        expiry = datetime.fromisoformat(f["expiry"])
        return (
            expiry > datetime.now(UTC) + timedelta(minutes=1)
            and _integer(left, 1, 9999) and cost <= p.growth_event_price
            and activity_policy.card(job, cost, qty, left, f["expiry"])
            and cost + usage[kind] <= p.growth_event_limit and before - cost >= p.growth_event_reserve
        )
    except (TypeError, ValueError, OverflowError):
        return False


class RedClosed(Exception):
    """The one current red pack needs a top-up on a closed AP day."""


class OfferDeferred(Exception):
    """A confirmed unavailable pack was removed from this account's candidates."""


def apply_wait(p, supply, report, counts, usage, proof):
    if proof is None:
        return
    job, quote = proof
    closure = growth_calendar.red_closure(report)
    if (not closure or not job or job["kind"] != "red"
            or not _same(next_job(p, supply, report, counts, usage), job)
            or not growth_currency.valid_quote(p, job, quote, usage)
            or not growth_currency.gap(job, quote)):
        raise SafetyViolationError("红票余额、兑换缺口或 AP 开放状态变化，须重新核对。")
    report["red_wait"] = True
    report["deferred"].append(closure)


def claim_report(db, owner, day, p, scan, supply, usage):
    from core.automation import material_policy

    report = material_policy.analyze(p, scan["choices"], scan["counts"], supply,
                                     closed=growth_calendar.closed(db, owner, day), db=db, owner=owner,
                                     spent=usage["event"])
    # A skipped red job must be justified on this exact one-use scan. The
    # replacement may also have a separate currency_quote (event farming).
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_red_wait'").fetchone():
        row = db.execute("SELECT details FROM growth_red_wait WHERE owner=? AND scan=?",
                         (owner, scan["token"])).fetchone()
        if row:
            apply_wait(p, supply, report, scan["counts"], usage, json.loads(row[0]))
    return report


def consume(db, owner, day, p, target, f, supply, choices, usage):
    from core.automation import material_policy

    scan = material_policy.require_scan(db, owner, day, f.get("templates"), f.get("scan"), choices)
    report = claim_report(db, owner, day, p, scan, supply, usage)
    expected = next_job(p, supply, report, scan["counts"], usage)
    if (p.growth_multi and expected and expected["kind"] == "factory" and (
        report.get("factory_station") != expected["station"]
        or not any(r["product"] == expected["name"] and r["station"] == expected["station"]
                   and r.get("idle") is True and r.get("refill_off") is True
                   for r in supply.get("income", {}).get("rooms", ()))
    )):
        raise SafetyViolationError("未复核多站排产选定的空闲双芯片站和配方。")
    farming = f.get("action") == "farm"
    if not expected or not _same(expected, f["job"]) or (not farming and target != expected["name"]):
        raise SafetyViolationError("制造或兑换与当次库存、优先级、授权来源或额度不符。")
    if farming:
        if expected["kind"] == "red" and growth_calendar.red_closure(report):
            raise SafetyViolationError("AP 关卡未开放，不能刷取红票。")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='currency_quote'"
        ).fetchone()
        quote = exists and db.execute(
            "SELECT details FROM currency_quote WHERE owner=? AND scan=?", (owner, scan["token"]),
        ).fetchone()
        if not quote or quote[0] != json.dumps([expected, f["quote"]], sort_keys=True):
            raise SafetyViolationError("未核实与当次库存对应的商店报价及余额。")
    db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))


def settled(target, f, e):
    if f.get("action") == "farm":
        return growth_currency.settled(target, f, e)
    job = f["job"]
    expected = {
        "kind": job["kind"], "name": target, "quantity": f["quantity"], "cost": f["cost"],
        "product_after": job["product_before"] + f["quantity"], "home": True,
    }
    if job["kind"] == "factory":
        expected["station"] = job["station"]
        expected["stock"] = {k: job["stock"][k] - n for k, n in job["parts"].items()}
        if isinstance(e, dict) and "production_seconds" in e:
            if not _integer(e["production_seconds"], 1, 600):
                return False
            expected["production_seconds"] = e["production_seconds"]
            if "production_team" in e:
                team = e["production_team"]
                if not (isinstance(team, list) and 1 <= len(team) <= 3
                        and all(isinstance(n, str) and 0 < len(n) <= 30 for n in team)
                        and team == sorted(set(team))):
                    return False
                expected["production_team"] = team
    else:
        expected["after"] = f["before"] - f["cost"]
    return _same(e, expected)


def record(usage, f, e, manual):
    if f.get("action") == "farm":
        return growth_currency.record(usage, f, e, manual)
    job = f["job"]
    kind, cost = job["kind"], f["cost"]
    if not manual and not settled(job["name"], f, e):
        raise ValueError("专项补缺回执异常。")
    if kind == "factory" and _integer(cost, 0, 0) and _integer(f["quantity"], 1, 1):
        usage["factory"] += 1
    elif kind in ("red", "event") and _integer(cost, 1, 50000):
        usage[kind] += cost
    else:
        raise ValueError("专项补缺扣费记录异常。")


def execute(s, *, linked_counts=None, red_wait=None):
    from core.automation import daily_policy, depot, growth_factory, growth_shop, sanity_screen
    from core.automation.session import ActionBlocked

    p = s.account.autopilot.daily
    day = game_date()
    templates, icons, choices, supply = depot.prepare(s)
    counts = linked_counts if linked_counts is not None else depot.observe(s, templates, icons, supply)
    completed = Counter()
    previous = quote = None
    stop_reason = ""
    while True:
        token, report, message = depot.register(s, day, counts, choices, supply, red_wait=red_wait)
        usage = daily_policy.special_usage(p, s.ledger.daily_usage(s.account, day))
        apply_wait(p, supply, report, counts, usage, red_wait)
        job = next_job(p, supply, report, counts, usage)
        if not job or not s.remaining or s.finish_requested():
            break
        facts = {"job": job, "scan": token, "templates": s.daily_digest, "game_day": day}
        kind, name = job["kind"], job["name"]
        if kind == "factory":
            facts.update(quantity=1, cost=0)
            duration = growth_factory.produce(s, templates, job, facts)
            if isinstance(duration, str):
                if linked_counts is None or s.pending or not s.growth_wait:
                    raise ActionBlocked("制造站等待缺少本次托管复查依据。")
                return counts, duration
            evidence = {"station": job["station"]}
            if duration is not None:
                evidence["production_seconds"] = duration
                room = supply.get("staff", {}).get("rooms", {}).get(f"制造站{job['station']}", {})
                if room.get("staff") and room.get("efficiency") is not None:
                    # Only a matching field scan identifies the current crew.
                    evidence["production_team"] = sorted(room["staff"])
        else:
            if "activity" in job or growth_currency.stages(p, kind):
                # A just-verified balance is reusable only for the identical next job.
                if previous != job:
                    try:
                        quote = growth_shop.quote(s, job)
                    except growth_shop.SoldOut:
                        s.ledger.defer_offer(s.account, day, job, sold=True)
                        raise OfferDeferred(f"{name} 已售罄，重新分配缺口。") from None
                if not growth_currency.valid_quote(p, job, quote, usage):
                    raise ActionBlocked("无法核实本次兑换的价格、包装、期限或余额。")
                if growth_currency.gap(job, quote):
                    if "activity" in job:
                        direct = report["choice"]
                        if "economy" in job:
                            defer = not growth_currency.select(p, usage, kind, growth_currency.gap(job, quote),
                                                               job=job, quote=quote)
                        else:
                            defer = (not growth_currency.stages(p, kind, job)
                                     or not growth_currency.remaining(p, kind, usage)
                                     or direct and direct.get("event") and name in direct["drops"]
                                     and s.ledger.daily_usage(s.account, day)["combat"]["material_farm"] < p.material_runs)
                        if defer:
                            s.ledger.defer_offer(s.account, day, job)
                            raise OfferDeferred(f"{name} 余币不足，按理智成本和可用额度改查其他来源。")
                    if kind == "red" and not growth_calendar.stage_open(s, p.growth_red_stages[0]):
                        red_wait = (job, quote)
                        s.log("已核实红票不足，AP 暂未开放，先检查其他缺口。")
                        if linked_counts is not None:
                            raise RedClosed(red_wait)
                        previous = quote = None
                        continue
                    try:
                        result = growth_currency.farm(s, templates, facts, quote, usage)
                    except sanity_screen.StageClosed as exc:
                        if kind != "red" or exc.stage not in p.growth_red_stages or linked_counts is not None:
                            raise
                        growth_calendar.observe(s, day, exc)
                        counts = depot.observe(s, templates, icons, supply)
                        red_wait = previous = quote = None
                        continue
                    if isinstance(result, str):
                        stop_reason = result
                        break
                    previous, quote = job, result
                    red_wait = None
                    completed["刷取" + growth_currency.LABELS[kind]] += 1
                    counts = depot.observe(s, templates, icons, supply)
                    if linked_counts is not None:
                        return counts, f"已核实一场{growth_currency.LABELS[kind]}作战。"
                    continue
                after = growth_shop.redeem(s, templates, job, facts, expected=quote)
            else:
                after = growth_shop.redeem(s, templates, job, facts)
            evidence = {"after": after}
        previous = quote = red_wait = None
        if not s.pending:
            raise ActionBlocked("制造或兑换缺少本次提交记录。")
        # No ticket can be issued until this claim is settled, even on recovery.
        counts = depot.observe(s, templates, icons, supply)
        if kind == "factory":
            evidence["stock"] = {k: counts.get(k) for k in job["parts"]}
        evidence.update(
            kind=kind, name=name, product_after=counts.get(name), home=True,
            quantity=facts["quantity"], cost=facts["cost"],
        )
        s.verified(evidence)
        if kind == "factory":
            growth_factory.observe_room(s, job["station"], "idle")
        completed[LABELS[kind] + name] += facts["quantity"]
        if linked_counts is not None:
            return counts, f"已核实{LABELS[kind]}{name} × {facts['quantity']}。"
    if linked_counts is not None:
        return counts, stop_reason or message
    done = "、".join(f"{label} × {n}" for label, n in completed.items())
    if stop_reason:
        message = stop_reason + message
    elif report.get("red_wait"):
        message = "红票不足且 AP 暂未开放，待开放后重新核对。" + message
    elif report["training"].get("special"):
        message = "原料、每日额度或本轮提交次数不足，暂停专项补缺。" + message
    return (f"已核实{done}。" if done else "") + message
