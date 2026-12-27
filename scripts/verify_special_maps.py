"""Audit a local copy of public MAA maps without loading MaaCore or any account.

python -m scripts.verify_special_maps --maps ABSOLUTE_ROOT [--report NEW_FILE.json]
The root must contain resource/Arknights-Tile-Pos. Projection probes simulate
camera changes on the actual grids. They do not measure in-game accuracy.
"""

import argparse
import json
import sys
from pathlib import Path

from core.automation import module_calibration as camera
from core.automation import module_forecast, module_jobs
from core.services import combat_stats

# Exercise both signs of vertical motion and zoom in addition to the normal pose.
_PROBES = ((0, 0, 1), (0.25, -0.5, 1.1), (-0.25, 0.5, 0.9))
_COUNTS = ("tiles", "elevated_tiles", "deployable_high_tiles", "dual_view_checks")


def _project(stage, geometry):
    """Check one physical target at a time through both SingleStep cameras."""
    width, height = geometry["size"]
    checked = 0
    for origin in (0, 18) if stage == "16-16" else (0,):
        for offset, dy, zoom in _PROBES:
            dx = origin + offset
            before = checked
            for y in range(height):
                for x in range(width):
                    # Compare direct projection to the static views used by the worker.
                    pixels = [
                        camera._pixel(geometry, x, y, dx, side, dy, zoom) for side in (False, True)
                    ]
                    if None in pixels:  # Cropped by the HUD or outside the current view.
                        continue
                    normal, drag = camera.projected_views(
                        geometry, [x, y], (dx, dy, zoom), deploy=True
                    )
                    static = dict(geometry, camera=normal, side=drag)
                    for side, pixel in enumerate(pixels):
                        result = camera._pixel(static, x, y, 0, bool(side))
                        if result is None or max(abs(a - b) for a, b in zip(result, pixel)) > 1:
                            raise ValueError
                    checked += 1
            if checked == before:
                raise ValueError
    return checked


def _check(root, stage, record):
    try:
        level = module_forecast.verify_map(stage, record, root)
    except OSError:
        return {"error": "地图或索引不可读"}
    except (json.JSONDecodeError, UnicodeError):
        return {"error": "地图或索引编码、JSON 无效"}
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        # Never echo paths, external input or arbitrary filesystem errors in the report.
        if str(exc).startswith(f"{stage} 地图尺寸、格高或视角"):
            return {"error": "尺寸、格高或视角不符"}
        if str(exc) == "本地 MAA 地图与出敌资料不符。":
            return {"error": "地图标识或地形不符"}
        return {"error": "缺少地图、索引不匹配或地图结构无效"}
    geometry = camera.geometry(level)
    if not geometry:
        return {"error": "缺少有效的高度或视角"}
    try:
        projections = _project(stage, geometry)
    except ValueError:
        return {"error": "普通与拖动视角投影检查失败"}
    width, height = geometry["size"]
    return {
        "width": width,
        "height": height,
        "tiles": width * height,
        "elevated_tiles": sum(map(sum, geometry["heights"])),
        "deployable_high_tiles": sum(
            t["heightType"] == 1 and t["buildableType"] in (2, 3)
            for row in level["tiles"]
            for t in row
        ),
        "dual_view_checks": projections,
        "view_digest": module_jobs.digest(geometry),
    }


def audit(root):
    records = {
        stage: entry
        for stage, entry in combat_stats.forecasts().items()
        if "special" in entry["analysis"]
    }
    views = combat_stats.views()
    stages = {}
    for stage in sorted(records.keys() | views.keys()):
        if stage not in records:
            stages[stage] = {"error": "缺少内置特殊关卡资料"}
        elif stage not in views:
            stages[stage] = {"error": "缺少内置视角摘要"}
        else:
            stages[stage] = _check(root, stage, records[stage])
    passed = [row for row in stages.values() if "error" not in row]
    return {
        "total": len(stages),
        "passed": len(passed),
        "failed": len(stages) - len(passed),
        **{key: sum(row[key] for row in passed) for key in _COUNTS},
        "stages": stages,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maps", type=Path, required=True, help="含 resource 目录的绝对路径")
    parser.add_argument("--report", type=Path, help="将逐关 JSON 写入地图目录外的新文件")
    args = parser.parse_args(argv)
    if not args.maps.is_absolute():
        parser.error("请使用地图根目录的绝对路径")
    try:
        if args.report and args.report.resolve().is_relative_to(args.maps.resolve()):
            parser.error("报告必须写在地图目录之外")
        result = audit(args.maps)
    except (OSError, ValueError, TypeError, KeyError):
        print("读取地图目录或内置关卡资料失败。", file=sys.stderr)
        return 2
    for stage, row in result["stages"].items():
        if "error" in row:
            print(stage, row["error"], file=sys.stderr)
    print(
        "特殊关卡 {total} 关，通过 {passed} 关，失败 {failed} 关。"
        "通过的地图共 {tiles} 格，含 {elevated_tiles} 个高地格，"
        "其中 {deployable_high_tiles} 格可部署远程干员。双视角投影核对 {dual_view_checks} 次。".format(
            **result
        )
    )
    if args.report:
        try:
            with args.report.open("x", encoding="utf-8", newline="\n") as file:
                json.dump(result, file, ensure_ascii=False, indent=2, sort_keys=True)
                file.write("\n")
        except OSError:
            print("无法创建报告，请指定可写的新文件。", file=sys.stderr)
            return 2
    return 0 if result["total"] and not result["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
