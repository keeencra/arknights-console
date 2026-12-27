"""Bind reviewed, one-shot field operations to a locally generated formation."""

from collections import Counter

from core.automation import module_field_tiles as tiles

# zh_CN character_table, skill_table and range_table at the combat_waves snapshot.
# The names are also MAA's Deploy keys. Never use a free-form name from a forecast.
_LABELS = {
    "trap_001_crate": "障碍物",
    "trap_002_emp": "震撼装置",
    "trap_005_sensor": "侦测器",
    "trap_006_antidr": "干扰装置",
    "trap_007_ballis": "弩炮",
    "trap_008_farm": "指挥终端",
    "trap_009_battery": "便携式补给站",
    "trap_010_frosts": "源石冰晶",
    "trap_013_blower": "源石流发生装置",
    "trap_014_tower": 'L-44"留声机"',
    "trap_015_tree": "巨蕈",
    "trap_016_peon": "罗德岛临时雇员",
    "trap_018_bomb": "轰隆隆先生",
    "trap_019_electric": "梅什科线圈",
    "trap_020_roadblock": "道路障碍物",
    "trap_022_frosts_friend": "霜星的源石冰晶",
    "trap_023_ore_friend": "爱国者的源石祭坛",
    "trap_024_npcsld": "盾卫",
    "trap_025_prison": "禁锢装置",
    "trap_037_airsup": "可移动战术机库",
    "trap_038_dsbell": "应急救治设施",
    "trap_039_dstnta": "子代",
    "trap_042_tidectrl": "涨潮控制",
    "trap_043_dupilr": "破碎支柱",
    "trap_045_dublst": "爆破装置",
    "trap_046_oxygen": "防水蚀镀膜装置",
    "trap_048_neonlamp": "城市霓虹",
    "trap_049_candle": "骑士之徽",
    "trap_050_blizzard": "暴风雪",
    "trap_056_sfsuifire": "丹田",
    "trap_062_magicstart": "“低音号”",
    "trap_064_magiccircle": "“谐振器”",
    "trap_075_bgarmn": "R-31重型动力装甲",
    "trap_076_bgarms": "R-31a重型动力装甲",
    "trap_077_rmtarmn": "R-11突击动力装甲",
    "trap_080_garage": "自走车出发点",
    "trap_081_turngear": "自走车单行道",
    "trap_086_larva": "“汲营枯枝”",
    "trap_087_allady": "阿勒黛的卫护",
    "trap_092_vgctrl": "复仇黑手",
    "trap_097_hstone": "城防路障",
    "trap_098_mire": "沼泽控制",
    "trap_103_ymdgct": "地形增伤控制",
    "trap_111_wdfarm": "街头应急储备",
    "trap_121_gractrl": "重力",
    "trap_122_stmpq": "景观喷泉",
    "trap_123_stmbot": "水汽汽水瓶",
    "trap_125_bonore": "唤血祭坛",
    "trap_126_outset": "炸弹载荷点",
    "trap_127_bldore": "沥血王座",
    "trap_134_condtr": "调谐节点",
    "trap_135_portlent": "湮灭之相",
    "trap_136_portlexi": "创生之相",
    "trap_139_dhtl": "阻流阀",
    "trap_140_dhsb": "泵站",
    "trap_146_dhdcr": "天桩",
    "trap_147_spblls": "巫术弩炮",
    "trap_159_lrcore": "核心增幅器",
    "trap_160_lrlgun": "洪流束激发器",
    "trap_161_lrcage": "枯朽祭坛",
    "trap_162_lrctrl": "十四章机制控制器",
    "trap_164_lrsiege": "振奋荣光",
    "trap_181_sgray": "结晶消除桩",
    "trap_182_sglink": "纯净结晶",
    "trap_184_vtarsn": "军工厂指令平台",
    "trap_196_cnnon": "盐坨子炮",
    "trap_211_cjgtow": "火灶",
    "trap_212_cjbtow": "废弃火灶",
    "trap_218_fttree": "树丛",
    "trap_219_fttreant": "盾与墙",
    "trap_221_ftshad": "空壳",
    "trap_227_mpweak": "弱化节点",
    "trap_229_mpcata": "冰镇饮料机",
    "trap_230_mpcatab": "加热饮料机",
    "trap_231_mpgrou": "“寒灾回响”",
    "trap_232_mpgroub": "“风雪中的影子”",
    "trap_234_mpmageb": "活性态萨卡兹术师结晶",
    "trap_235_hlnpcm": "圣徒像扮演者",
    "trap_236_hlnpcs": "圣堂射手扮演者",
    "trap_252_pckstp": "天命来袭",
    "trap_270_spawnp": "隐蔽矿道",
    "trap_271_fowstn": "严重污染设施",
    "trap_272_nomstn": "阻道岩壁",
    "trap_329_rift": "泄漏标记",
    "trap_346_msos": "紧急部署信标",
}
_BARRIER = "trap_020_roadblock"
# Engagements are part of an ordinary operator move. None of these objects
# takes a Skill/Deploy command. x-5 is the four cardinal neighbours.
_ASSIST = {
    "trap_014_tower": ("cross", "在相邻四格部署干员，持续充能争夺留声机"),
    "trap_015_tree": ("cross", "在相邻四格部署干员，利用巨蕈的防御加成"),
    "trap_038_dsbell": ("cross", "在相邻四格部署干员，激活神经损伤治疗"),
    "trap_111_wdfarm": ("attack", "干员攻击应急储备，击破后提高费用上限"),
    "trap_122_stmpq": ("cross", "相邻干员攻击地面敌人时产生纯白水汽"),
    "trap_271_fowstn": ("attack", "攻击污染设施，协助矿工脱离束缚"),
}
# DP charged by the skill (not the device's deployment cost), minimum SP wait,
# effect. The live controller additionally requires the ready icon on that tile.
_ACTIVE = {
    "trap_002_emp": (10, 5, "眩晕周边敌人"),
    "trap_005_sensor": (0, 15, "侦测周边隐匿敌人"),
    "trap_008_farm": (20, 120, "强化终端并增加部署位"),
    "trap_025_prison": (5, 25, "眩晕并重新禁锢敌人"),
    "trap_048_neonlamp": (20, 50, "扩大视野"),
    "trap_080_garage": (3, 10, "按出发方向单次发车"),
    "trap_126_outset": (10, 40, "生成反巫术变位炸弹"),
    "trap_134_condtr": (0, 0, "所有调谐节点充满且开始变奏后共同切换一次"),
    "trap_159_lrcore": (0, 0, "第二形态解除静默后启动洪流束"),
    "trap_184_vtarsn": (25, 0, "启动装备生产"),
    "trap_211_cjgtow": (0, 0, "火灶蓄满后召唤人间烟火"),
    "trap_227_mpweak": (10, 30, "降低周围敌人的双抗"),
    "trap_252_pckstp": (0, 5, "开启天命召唤"),
    "trap_270_spawnp": (0, 15, "矿工集结后由待命切换至出击"),
    "trap_346_msos": (0, 5, "避开同名干员与预留位置后呼叫固定援军"),
}
_CARDS = {
    "trap_001_crate": (5, "在保留全部来路和防线的地面格放置障碍物"),
    "trap_006_antidr": (40, "高台覆盖无人机航线"),
    "trap_009_battery": (10, "朝已部署干员补给技力"),
    "trap_016_peon": (5, "朝相邻巨蕈派遣雇员清理"),
    "trap_018_bomb": (5, "朝主要地面来路发射炸弹"),
    "trap_019_electric": (5, "覆盖主要地面路线的梅什科线圈"),
    "trap_045_dublst": (5, "朝地面出敌路线爆破，避开支柱"),
    "trap_046_oxygen": (5, "向已部署干员提供防水蚀镀膜"),
    "trap_049_candle": (5, "在无视野部署格点亮视野"),
    "trap_081_turngear": (5, "在自走车路径上朝出敌路线转向"),
    "trap_087_allady": (3, "朝已部署干员施加屏障"),
    "trap_123_stmbot": (5, "在防线附近布设水汽汽水瓶"),
    "trap_135_portlent": (5, "配合创生之相吸收攻击并转移伤害"),
    "trap_139_dhtl": (5, "隔断相连田地的病害传播"),
    "trap_140_dhsb": (10, "由后方田地向前方田地泵水"),
    "trap_161_lrcage": (5, "在近战干员前方布置枯朽祭坛"),
    "trap_181_sgray": (25, "沿主要地面路线发射净化光线"),
    "trap_182_sglink": (2, "在地面路线交汇处连接周围结晶"),
}
# These token cards start with zero stock. Their availability depends on
# supply drops, map items, or a combat event. Never treat a hidden token
# as a potential card: chapter 15 uses them for enemy PRTS intrusions.
_SUPPLY = {
    "trap_009_battery",
    "trap_016_peon",
    "trap_018_bomb",
    "trap_019_electric",
    "trap_046_oxygen",
    "trap_135_portlent",
    "trap_139_dhtl",
    "trap_140_dhsb",
}
_BEACONS = {
    "1-12": {"char_2012_typhon": "提丰"},
    "1-5": {"char_180_amgoat": "艾雅法拉", "char_391_rosmon": "迷迭香"},
    "2-5": {"char_4088_hodrer": "赫德雷", "char_4087_ines": "伊内丝"},
    "2-7": {"char_332_archet": "空弦"},
    "2-9": {"char_4193_lemuen": "蕾缪安", "char_4138_narant": "娜仁图亚"},
    "3-3": {"char_4117_ray": "莱伊"},
}
_TERRAIN = {
    "trap_001_crate",
    "trap_016_peon",
    "trap_049_candle",
    "trap_080_garage",
    "trap_081_turngear",
    "trap_139_dhtl",
    "trap_140_dhsb",
    "trap_346_msos",
}


