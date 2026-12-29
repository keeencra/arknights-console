"""Replay a single quoted currency stage and keep its claim open for the balance check."""

from core.automation import activity_policy, battles, growth_currency, growth_special, sanity_policy
from core.automation.navigator import NAV_HOUSE_BTN
from core.automation.sanity_daily import StageRoute
from core.automation.sanity_screen import RESOURCE, CombatScreen, verify_detail
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.services.game_progress import recognize


def _check(s, target, facts):
    p = s.account.autopilot.daily
    require(
        s.step == growth_special.STEP and p.growth_special and p.growth_resources
        and p.material_mode == "growth" and not s.pending and s.remaining > 0
        and not s.finish_requested() and facts.get("game_day") == game_date()
        and s.daily_digest and facts.get("templates") == s.daily_digest,
        "兑换补币未获授权、已请求停止或本次演练已失效。",
    )
    job = facts.get("job")
    require(
        facts.get("action") == "farm" and isinstance(job, dict)
        and isinstance(facts.get("quote"), dict) and facts.get("scan")
        and facts.get("method") == "auto_deploy" and facts.get("difficulty") == "normal"
        and type(facts.get("quantity")) is int and facts["quantity"] == 1
        and type(facts.get("gap")) is int and facts["gap"] > 0
        and isinstance(target, str) and target == facts.get("stage")
        and type(facts.get("cost")) is int and 0 < facts["cost"] <= p.sanity_cost_limit,
        "缺少本次补币任务、报价、仓库核对记录或理智费用无效。",
    )
    kind = job.get("kind")
    prefix = target.rsplit("-", 1)[0]
    if kind == "red":
        require(
            prefix == "AP" and job.get("name") in p.growth_red_items
            and job.get("event") == job.get("shop") == "",
            "采购凭证仅允许从授权的粉碎防御关卡补充。",
        )
    else:
        require(
            kind == "event" and activity_policy.matches(p, job)
            and battles._STAGE.fullmatch(target) and battles._tier(target) == "normal"
            and prefix not in RESOURCE,
            "活动、店铺、商品或普通关授权不符。",
        )
    require(
        any(row["stage"] == target and row["cost"] == facts["cost"]
            for row in growth_currency.stages(p, kind, job)),
        "关卡或费用不在本号已确认的补币清单中。",
    )


def _home(route, detail):
    # The ledger forbids generic navigation while a claim is pending. Leave only
    # this verified detail page and have LiveSession check the UID after the tap.
    w, h = detail.frame.image.size
    menu = route.tap(detail, (round(w * NAV_HOUSE_BTN[0]), round(h * NAV_HOUSE_BTN[1])))
    require(any(t in menu.text for t in ("终端", "干员", "采购中心")), "补币作战未核实首页导航。")
    route.s.tap(menu.frame, *menu.label({"首页", "主页"}, (0, 0, 1280, 720)), wait=2)
    route.s.home()


def run(s, templates, target, facts) -> dict | int:
    """Return a receipt or the observed sanity when the route needs replanning."""
    _check(s, target, facts)
    p = s.account.autopilot.daily
    route = StageRoute(s, templates)
    event = facts["job"]["event"]
    if event:
        zone = next(row.get("zone") for row in growth_currency.stages(p, "event", facts["job"])
                    if row["stage"] == target)
        frame = battles._enter_stage(s, target, event_name=event, **({"zone": zone} if zone else {}))
        page = CombatScreen(frame, templates)
    else:
        page = route.enter(target)
    verify_detail(page, target)
    first = recognize(page.frame.lines, detail=target).get("first", {}).get(target)
    require(
        not any(t in page.text for t in (
            "未通关", "未开放", "未解锁", "已关闭", "活动已结束", "首通奖励未领取", "首次掉落未领取",
        ))
        and "首次掉落" not in page.text.replace("首次掉落已领取", "")
        and (not event or first in ("claimed", "cleared")),
        "补币关卡存在首次掉落、尚未开放或未核实活动通关记录。",
    )
    before, capacity = page.sanity()
    cost = page.cost()
    require(cost == facts["cost"], "补币关卡实际理智费用与演练不符。")
    if getattr(s, "growth_timed", False):
        s.ledger.observe_growth_energy(s.account, before, capacity)
    from core.automation.daily_policy import special_usage

    usage = special_usage(p, s.ledger.daily_usage(s.account, facts["game_day"]))
    choice = growth_currency.select(p, usage, facts["job"]["kind"], facts["gap"], before,
                                    job=facts["job"], quote=facts["quote"])
    if (not sanity_policy.affordable(p, s.step, before, cost)
            or not choice or choice["stage"] != target):
        if p.growth_sanity and p.expiring_medicine and not choice:
            battles.proxy_button(page.frame, target)
        s.growth_capacity = capacity
        _home(route, page)
        return before
    team, go = route.proxy(page, target, before, capacity, cost)
    _check(s, target, facts)
    facts["before"] = before
    s.begin(target, facts)
    page, after = route.result(team, go, target, capacity, cost)
    require(after == before - cost, "补币作战理智结算不符，保留待核实记录。")
    _home(route, page)
    return {"stage": target, "stars": 3, "after": after}
