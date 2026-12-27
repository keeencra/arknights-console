"""Seal battlefield targets during preview; the live loop only transmits their indices."""

from core.automation.session import ActionBlocked

KINDS = {
    "device": ("mechanism", "devices", "机关"),
    "card": ("device_card", "cards", "装置卡"),
    "barrier": ("roadblock", "barriers", "道路障碍物"),
    "assist": ("mechanism", "assists", "干员配合机关"),
}


def permissions(p):
    return {
        "mechanism": p.module_mechanism,
        "device_card": p.module_device_card,
        "roadblock": p.module_roadblock,
        "field_ids": list(p.module_field_ids),
        "terrain": p.module_field_terrain,
        "supply": p.module_field_supply,
        "pan_device": p.module_pan_device,
        "field_limit": p.module_field_limit,
        "reserve": p.module_field_reserve,
        "field_stages": list(p.module_field_stages),
    }


def requested(p):
    return p.module_mechanism or p.module_device_card or p.module_roadblock


def scope(p):
    kinds = "、".join(label for grant, _, label in KINDS.values() if getattr(p, "module_" + grant))
    stages = "、".join(p.module_field_stages) or "全部适用关卡"
    if p.module_field_terrain:
        kinds += "、变更场地与调度固定援军"
    if p.module_pan_device:
        kinds += "、镜头校准后操作矿道"
    if p.module_field_supply:
        kinds += "、战中取得的装置卡"
    if p.module_field_ids:
        from core.automation.module_field_plan import catalog

        stages += " · 仅限" + "、".join(
            o["name"] for o in catalog() if o["id"] in p.module_field_ids
        )
    return f"场地操作　{kinds} · {stages} · 每场最多 {p.module_field_limit} 项，使用装置后至少保留 {p.module_field_reserve} 费"


def permitted(policy, stage):
    targets = policy.get("field") or []
    if not targets:
        return True
    return (
        isinstance(targets, list)
        and 1 <= len(targets) <= policy["field_limit"]
        and (not policy.get("dynamic_camera") or bool(policy.get("calibration")))
        and (not policy["field_stages"] or stage in policy["field_stages"])
        and all(
            isinstance(a, dict)
            and a.get("kind") in KINDS
            and policy[KINDS[a["kind"]][0]]
            and (not policy.get("field_ids") or a["id"] in policy["field_ids"])
            and (not a.get("supply") or policy["supply"])
            and (not a.get("terrain") or policy["terrain"])
            and (
                not a.get("pan")
                or (
                    a["pan"] == 18
                    and stage == "16-16"
                    and policy["pan_device"]
                    and policy.get("calibration")
                    and a["id"] == "trap_270_spawnp"
                )
            )
            for a in targets
        )
    )


def bind(analysis, info, job, p, level):
    from core.automation import module_field_plan, module_tracking

    live = info["live"]
    if p.module_field_stages and analysis["stage"] not in p.module_field_stages:
        live["field_skip"] = "不在本号场地操作范围内"
        return
    if analysis.get("dynamic_camera") and not live.get("calibration"):
        live["field_skip"] = "移动镜头下必须先核实地图和两种视角"
        return
    module_field_plan.prefer_cards(analysis, info, job, p)
    targets = module_field_plan.build(analysis, info, job, p)
    if not targets:
        live["field_skip"] = "没有满足授权、费用和格位要求的目标"
        return
    view = module_tracking.camera(level)
    if not view:
        if level is not None and any(a["kind"] in ("barrier", "assist") for a in targets):
            raise ValueError("缺少地图视角，无法核对场地部署。")
        live["field_preview"] = targets
        live["field_skip"] = "缺少已核对的地图视角，仅展示候选"
        return
    width, height = analysis["width"], analysis["height"]
    if [level.get("width"), level.get("height")] != [width, height]:
        raise ValueError("场地操作的地图尺寸与关卡资料不符。")
    elevations = []
    for target in targets:
        x, y = target["location"]
        if not (type(x) is type(y) is int and 0 <= x < width and 0 <= y < height):
            raise ValueError("场地目标不在地图内。")
        elevation = level["tiles"][y][x].get("heightType", 0)
        if type(elevation) is not int or elevation not in (0, 1):
            raise ValueError("无法核实场地目标的高度。")
        elevations.append(elevation)
    live.update(
        field=targets, field_camera=view, field_size=[width, height], field_heights=elevations
    )
    if not permitted(live, analysis["stage"]):
        raise ValueError("场地操作与本次授权不一致。")


def create(stage, meta, job, p, moves):
    from core.automation import module_field, module_field_plan, module_jobs
    from core.services.combat_stats import forecasts

    record = forecasts().get(stage)
    plan = meta["plan"]
    live = plan["live"]
    if (
        not record
        or not record["analysis"].get("special")
        or not plan.get("special")
        or not p.module_special
        or not requested(p)
        or module_jobs.digest(record) != meta.get("forecast")
        or not permitted(live, stage)
        or module_jobs.encode(module_field_plan.build(record["analysis"], plan, job, p))
        != module_jobs.encode(live["field"])
    ):
        raise ActionBlocked("场地目标或作业已经变化，请重新演练。")
    return module_field.Field(live, moves)


def verify_report(policy, report):
    if not policy.get("field"):
        return True
    count = 0
    for kind, (grant, field, _) in KINDS.items():
        limit = sum(item["kind"] == kind for item in policy["field"])
        if kind == "assist" and not limit:
            continue
        if kind == "barrier":
            if report[field] > report["barrier_orders"]:
                return False
            field = "barrier_orders"
        if report[field] > limit or (report[field] and not policy[grant]):
            return False
        count += report[field]
    return (
        count <= policy["field_limit"]
        and (not count or report["frames"] >= 2)
        and (not (report["barrier_orders"] or report.get("assists")) or report["deployments"] > 0)
    )


def annotation(live):
    lines = []
    if skipped := live.get("field_skip"):
        lines.append("场地操作暂停　" + skipped)
    for a in live.get("field") or live.get("field_preview") or ():
        x, y = a["location"]
        kind = a["kind"]
        if kind == "barrier":
            detail = f"{a['name']} 覆盖道路障碍物"
        elif kind == "assist":
            detail = f"{a['name']} 配合{a['label']}"
        else:
            detail = f"{a['label']} · {a['costs']} 费"
            if a.get("supply"):
                detail += " · 战中取得后核对卡槽费用"
            if a.get("pan"):
                if live.get("view_options"):
                    detail += f" · 仅校准后右侧画面（横移 {a['pan']:+d} 格附近）"
                else:
                    detail += f" · 仅横移 {a['pan']:+d} 格并校准后"
            if a.get("requires_field") is not None:
                detail += f" · 须先核实第 {a['requires_field'] + 1} 项"
            if a.get("seconds"):
                detail += f" · 至少 {a['seconds']} 秒"
            if a["kills"]:
                detail += f" · 歼敌 ≥ {a['kills']}"
            if a.get("direction") in ("Left", "Right", "Up", "Down"):
                detail += (
                    " · 朝"
                    + {"Left": "左", "Right": "右", "Up": "上", "Down": "下"}[a["direction"]]
                )
        lines.append(f"{KINDS[kind][2]}　({x},{y}) {detail} · {a['reason']}")
    return "".join("\n" + line for line in lines)