def catalog():
    """Stable set of reviewed actions. Include neither passive scenery nor unknown IDs."""
    by_kind = {"device": _ACTIVE, "card": _CARDS, "barrier": {_BARRIER}, "assist": _ASSIST}
    return [
        {"id": code, "name": _LABELS[code], "kinds": [k for k, v in by_kind.items() if code in v]}
        for code in sorted(set().union(*by_kind.values()))
    ]


def _allowed(code, p):
    return not p or (
        (not p.module_field_ids or code in p.module_field_ids)
        and (code not in _TERRAIN or p.module_field_terrain)
    )


def _in_scope(analysis, p):
    return not p or (
        (not p.module_field_stages or analysis["stage"] in p.module_field_stages)
        and (not analysis.get("dynamic_camera") or p.module_camera_calibration)
    )


def objectives(analysis, p=None):
    if not _in_scope(analysis, p) or p and not p.module_mechanism:
        return []
    return [
        tuple(item["location"])
        for item in describe(analysis)["devices"]
        if item["kind"] == "assist" and item["available"] and _allowed(item["id"], p)
    ]


_SKIP = {
    "trap_007_ballis": "自动射击，避开前方弩箭",
    "trap_010_frosts": "周期性寒霜冲击，不可手动开启",
    "trap_013_blower": "按气流方向被动增减攻击与移速",
    "trap_022_frosts_friend": "友方冰晶自动发动寒霜冲击",
    "trap_023_ore_friend": "友方祭坛自动向周围发射脉冲",
    "trap_024_npcsld": "预设盾卫自行吸引火力",
    "trap_037_airsup": "由佣兵小队发射无人机，不受我方控制",
    "trap_038_dsbell": "相邻部署可激活治疗",
    "trap_039_dstnta": "脚本生成的敌方子代",
    "trap_042_tidectrl": "关卡脚本自动控制涨潮",
    "trap_043_dupilr": "受击倒塌，倒向取决于伤害来源，落点会强制撤退",
    "trap_050_blizzard": "关卡自动触发暴风雪",
    "trap_056_sfsuifire": "剧情阶段控制，无手动技能",
    "trap_062_magicstart": "由关卡脚本发射重整束流",
    "trap_064_magiccircle": "重整束流激活后才可部署干员，保持装置格预留",
    "trap_075_bgarmn": "自动吸收实验产物，满技力后启动",
    "trap_076_bgarms": "自动吸收实验产物，满技力后启动",
    "trap_077_rmtarmn": "自动吸收实验产物，满技力后启动",
    "trap_086_larva": "敌方自动释放污染秽蚀",
    "trap_092_vgctrl": "按关卡复仇值自动触发",
    "trap_097_hstone": "我方城防路障，保留原有阻挡",
    "trap_098_mire": "关卡自动控制沼泽状态",
    "trap_103_ymdgct": "地形增伤按位置自动结算",
    "trap_121_gractrl": "关卡脚本控制重力",
    "trap_125_bonore": "自动吸收血珀，由反巫术变位炸弹处理",
    "trap_127_bldore": "敌方自动释放血雾",
    "trap_136_portlexi": "配合湮灭之相自动释放伤害",
    "trap_139_dhtl": "预设阻流阀已建成，不撤退或重复部署",
    "trap_140_dhsb": "预设泵站自动泵水，不改变朝向",
    "trap_146_dhdcr": "由关卡脚本控制，无手动技能",
    "trap_147_spblls": "周期性发射法术弩箭，受稳固铁链影响",
    "trap_160_lrlgun": "由核心增幅器控制",
    "trap_162_lrctrl": "十四章关卡脚本控制",
    "trap_164_lrsiege": "关卡事件自动触发振奋荣光",
    "trap_196_cnnon": "自动发射溅射炮弹并传送敌人",
    "trap_212_cjbtow": "敌方火灶自动召唤饮露餐风",
    "trap_218_fttree": "树丛随场地状态变化，无手动技能",
    "trap_219_fttreant": "关卡自动控制盾与墙",
    "trap_221_ftshad": "空壳由关卡事件驱动",
    "trap_235_hlnpcm": "预置角色，不可手动出击",
    "trap_236_hlnpcs": "预置角色，不可手动出击",
    "trap_272_nomstn": "不可直接选择的岩壁，由隐蔽矿道派出矿工处理",
    "trap_329_rift": "关卡在随机可部署格生成泄漏源",
    **{
        code: "PRTS 侵入式调用的敌方单位，不能由我方部署"
        for code in (
            "trap_229_mpcata",
            "trap_230_mpcatab",
            "trap_231_mpgrou",
            "trap_232_mpgroub",
            "trap_234_mpmageb",
        )
    },
}
_DIR = tiles.DIR


