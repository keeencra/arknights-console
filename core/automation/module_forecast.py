"""Public stage facts for preview. No remote access when authorizing or running a job."""

import json
import re
import time
from http.client import HTTPException
from urllib.request import Request, urlopen

from core.automation import module_generate, module_jobs
from core.automation.copilot import _unique_keys
from core.services import combat_stats

_BASE = (
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/levels/"
)
_BUILD = {"NONE": 0, "MELEE": 1, "RANGED": 2, "ALL": 3}


def extract(raw, stage, entry):
    from core.automation.module_waves import analyze

    data = analyze(raw, stage, entry["id"])
    try:
        grid = raw["mapData"]
        tiles = grid["tiles"]
        terrain = [
            [(tiles[i]["tileKey"], _BUILD[tiles[i]["buildableType"]]) for i in row]
            for row in grid["map"]
        ]
        return {"id": entry["id"], "terrain": module_jobs.digest(terrain), "analysis": data}
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("无法核对地图地形。") from exc


def _fetch(path, timeout):
    if not re.fullmatch(r"(?:[a-z0-9_-]+/)+level_[a-z0-9_-]+", path):
        raise ValueError("关卡资源路径无效。")
    url = _BASE + path + ".json"
    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=timeout) as reply:
        if reply.geturl() != url:
            raise ValueError("关卡地址不一致。")
        payload = reply.read(2_097_153)
    if len(payload) > 2_097_152:
        raise ValueError("关卡数据过大。")
    return json.loads(payload, object_pairs_hook=_unique_keys)


class Review:
    """Bounded lookups shared by all routes within the same account preview."""

    def __init__(self, selection, state, p, refresh, deadline):
        self.records = selection.forecasts
        self.notes = state["forecasts"]
        self.enabled = p.module_wave_analysis
        self.special = p.module_special
        self.refresh = refresh
        self.deadline = deadline
        self.remaining = 12

    def lookup(self, stage):
        if not self.enabled:
            return None
        entry = combat_stats.levels().get(stage)
        if not entry:
            return None
        if self.refresh and stage not in self.records:
            try:
                data = combat_stats.forecasts().get(stage)
                if not data:
                    seconds = self.deadline - time.monotonic()
                    if self.remaining <= 0 or seconds < 1:
                        raise TimeoutError
                    self.remaining -= 1
                    data = extract(_fetch(entry["path"], min(6, seconds)), stage, entry)
                self.records[stage] = data
            except (
                HTTPException,
                OSError,
                ValueError,
                TypeError,
                IndexError,
                KeyError,
                OverflowError,
                RecursionError,
            ):
                self.records[stage] = {}
        record = self.records.get(stage)
        if not record:
            self.notes[stage] = "路线或波次资料不足，跳过复杂作业生成"
            return None
        if record.get("id") != entry["id"]:
            raise ValueError("出敌资料与关卡编号不一致。")
        builtin = combat_stats.forecasts().get(stage)
        if builtin and module_jobs.encode(record) != module_jobs.encode(builtin):
            raise ValueError("内置关卡出敌资料已变化，请重新演练。")
        try:
            self.notes[stage] = describe(stage, record["analysis"], self.special)
        except (TypeError, KeyError, IndexError, ValueError) as exc:
            raise ValueError("出敌资料不完整，请重新演练。") from exc
        return record


def describe(stage, data, special=False):
    routes = data["routes"]
    waves = data["waves"]
    source = "内置" if stage in combat_stats.forecasts() else "公开"
    if rules := data.get("special"):
        label = "已允许尝试特殊作业" if special else "特殊作业未授权，仅供分析"
        if rules.get("tutorial"):
            label += " · 需先完成关内教学，未知画面不会自动跳过"
        return (
            f"{source}特殊关卡 · {label} · {'、'.join(rules['tags'])}"
            f" · {len(routes)} 条路线 · {len(waves)} 波"
            f" · 普通难度主线 {rules['normal_total']} 个出场，分支不计入必出数量"
        )
    if reason := data.get("analysis_only"):
        return (
            f"{source}关卡资料 · 仅供分析 · {reason} · {len(routes)} 条路线 · {len(waves)} 波"
            f" · 主线脚本 {data['total']} 个出场，条件分支及非敌单位可能影响实际歼敌数"
        )
    air = sum(r["count"] for r in routes if r["air"])
    pressure = data.get("sections") or waves
    peak = max(pressure, key=lambda w: w["count"])
    counts = "、".join(str(w["count"]) for w in waves[:8]) + ("…" if len(waves) > 8 else "")
    return (
        f"{source}关卡资料 · {len(routes)} 条路线 · {len(waves)} 波（{counts}）"
        f" · 共 {data['total']} 敌，空中 {air} · 最大出敌段 {peak['count']} 敌，预计 {peak['start']:.1f} 秒起"
    )


