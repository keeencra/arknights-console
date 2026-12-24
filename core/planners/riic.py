"""Auto-generate MAA RIIC (infrastructure) shift schedules from an account's operator box,
and derive matching Windows Task Scheduler wakeup times.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import RootModel

from core.planners.riic_review import _minutes, capacity, control_target, rank, review, skills
from core.services.local_files import checked_path, save_model

# Curated high-efficiency RIIC operator pools: (name, min_elite_for_full_skill, priority)
TRADING_POOL: list[tuple[str, int, int]] = [
    ("但书", 2, 100),
    ("龙舌兰", 2, 98),
    ("巫恋", 2, 97),
    ("柏喙", 2, 95),
    ("卡夫卡", 0, 94),
    ("拉普兰德", 2, 93),
    ("德克萨斯", 2, 92),
    ("能天使", 2, 90),
    ("鸿雪", 2, 89),
    ("银灰", 2, 87),
    ("空弦", 2, 85),
    ("雪雉", 2, 84),
    ("拜松", 1, 82),
    ("古米", 0, 80),
    ("月见夜", 1, 78),
    ("玫兰莎", 0, 75),
]

MANUFACTURE_GOLD_POOL: list[tuple[str, int, int]] = [
    ("砾", 1, 96),
    ("夜烟", 1, 95),
    ("斑点", 1, 92),
    ("清流", 1, 91),
    ("森蚺", 2, 90),
    ("温蒂", 2, 89),
    ("迷迭香", 2, 88),
    ("泡泡", 1, 87),
    ("火神", 1, 86),
    ("贝娜", 2, 85),
    ("红云", 1, 84),
    ("刻俄柏", 2, 82),
    ("白雪", 1, 80),
    ("调香师", 1, 78),
    ("霜叶", 1, 76),
]

MANUFACTURE_EXP_POOL: list[tuple[str, int, int]] = [
    ("红云", 1, 98),
    ("泡泡", 1, 96),
    ("火神", 1, 95),
    ("贝娜", 2, 94),
    ("白雪", 1, 90),
    ("食铁兽", 2, 89),
    ("霜叶", 1, 88),
    ("红豆", 1, 86),
    ("断罪者", 1, 85),
    ("刻俄柏", 2, 84),
    ("槐琥", 2, 82),
    ("克洛丝", 1, 78),
]

CONTROL_POOL: list[tuple[str, int, int]] = [
    ("阿米娅", 0, 95),
    ("诗怀雅", 2, 94),
    ("焰尾", 2, 93),
    ("令", 2, 92),
    ("夕", 2, 91),
    ("凯尔希", 0, 90),
    ("玛恩纳", 2, 88),
    ("陈", 0, 86),
    ("杜宾", 0, 80),
]

POWER_POOL: list[tuple[str, int, int]] = [
    ("澄闪", 2, 98),
    ("格雷伊", 1, 92),
    ("雷蛇", 2, 90),
    ("阿消", 1, 88),
    ("炎狱炎熔", 2, 86),
    ("伊芙利特", 2, 85),
    ("Lancet-2", 0, 80),
]

RECEPTION_POOL: list[tuple[str, int, int]] = [
    ("陈", 2, 95),
    ("红", 2, 94),
    ("伊内丝", 2, 93),
    ("星极", 2, 90),
    ("安洁莉娜", 2, 88),
    ("12F", 0, 80),
]

OFFICE_POOL: list[tuple[str, int, int]] = [
    ("絮雨", 2, 98),
    ("艾雅法拉", 2, 94),
    ("普罗旺斯", 2, 92),
    ("空", 2, 90),
    ("远山", 1, 85),
    ("梓兰", 0, 80),
]

LAYOUT_SPEC: dict[str, tuple[int, int, int]] = {
    "132": (1, 3, 2),  # Developing base, preview only.
    "243": (2, 4, 3),  # trading, manufacture, power
    "252": (2, 5, 2),
    "153": (1, 5, 3),
}


def recommend_schedule_times(
    shift_mode: str = "2shift",
    first_shift_hour: int = 8,
    first_shift_minute: int = 10,
    include_night_sanity: bool = True,
) -> list[dict[str, str]]:
    """Derive Windows scheduled task times from the RIIC shift cycle."""
    interval = 8 if shift_mode == "3shift" else 12
    shifts = 3 if shift_mode == "3shift" else 2
    times: list[dict[str, str]] = []
    for idx in range(shifts):
        hh = (first_shift_hour + idx * interval) % 24
        times.append(
            {
                "time": f"{hh:02d}:{first_shift_minute:02d}",
                "purpose": f"第 {idx + 1} 班定时采集本地数据",
            }
        )
    if shift_mode == "2shift" and include_night_sanity:
        night_hh = (first_shift_hour + 18) % 24
        times.append(
            {
                "time": f"{night_hh:02d}:{first_shift_minute:02d}",
                "purpose": "夜间定时采集本地数据",
            }
        )
    times.sort(key=lambda x: x["time"])
    return times


def generate_riic_schedule(
    account_id: str,
    account_name: str,
    box: dict[str, dict[str, Any]],
    *,
    layout: str = "243",
    shift_mode: str = "2shift",
    first_shift_hour: int = 8,
    first_shift_minute: int = 10,
    save_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate a MAA-compatible custom infrastructure schedule JSON based on owned operators."""
    if layout not in LAYOUT_SPEC or shift_mode not in ("2shift", "3shift"):
        raise ValueError("不支持的布局或班制。")
    if not (0 <= first_shift_hour < 24 and 0 <= first_shift_minute < 60):
        raise ValueError("首班时间无效。")
    trading_n, manuf_n, power_n = LAYOUT_SPEC[layout]
    shift_count = 3 if shift_mode == "3shift" else 2
    developing = layout == "132"
    gold = 2 if developing else manuf_n // 2
    roster = skills(box)
    # Fill production lines first. Leave a vacancy if a worker would have no rest.
    specs = [
        ("trading", "LMD", trading_n, TRADING_POOL),
        ("manufacture", "Pure Gold", gold, MANUFACTURE_GOLD_POOL),
        ("manufacture", "Battle Record", manuf_n - gold, MANUFACTURE_EXP_POOL),
        ("control", "", 1, CONTROL_POOL),
        ("power", "", power_n, POWER_POOL),
        ("meeting", "", 1, RECEPTION_POOL),
        ("hire", "", 1, OFFICE_POOL),
    ]
    orders = [(kind, product, size, rank(roster, kind, product, pool, box))
              for kind, product, size, pool in specs]
    assignments: Counter = Counter()
    plans = []

    def clock(i):
        return f"{(first_shift_hour + i * (24 // shift_count)) % 24:02d}:{first_shift_minute:02d}"

    for i in range(shift_count):
        used = set()
        rooms: dict[str, list] = {}
        for kind, product, size, order in orders:
            available = sorted(
                (n for n in order if n not in used and assignments[n] < shift_count - 1),
                key=lambda n: assignments[n],
            )
            if kind == "control":
                # Keep duplicate effects available for the next rotation where possible.
                covered = set()
                unique, duplicates = [], []
                for op in available:
                    effects = {control_target(s["id"], LAYOUT_SPEC[layout])
                               for s in roster[op] if s["status"] == "生效"} - {None}
                    (duplicates if effects and effects <= covered else unique).append(op)
                    covered.update(effects)
                available = unique + duplicates
            group = rooms.setdefault(kind, [])
            for _ in range(size):
                limit = capacity(kind, len(group), developing=developing)
                selected, available = available[:limit], available[limit:]
                used.update(selected)
                room = {"operators": selected}
                if product:
                    room["product"] = product
                group.append(room)
        assignments.update(used)
        plans.append({
            "name": f"第 {i + 1} 班（{layout} · {24 // shift_count} 小时）",
            "drones": {"enable": False},
            "period": [[clock(i), clock(i + 1)]], "rooms": rooms,
        })


    schedule_doc = {
        "title": f"{account_name} · {layout} 自动基建排班",
        "description": f"由 Arknights Console 根据当前 Box（{len(box)} 名干员）自动生成，兼容 MAA 自定义基建排班",
        "author": "Arknights Console",
        "plans": plans,
    }

    saved_path: str | None = None
    if save_dir is not None and not developing:
        out = checked_path(save_dir.parent, f"{save_dir.name}/riic-{account_id}-{layout}.json")
        save_model(out, RootModel[dict](schedule_doc))
        saved_path = str(out)

    recommended_tasks = recommend_schedule_times(
        shift_mode=shift_mode,
        first_shift_hour=first_shift_hour,
        first_shift_minute=first_shift_minute,
    )
    return {
        "account_id": account_id,
        "layout": layout,
        "shift_mode": shift_mode,
        "operator_pool_size": len(box),
        "saved_path": saved_path,
        "recommended_tasks": [] if developing else recommended_tasks,
        "schedule": schedule_doc,
        "review": review(schedule_doc, box, roster, developing=developing),
    }