def _inside(analysis, point):
    return (
        isinstance(point, list)
        and len(point) == 2
        and all(
            type(v) is int and 0 <= v < n
            for v, n in zip(point, (analysis["width"], analysis["height"]), strict=True)
        )
    )


def _describe(analysis, item, card):
    code = item["id"]
    price, wait = 0, 0
    reason = _SKIP.get(code, "未核实的装置类型")
    mode = "card" if card else "device"
    available = False
    supply = card and item["count"] == 0 and code in _SUPPLY
    if card and code in _CARDS:
        price, reason = _CARDS[code]
        available = True
    elif not card and code == _BARRIER:
        mode = "barrier"
        reason, available = "由覆盖该格的干员攻击", True
    elif not card and code in _ASSIST:
        mode = "assist"
        reason, available = _ASSIST[code][1], True
    elif not card and code in _ACTIVE:
        price, wait, reason = _ACTIVE[code]
        available = True
    stage = analysis["stage"]
    # Only the two named phase-three mine entrances can pass the hidden-preset
    # filter. Require the authored activation and the matching camera move.
    shifted = (
        stage == "16-16"
        and analysis.get("dynamic_camera")
        and not card
        and code == "trap_270_spawnp"
        and item["at"]
        == {"trap_270_spawnp#2": [26, 3], "trap_270_spawnp#3": [22, 6]}.get(item.get("alias"))
        and any(
            e["action"] == "ACTIVATE_PREDEFINED"
            and e["key"] == item["alias"]
            and e["wave"] == 3
            and not e["group"]
            for e in analysis.get("events", [])
        )
        and any(
            e["action"] == "PLAY_OPERA" and e["key"] == "move_camera" and e["wave"] == 2
            for e in analysis.get("events", [])
        )
    )
    if item.get("hidden", True) and not shifted:
        reason, available = "隐藏 · " + _SKIP.get(code, "未出现前不下令"), False
    elif card and item["count"] <= 0 and not supply:
        reason, available = "无可核实的初始卡或补给", False
    elif code == "trap_001_crate" and stage not in ("3-7", "R8-10", "17-8"):
        reason, available = "尚未核对本关障碍物放置路径", False
    elif code == "trap_080_garage" and (
        stage != "IC-7" or item.get("direction") != "RIGHT" or item.get("at") != [1, 3]
    ):
        reason, available = "未核实为单次发车模式", False
    elif code == "trap_346_msos" and stage not in _BEACONS:
        reason, available = "未核实固定援军身份", False
    elif not card and not _inside(analysis, item["at"]):
        reason, available = "格位超出地图", False
    elif (
        code in _ASSIST
        and _ASSIST[code][0] == "cross"
        and not (
            tiles._neighbours(tuple(item["at"]))
            & (
                set(map(tuple, analysis["ground"] + analysis["ranged"]))
                - set(map(tuple, analysis["special"]["reserved"]))
            )
        )
    ):
        reason, available = (
            (
                "相邻四格均不可部署，仅能等待自动维护机器激活"
                if code == "trap_038_dsbell"
                else "相邻四格均不可部署"
            ),
            False,
        )
    elif analysis.get("dynamic_camera") and (
        stage != "16-16" or card or item["at"][0] >= 12 and not shifted
    ):
        reason, available = "超出可核实的开场视角", False
    if available and supply:
        reason = "战中获得且识别到卡片后，" + reason
    if available and code in _TERRAIN:
        reason = "须授权场地变化 · " + reason
    if available and analysis.get("dynamic_camera"):
        prefix = (
            "等待右侧矿道显现，须校准镜头并核实目标格高度" if shifted else "须校准并保持开场视角"
        )
        reason = prefix + " · " + reason
    return {
        "id": code,
        "kind": mode,
        "name": _LABELS.get(code, code),
        "available": available,
        "reason": reason,
        "costs": price,
        "seconds": wait,
        **({"count": item["count"]} if card else {"location": list(item["at"])}),
    }