def _matches_terrain(stage, level, expected):
    terrain = [[(t["tileKey"], t["buildableType"]) for t in row] for row in level["tiles"]]
    if stage != "3-7":
        return module_jobs.digest(terrain) == expected
    # CN marks these three lowland tiles as recommended crate sites. Some
    # versions of Tile-Pos export them as ordinary roads. Never normalize
    # any other stage, position, elevation or deployment restriction.
    if (level["width"], level["height"]) != (12, 8):
        return False
    for x, y in ((7, 2), (9, 4), (9, 6)):
        tile = level["tiles"][y][x]
        if (
            terrain[y][x] not in (("tile_road", 1), ("tile_rcm_crate", 1))
            or type(tile["buildableType"]) is not int
            or type(tile.get("heightType")) is not int
            or tile["heightType"] != 0
            or tile.get("isStart")
            or tile.get("isEnd")
        ):
            return False
        terrain[y][x] = ("tile_rcm_crate", 1)
    return module_jobs.digest(terrain) == expected


def verify_map(stage, record, maa_dir):
    entry = combat_stats.levels()[stage]
    if record["id"] != entry["id"]:
        raise ValueError("关卡波次与地图不匹配。")
    if not maa_dir:
        return  # Without MaaCore the caller only permits a preview.
    level = module_generate.map_document(maa_dir, stage, entry["id"])
    if level["levelId"].lower() != entry["path"] or not _matches_terrain(
        stage, level, record["terrain"]
    ):
        raise ValueError("本地 MAA 地图与出敌资料不符。")
    if "special" in record["analysis"]:
        from core.automation import module_calibration

        geometry = module_calibration.geometry(level)
        if (
            not geometry
            or geometry["size"] != [record["analysis"]["width"], record["analysis"]["height"]]
            or module_jobs.digest(geometry) != combat_stats.views().get(stage)
        ):
            raise ValueError(f"{stage} 地图尺寸、格高或视角与已校验资料不符，暂停作业。")
    return level


def _pan_layout(analysis, level, p):
    # Only planning hints. An offset can never authorize a live order.
    if not (analysis.get("dynamic_camera") and p.module_camera_calibration and level):
        return analysis
    from core.automation import module_calibration

    geometry = module_calibration.geometry(level)
    if not geometry:
        raise ValueError("移动镜头校准需要普通视角、拖动视角和完整格高。")
    # 16-16 has two 12-column play areas. Plan the opening first, and
    # use the real target height only when the account explicitly allows it.
    options = module_calibration.options(p)
    shifts = (0, 18) if analysis["stage"] == "16-16" and geometry["size"] == [30, 8] else (0,)
    order = {}
    result = dict(analysis)
    for group in ("ground", "ranged"):
        result[group] = []
        for point in analysis[group]:
            for shift in shifts:
                if module_calibration.visible_at(geometry, options, point, shift, deploy=True):
                    result[group].append(point)
                    order[tuple(point)] = shift
                    break
    result["camera_order"] = order
    return result


