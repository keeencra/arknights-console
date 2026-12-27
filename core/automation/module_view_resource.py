"""Per-worker Tile-Pos overlay for calibrated world-coordinate SingleStep actions.

ResourceLoader accepts an incremental overview after the base resources. The
SingleStep stage parser looks up its key before the parent authorizes opening.
Each SingleStep action subsequently reloads that level in calc_tiles_info.
"""

import json
import secrets
import tempfile
from pathlib import Path

from core.automation import module_calibration, module_forecast
from core.services import combat_stats
from core.services.local_files import checked_path

_FOLDER = "resource/Arknights-Tile-Pos"


def _encode(data):
    return json.dumps(data, allow_nan=False, separators=(",", ":")).encode()


def _all_gates_visible(geometry, tiles):
    # Match TilePack::calc_'s 5% overscan after rounding in the 1280x720 view.
    # Its single-phase branch omits the normal camera X from the skill panel.
    for row, line in enumerate(tiles):
        for col, tile in enumerate(line):
            if tile["tileKey"] not in ("tile_start", "tile_end"):
                continue
            x, y, depth = module_calibration._coords(geometry, col, row, 0, 0, False)
            if depth <= 0.3:
                raise ValueError
            scale = module_calibration._FOCAL / depth
            if abs(x * scale) >= 704.5 or abs(y * scale) >= 396.5:
                return False
    return True


class ViewResource:
    def __init__(self, core, stage, calibration, root, work):
        if (
            stage != "16-16"
            or not isinstance(root, Path)
            or not isinstance(work, Path)
            or not work.is_absolute()
            or work.is_symlink()
            or work.is_junction()
            or work.resolve().is_relative_to(root.resolve())
        ):
            raise RuntimeError("移动镜头缺少独立的临时资源目录。")
        try:
            record = combat_stats.forecasts()[stage]
            level = module_forecast.verify_map(stage, record, str(root))
            if module_calibration.geometry(level) != calibration:
                raise ValueError
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            raise RuntimeError("移动镜头的原始地图与演练不符。") from exc

        self.calibration = calibration
        self.alias = "akview" + secrets.token_hex(12)
        self.work = work
        base = Path(tempfile.mkdtemp(prefix="view-", dir=work))
        folder = base / _FOLDER
        folder.mkdir(parents=True)
        key = {k: self.alias for k in ("stageId", "levelId", "code", "name")}
        item = key | {"width": level["width"], "height": level["height"]}
        filename = self.alias + "-map.json"
        self.relative = f"{base.name}/{_FOLDER}/{filename}"
        self.level = item | {"tiles": level["tiles"]}
        self._write(level["view"][:2])
        overview = {self.alias: item | {"filename": filename}}
        (folder / "overview.json").write_bytes(_encode(overview))
        if not core.AsstLoadResource(str(base).encode()):
            raise RuntimeError("MaaCore 未加载当前作战的独立镜头资源。")

    def _write(self, views):
        # No other chain may be running while the map changes. A step is
        # submitted only after the complete view is atomically installed.
        level = self.level | {"view": views}
        if not module_calibration.geometry(level):
            raise RuntimeError("镜头投影无法用于当前战场。")
        path = checked_path(self.work, self.relative)
        data = _encode(level)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(path)
        if path.read_bytes() != data:
            raise RuntimeError("镜头投影写入后核对失败。")

    def select(self, action, pose):
        try:
            deploy = action["type"] == "Deploy"
            views = module_calibration.projected_views(
                self.calibration, action["location"], pose, deploy=deploy
            )
            if (
                views
                and not deploy
                and _all_gates_visible(self.calibration | {"camera": views[0]}, self.level["tiles"])
            ):
                views[1][0] -= views[0][0]
            self._write(views)
        except (OSError, ValueError) as exc:
            raise RuntimeError("无法安装当前单步作战的镜头投影。") from exc