def describe(analysis):
    """Catalogue entries are candidates. Only build() can bind a real order."""
    special = analysis.get("special") or {}
    return {
        key: [_describe(analysis, item, key == "cards") for item in special.get(key, [])]
        for key in ("devices", "cards")
    }


def barriers(analysis, p=None):
    """Prioritise the first obstacle in each friendly escort's path."""
    if not _in_scope(analysis, p) or p and (not p.module_roadblock or not _allowed(_BARRIER, p)):
        return []
    points = {
        tuple(item["location"])
        for item in describe(analysis)["devices"]
        if item["kind"] == "barrier" and item["available"]
    }
    if not points:
        return []
    escort = {
        s["route"]
        for wave in analysis["waves"]
        for s in wave["spawns"]
        if s.get("isUnharmfulAndAlwaysCountAsKilled")
    }
    priority = {}
    for route in analysis["routes"]:
        if route["id"] in escort:
            for i, xy in enumerate(route["path"]):
                point = tuple(xy)
                priority[point] = min(priority.get(point, i), i)
    return sorted(points, key=lambda pt: (priority.get(pt, 9999), pt))


def _pressure(analysis, air):
    pressure = Counter()
    for route in analysis["routes"]:
        if route["air"] == air:
            for xy in set(map(tuple, route["path"])):
                pressure[xy] += route["count"]
    return pressure