def candidates(route, name, box, p, maa_dir, rule, record):
    """Generate a single family on the resolved map, deduplicating compiled strategies."""
    from core.automation import module_tactics

    if not record or not (p.module_complex and p.module_generate and p.module_wave_analysis):
        return []
    analysis = record["analysis"]
    if (analysis.get("analysis_only") or "special" in analysis) and not (
        p.module_special and analysis.get("special") and record.get("terrain")
    ):
        return []
    if route.job_id or not module_jobs._editable(route, box):
        return []
    level = verify_map(route.stage, record, maa_dir)
    layout = _pan_layout(analysis, level, p)
    result = []
    seen = set()
    for variant in range(4 if p.module_optimize else 1):
        plan = module_tactics.plan(route, name, box, p, rule or {}, layout, variant)
        if not plan:
            if variant == 0:
                return []
            continue
        raw, info = plan
        if "camera_order" in layout:
            shifts = [
                layout["camera_order"][tuple(m["location"])]
                for m in raw["actions"]
                if m["type"] == "Deploy"
            ]
            if not shifts or shifts[0] != 0:
                return []
            info["camera_order"] = shifts
        job = module_jobs.compile_job(
            raw, route, name, box, min(p.module_generate_team, p.module_prts_team), maa_dir, rule
        )
        fingerprint = module_jobs.strategy(job)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        if p.module_tracking and "live" in info:
            from core.automation.module_interception import bind_tracking

            bind_tracking(info["live"], analysis, level)
            if "camera_order" in layout and not info["live"].get("calibration"):
                raise ValueError("当前环境无法校准移动镜头，已停止生成本场作业。")
        if "special" in info and "live" in info:
            from core.automation import module_field_policy

            if module_field_policy.requested(p):
                module_field_policy.bind(analysis, info, job, p, level)
        result.append(
            {
                "id": 0,
                "verified": False,
                "generated": True,
                "complex": True,
                "content": job,
                "variant": variant,
                "plan": info,
                "forecast": module_jobs.digest(record),
                "routes": len(analysis["routes"]),
                "waves": len(analysis["waves"]),
                "enemy_total": info["special"]["hud_max"]
                if "special" in info
                else analysis["total"],
            }
        )
        # Keep two different responses available even when only one retry is allowed.
        if len(result) >= max(2, p.module_optimize_limit) + 1:
            break
    return result


def annotation(meta):
    mode = {"balanced": "均衡", "defense": "防守", "rush": "输出"}[meta["deployment"]]
    plan = meta["plan"]
    times = "、".join(f"{n} ≥{dp}费（约{t:.1f}秒）" for n, dp, t in plan["dp"])
    skills = "、".join(
        f"{n} " + (f"{k}杀后就绪释放" if k else "就绪释放") for n, k in plan["skills"]
    )
    note = ""
    if special := plan.get("special"):
        note += (
            f"\n特殊机制　{'、'.join(special['mechanisms'])}"
            f" · 避开 {special['reserved']} 格 · 排除 {special['excluded']} 名干员"
            f" · 按 {special['dp_cap']} 费上限规划 · 另防守 {special['branches']} 条条件路线"
        )
        if special["conditional"]:
            note += "，条件出场不作固定击杀门槛"
        if special["fire_only"]:
            note += f"\n防线风险　{special['fire_only']} 条地面路线依赖远程火力，未安排专人阻挡"
        if special["tutorial"]:
            note += "\n关内教学　需先完成阻塞教学，未知画面不会自动跳过"
    if live := plan.get("live"):
        from core.automation import module_field_policy

        note += module_field_policy.annotation(live)
        if live.get("calibration"):
            note += f"\n坐标校准　连续 {live['camera_frames']} 帧，发送前复核视角、格高与目标"
            if plan.get("camera_order"):
                note += "\n分区部署　" + "、".join(
                    f"{name}（{'开场' if shift == 0 else f'横移 {shift:+d} 格'}）"
                    for (name, *_), shift in zip(plan["dp"], plan["camera_order"], strict=True)
                )
        directions = {"Right": "右", "Left": "左", "Up": "上", "Down": "下"}
        options = []
        for (name, *_), post in zip(plan["dp"], live["posts"], strict=True):
            if not post.get("alternatives"):
                continue
            points = "、".join(
                f"({x},{y})朝{directions[choice['direction']]}"
                for choice in post["alternatives"]
                for x, y in (choice["location"],)
            )
            options.append(f"{name} {points}")
        if options:
            note += "\n备选部署　" + "　".join(options)
        elif any("alternatives" in post for post in live["posts"]):
            note += "\n备选部署　无满足原防线与治疗范围的空位，保持原位"
    return (
        f"{mode} · {plan['lanes']} 条防线 · {plan['reason']}\n部署条件　{times}"
        f"\n主动技能　{skills or '不主动释放'}{note}"
    )