def _duration_preview(plans: list[dict], first: str) -> list[dict]:
    """MAA duration is in minutes. Keep the original file and explicit periods intact."""
    if any(p.get("period") not in (None, []) for p in plans):
        raise ValueError("班表混用了时段和时长，请统一填写起止时刻或每班分钟数。")
    values = [p.get("duration") for p in plans]
    if any(type(n) is not int or not 0 < n <= 1440 for n in values) or sum(values) != 1440:
        raise ValueError("请核对每班时长，需为正整数分钟，合计 1440 分钟。")
    cursor = _minutes(first)
    if cursor >= 1440:
        raise ValueError("首班时间应在 00:00 到 23:59 之间。")

    def clock(n):
        return f"{n // 60:02}:{n % 60:02}"

    normalized = []
    for plan, n in zip(plans, values, strict=True):
        end = (cursor + n) % 1440
        period = [[clock(cursor), clock(end)]] if n < 1440 else [["00:00", "24:00"]]
        normalized.append({**plan, "period": period})
        cursor = end
    return normalized


def parse_external_riic_json(
    doc: dict[str, Any], *, box: dict, account_id: str, first_shift_time: str = "08:00"
) -> dict[str, Any]:
    """Preview an external schedule without replacing existing MAA plans."""
    if len(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()) > 512 * 1024:
        raise ValueError("排班 JSON 不能超过 512 KiB。")
    # Infer a developing base from actual facilities, never from the file title.
    # Require the same layout in every shift before applying per-room limits.
    plans = doc.get("plans")
    developing = False
    inferred = False
    if isinstance(plans, list) and 1 <= len(plans) <= 12:
        if all(isinstance(p, dict) for p in plans) and any(
            not p.get("period") and "duration" in p for p in plans
        ):
            plans = _duration_preview(plans, first_shift_time)
            doc = {**doc, "plans": plans}
            inferred = True
        layouts = []
        for plan in plans:
            facilities = plan.get("rooms") if isinstance(plan, dict) else None
            if not isinstance(facilities, dict):
                layouts.append(None)
                continue
            layouts.append(tuple(
                len(facilities[k]) if isinstance(facilities.get(k), list) else None
                for k in ("trading", "manufacture", "power")
            ))
            if isinstance(facilities.get("control"), list) and len(facilities["control"]) > 1:
                raise ValueError("每班只能有一个控制中枢。")
        developing = LAYOUT_SPEC["132"] in layouts
        if developing and len(set(layouts)) != 1:
            raise ValueError("发展中基建各班的贸易、制造、发电站数量需要一致。")
    result = review(doc, box, developing=developing)
    # Some MAA editors export an inclusive last minute. Accept only a complete
    # partition. A single gap in an otherwise half-open schedule remains visible.
    pairs = [seg for shift in result["shifts"] for seg in shift["period"]]
    if (pairs and not result["overlap"] and result["minutes"] + len(pairs) == 1440
            and all(_minutes(end) < 1440 for _, end in pairs)
            and sorted(_minutes(s) for s, _ in pairs)
            == sorted((_minutes(e) + 1) % 1440 for _, e in pairs)):
        def following(end):
            value = _minutes(end) + 1
            return f"{value // 60:02}:{value % 60:02}"

        normalized = [
            {**p, "period": [[s, following(e)] for s, e in p.get("period", [])]}
            for p in plans
        ]
        result = review({**doc, "plans": normalized}, box, developing=developing)
        result["inclusive"] = True

    if inferred:
        result["duration_start"] = first_shift_time
        result["notes"].append(f"原文件仅提供时长。按首班 {first_shift_time} 和文件顺序试排，实际交班时刻需核对。")
    if any(isinstance(p.get("drones"), dict) and p["drones"].get("enable") for p in plans):
        result["notes"].append("文件启用了无人机加速，请核对使用规则。预览未消耗无人机。")
    if developing and any(p["rooms"].get("recycle") for p in plans):
        result["notes"].append("班表包含回收站。请核对游戏是否已建成，缺少该设施时请移除对应安排。")

    times: list[dict[str, str]] = []
    seen = set()
    for shift in result["shifts"]:
        for start, _end in shift["period"]:
            if start not in seen:
                seen.add(start)
                times.append({"time": start, "purpose": f"定时采集本地数据（{shift['name']}）"})
    times.sort(key=lambda x: x["time"])
    return {
        "account_id": account_id,
        "title": str(doc.get("title") or "导入的基建排班（riic.autos / MAA）")[:120],
        "plan_count": len(plans), "operator_pool_size": len(box),
        "saved_path": None, "review": result,
        "recommended_tasks": [] if developing or inferred or result["overlap"] or result["minutes"] != 1440 else times,
    }