def _placement(code, analysis, moves, posts, reserved):
    ground = set(map(tuple, analysis["ground"])) - reserved
    high = set(map(tuple, analysis["ranged"])) - reserved
    cells = ground | high
    pressure = _pressure(analysis, code == "trap_006_antidr")
    if code == "trap_001_crate":
        return tiles.crate(analysis, ground, moves, posts)
    if code == "trap_081_turngear":
        return tiles.turn(analysis, ground, pressure)
    if code in {"trap_139_dhtl", "trap_140_dhsb"}:
        return tiles.water(code, analysis, ground, high, pressure)
    trees = {
        tuple(d["at"])
        for d in analysis["special"].get("devices", [])
        if d["id"] == "trap_015_tree" and not d["hidden"]
    }
    night = any(b["key"] == "night_map_default" for b in analysis["special"].get("buffs", []))
    targets = {"trap_009_battery", "trap_046_oxygen", "trap_087_allady", "trap_161_lrcage"}
    choices = []
    for x, y in sorted(cells):
        if code == "trap_049_candle" and night:
            # Only a candidate; the actual unlit state is verified on screen.
            light_sources = analysis["ends"] + [
                d["at"] for d in analysis["special"]["devices"] if d["id"] == "trap_048_neonlamp"
            ]
            if all(abs(x - u) + abs(y - v) > 2 for u, v in light_sources):
                score = pressure[x, y] + sum(pressure[x + dx, y + dy] for dx, dy in _DIR.values())
                choices.append((-score, (x, y), "None", None))
        if code == "trap_018_bomb" and (x, y) in ground:
            score = pressure[x, y] + sum(pressure[x + dx, y + dy] for dx, dy in _DIR.values())
            choices.append((-score, (x, y), "None", None))
        if code == "trap_135_portlent" and any(
            d["id"] == "trap_136_portlexi" and not d["hidden"]
            for d in analysis["special"]["devices"]
        ):
            for i, post in enumerate(posts):
                if (
                    post["group"] == "fire"
                    and not post.get("alternatives")
                    and [x, y] in post.get("coverage", [])
                ):
                    choices.append((-pressure[x, y], (x, y), "None", i))
        if code == "trap_006_antidr" and (x, y) in high:
            score = sum(n for (u, v), n in pressure.items() if abs(x - u) + abs(y - v) <= 3)
            choices.append((-score, (x, y), "None", None))
        if code in ("trap_123_stmbot", "trap_182_sglink"):
            if code == "trap_182_sglink" and (x, y) not in ground:
                continue
            score = sum(pressure[x + dx, y + dy] for dx, dy in _DIR.values())
            choices.append((-score, (x, y), "None", None))
        for direction, (dx, dy) in _DIR.items():
            front = x + dx, y + dy
            if code == "trap_016_peon" and front in trees:
                choices.append((-1, (x, y), direction, None))
            if code == "trap_045_dublst" and front not in reserved:
                choices.append((-pressure[front], (x, y), direction, None))
            if code == "trap_181_sgray":
                score = sum(
                    pressure[x + i * dx, y + i * dy]
                    for i in range(1, max(analysis["width"], analysis["height"]))
                )
                choices.append((-score, (x, y), direction, None))
            if code not in targets:
                continue
            for i, (move, post) in enumerate(zip(moves, posts, strict=True)):
                if tuple(move["location"]) != front or post.get("alternatives"):
                    continue
                score = 1 + post["core"] + (post["group"] == "block")
                if code == "trap_161_lrcage":
                    if (
                        (x, y) in ground
                        and post["group"] == "block"
                        and _DIR.get(move["direction"]) == (-dx, -dy)
                    ):
                        choices.append((-score, (x, y), "None", i))
                else:
                    choices.append((-score, (x, y), direction, i))
    if choices:
        weight, point, direction, target = min(choices)
        if weight < 0:
            return point, direction, target
    return None


def _trigger(row, analysis):
    """Use only ordinary hostile groups expected in the skill's footprint."""
    code = row["id"]
    x, y = row["location"]
    area = None
    if code == "trap_018_bomb":
        area = {(x, y)} | {(x + dx, y + dy) for dx, dy in _DIR.values()}
    elif code in ("trap_002_emp", "trap_227_mpweak"):
        area = {(x + i, y + j) for i in range(-1, 2) for j in range(-1, 2)}
    elif code == "trap_005_sensor":
        area = {(x + i, y + j) for i in range(-3, 4) for j in range(-3, 4) if abs(i) + abs(j) <= 3}
    elif code == "trap_025_prison":
        # Range 3-15 is oriented along the archived deployment direction.
        device = next(
            d
            for d in analysis["special"]["devices"]
            if d["id"] == code and d["at"] == row["location"]
        )
        dx, dy = _DIR[device["direction"].title()]
        area = {
            (x + i * dx - j * dy, y + i * dy + j * dx)
            for i in range(4)
            for j in range(-2, 3)
            if i < 3 or abs(j) < 2
        }
    elif code == "trap_045_dublst":
        dx, dy = _DIR[row["direction"]]
        area = (
            {(x + i * dx, y + i * dy) for i in (2, 3)} if row.get("terrain") else {(x + dx, y + dy)}
        )
    elif code not in ("trap_211_cjgtow", "trap_087_allady", "trap_134_condtr", "trap_080_garage"):
        return 0
    lanes = {
        r["id"]
        for r in analysis["routes"]
        if area is None or not area.isdisjoint(map(tuple, r["path"]))
    }

    def strength(section):
        return sum(s["count"] for s in section["spawns"] if s["route"] in lanes)

    peak = max(analysis.get("sections") or analysis["waves"], key=strength)
    if not strength(peak):
        return None
    # Immediate blasts aim for the wave itself. Prepare the shield / detection early.
    lead = 2 if code in ("trap_005_sensor", "trap_087_allady") else 0
    return max(0, peak["before"] - lead)


def prefer_cards(analysis, info, job, p):
    """Reserve space only if a reviewed card can actually be added.

    A card may conflict with a fallback but never displace an original move.
    Try each unavailable type using the same planner without alternatives.
    Recompute with only the conflicting options removed and require the final
    result to retain every previous kind, ID and multiplicity.
    """
    if not (
        p.module_device_card
        and p.module_special
        and p.module_live
        and analysis.get("special")
        and info.get("special")
        and info.get("live")
        and _in_scope(analysis, p)
    ):
        return
    posts = info["live"]["posts"]
    if not any(post.get("alternatives") for post in posts):
        return
    cards = {
        row["id"]
        for row in describe(analysis)["cards"]
        if row["available"] and _allowed(row["id"], p) and (row["count"] or p.module_field_supply)
    }
    if not cards:
        return

    def plan(with_posts):
        return build(analysis, {**info, "live": {**info["live"], "posts": with_posts}}, job, p)

    current = plan(posts)
    missing = cards - {r["id"] for r in current if r["kind"] == "card"}
    if not missing or len(current) >= p.module_field_limit:
        return
    plain = plan([{**post, "alternatives": []} for post in posts])
    for code in sorted(missing):
        rows = [r for r in plain if r["id"] == code and r["kind"] == "card"]
        if not rows:
            continue
        targets = {r.get("target") for r in rows}
        cells = {tuple(r["location"]) for r in rows}
        trial = [
            {
                **post,
                "alternatives": [
                    a
                    for a in post.get("alternatives", [])
                    if i not in targets and tuple(a["location"]) not in cells
                ],
            }
            for i, post in enumerate(posts)
        ]
        updated = plan(trial)
        if not any(r["id"] == code for r in updated) or not Counter(
            r["id"] for r in current
        ) < Counter(r["id"] for r in updated):
            continue
        for old, new in zip(posts, trial, strict=True):
            if old.get("alternatives"):
                old["alternatives"] = new["alternatives"]
        current = updated


def build(analysis, info, job, p):
    """Return deterministic field targets without mutating preview or compiled job."""
    if (
        not p.module_special
        or not p.module_live
        or not analysis.get("special")
        or not info.get("special")
        or not info.get("live")
        or not _in_scope(analysis, p)
    ):
        return []
    moves = [a for a in job["actions"] if a["type"] == "Deploy"]
    posts = info["live"]["posts"]
    if not moves or len(moves) != len(posts):
        return []
    occupied = {tuple(m["location"]) for m in moves}
    occupied.update(tuple(m["location"]) for post in posts for m in post.get("alternatives", []))
    rows = []
    if p.module_roadblock:
        allowed = barriers(analysis, p)
        for actor, x, y in info["special"].get("barriers", []):
            if len(rows) >= p.module_field_limit:
                break
            if (x, y) not in allowed or (x, y) in occupied or not 0 <= actor < len(moves):
                continue
            move = moves[actor]
            rows.append(
                {
                    "kind": "barrier",
                    "id": _BARRIER,
                    "action": "Deploy",
                    "name": move["name"],
                    "actor": actor,
                    "location": [x, y],
                    "direction": move["direction"],
                    "costs": move["costs"],
                    "seconds": 0,
                    "kills": 0,
                    "label": _LABELS[_BARRIER],
                    "reason": "随原编队攻击，观察清除迹象",
                }
            )
            occupied.add((x, y))
    if p.module_mechanism:
        allowed = objectives(analysis, p)
        for actor, x, y in info["special"].get("assists", []):
            if len(rows) >= p.module_field_limit:
                break
            if (x, y) not in allowed or (x, y) in occupied or not 0 <= actor < len(moves):
                continue
            code = next(
                i["id"]
                for i in analysis["special"]["devices"]
                if i["at"] == [x, y] and i["id"] in _ASSIST
            )
            move = moves[actor]
            rows.append(
                {
                    "kind": "assist",
                    "id": code,
                    "action": "Deploy",
                    "name": move["name"],
                    "actor": actor,
                    "location": [x, y],
                    "direction": move["direction"],
                    "costs": move["costs"],
                    "seconds": 0,
                    "kills": 0,
                    "label": _LABELS[code],
                    "reason": _ASSIST[code][1],
                }
            )
            occupied.add((x, y))
    if not p.module_mechanism and not p.module_device_card:
        return rows
    guide = describe(analysis)
    if not any(
        item["available"] and item["kind"] in ("card", "device") and _allowed(item["id"], p)
        for group in guide.values()
        for item in group
    ):
        return rows
    # Match the exact ordinary-difficulty, hostile-only projection used by
    # module_tactics. Conditional branches cannot contribute to a kill gate.
    from core.automation.module_special import prepare

    original = analysis
    analysis, _ = prepare(analysis)
    reserved = set(map(tuple, analysis["special"]["reserved"])) | occupied
    cap = min(analysis["max_dp"], analysis["special"]["dp_cap"])
    used = set()
    for item in guide["devices"] + guide["cards"]:
        code, kind = item["id"], item["kind"]
        if len(rows) >= p.module_field_limit:
            break
        if (
            not item["available"]
            or kind not in ("device", "card")
            or not _allowed(code, p)
            or code in used
            or (item["costs"] and item["costs"] + p.module_field_reserve > cap)
        ):
            continue
        row = {
            "kind": kind,
            "id": code,
            "label": item["name"],
            "name": item["name"],
            "costs": item["costs"],
            "seconds": item["seconds"],
            "reason": item["reason"],
        }
        if code in _TERRAIN:
            row["terrain"] = True
        if kind == "device":
            point = tuple(item["location"])
            if not p.module_mechanism or point in occupied:
                continue
            if analysis.get("dynamic_camera") and point[0] >= 18:
                from core.automation.module_calibration import options, visible_at

                geometry = info["live"].get("calibration")
                if (
                    not p.module_pan_device
                    or not geometry
                    or not visible_at(geometry, options(p), item["location"], 18, deploy=False)
                ):
                    continue
                row["pan"] = 18
                x, y = point
                if geometry["heights"][y][x] != geometry["heights"][y][x - 18]:
                    row["reason"] += "（按矿道实际格高校正）"
            row.update(action="Skill", location=list(point), direction="None")
            if code == "trap_346_msos":
                allies = _BEACONS[analysis["stage"]]
                preset = analysis["special"].get("operators", [])
                if (
                    set(allies) != {d["id"] for d in preset if d["hidden"]}
                    or any(tuple(d["at"]) in occupied for d in preset)
                    or any(m["name"] in allies.values() for m in moves)
                ):
                    continue
                row["reason"] += "（" + "、".join(allies.values()) + "）"
            if code in ("trap_126_outset", "trap_134_condtr"):
                used.add(code)
        else:
            if not p.module_device_card:
                continue
            if not item["count"]:
                if not p.module_field_supply:
                    continue
                row["supply"] = True
            if code == "trap_019_electric":
                high = set(map(tuple, analysis["ranged"])) - reserved
                pair = tiles.coils(high, _pressure(analysis, False))
                if not pair or len(rows) + 2 > p.module_field_limit:
                    continue
                row.update(action="Deploy", direction="None", kills=0)
                first = len(rows)
                rows.extend(
                    [
                        row | {"location": list(pair[0])},
                        row | {"location": list(pair[1]), "requires_field": first},
                    ]
                )
                reserved.update(pair)
                occupied.update(pair)
                used.add(code)
                continue
            hit = None
            if code == "trap_045_dublst" and p.module_field_terrain and p.module_mechanism:
                hit = tiles.pillar(original, reserved, _pressure(analysis, False))
            if hit:
                at, facing, column, fall = hit
                placement = at, facing, None
                row.update(
                    terrain=True,
                    reason=f"朝支柱 {column} 爆破 · 落点 {fall[0]}、{fall[1]} 不可部署",
                )
            else:
                placement = _placement(
                    code, original if code == "trap_001_crate" else analysis, moves, posts, reserved
                )
            if not placement:
                continue
            point, direction, target = placement
            row.update(action="Deploy", location=list(point), direction=direction)
            if target is not None:
                row["target"] = target
                row["reason"] += f"（{moves[target]['name']}）"
            # A second copy may still be on cooldown, even with stock remaining.
            used.add(code)
        kills = _trigger(row, analysis)
        if kills is None:
            continue
        row["kills"] = kills
        occupied.add(point)
        reserved.add(point)
        rows.append(row)
    return rows
