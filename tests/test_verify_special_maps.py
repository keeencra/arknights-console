"""Synthetic Tile-Pos exports, using the same map loader as the daily controller."""

import json
import re

import pytest

from core.automation import module_calibration, module_jobs
from core.services import combat_stats
from scripts import verify_special_maps as audit


def test_reviewed_views_cover_every_bundled_special_stage():
    stages = {
        code for code, row in combat_stats.forecasts().items() if "special" in row["analysis"]
    }
    views = combat_stats.views()
    assert views.keys() == stages
    assert len(stages) == 280
    assert all(re.fullmatch("[0-9a-f]{64}", signature) for signature in views.values())


@pytest.fixture
def maps(tmp_path, monkeypatch):
    root = tmp_path / "private-folder"
    folder = root / "resource" / "Arknights-Tile-Pos"
    folder.mkdir(parents=True)
    overview, levels, views, records = {}, {}, {}, {}
    for index in (1, 2):
        stage, key = f"PX-{index}", f"sample_{index}"
        path = f"demo/level_{key}"
        entry = {
            "code": stage,
            "stageId": key,
            "levelId": path,
            "width": 5,
            "height": 3,
        }
        tiles = [
            [{"tileKey": "tile_road", "heightType": 0, "buildableType": 1} for _ in range(5)]
            for _ in range(3)
        ]
        tiles[1][1] = {"tileKey": "tile_wall", "heightType": 1, "buildableType": 2}
        tiles[2][1] = {"tileKey": "tile_forbidden", "heightType": 1, "buildableType": 0}
        level = entry | {"tiles": tiles, "view": [[0, -4.8, -8], [1.2, -5.3, -8.86]]}
        overview[key] = entry | {"filename": key + "-grid.json"}
        (folder / overview[key]["filename"]).write_text(json.dumps(level), encoding="utf8")
        levels[stage] = {"id": key, "path": path}
        views[stage] = module_jobs.digest(module_calibration.geometry(level))
        records[stage] = {
            "id": key,
            "analysis": {"special": {}, "width": 5, "height": 3},
            "terrain": module_jobs.digest(
                [[(t["tileKey"], t["buildableType"]) for t in row] for row in tiles]
            ),
        }
    (folder / "overview.json").write_text(json.dumps(overview), encoding="utf8")
    records["PX-3"] = {"analysis": {}}  # Ordinary stages are outside this audit.
    monkeypatch.setattr(combat_stats, "levels", lambda: levels)
    monkeypatch.setattr(combat_stats, "views", lambda: views)
    monkeypatch.setattr(combat_stats, "forecasts", lambda: records)
    return root


def test_public_map_report_is_reproducible_without_paths_or_source_tiles(maps, tmp_path):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    for output in (first, second):
        assert audit.main(["--maps", str(maps), "--report", str(output)]) == 0
    assert first.read_bytes() == second.read_bytes()
    report = json.loads(first.read_bytes())
    assert (report["total"], report["passed"], report["failed"]) == (2, 2, 0)
    assert (report["tiles"], report["elevated_tiles"], report["deployable_high_tiles"]) == (
        30,
        4,
        2,
    )
    row = report["stages"]["PX-1"]
    assert row["view_digest"] == combat_stats.views()["PX-1"]
    assert row["dual_view_checks"] > row["tiles"]
    assert report["dual_view_checks"] == row["dual_view_checks"] * 2
    assert b"private-folder" not in first.read_bytes() and b"tile_road" not in first.read_bytes()


@pytest.mark.parametrize("change", ["absent", "invalid", "height", "drag", "terrain"])
def test_rejected_map_does_not_hide_other_stage_results(maps, tmp_path, capsys, change):
    file = maps / "resource" / "Arknights-Tile-Pos" / "sample_1-grid.json"
    level = json.loads(file.read_bytes())
    if change == "absent":
        file.unlink()
    elif change == "invalid":
        file.write_bytes(b"{private-folder}")
    else:
        if change == "height":
            level["tiles"][1][1]["heightType"] = 0
        elif change == "drag":
            level["view"][1][0] += 0.01
        else:
            level["tiles"][0][0]["tileKey"] = "tile_end"
        file.write_text(json.dumps(level), encoding="utf8")
    output = tmp_path / "reject.json"
    assert audit.main(["--maps", str(maps), "--report", str(output)]) == 1
    data = json.loads(output.read_bytes())
    assert (data["failed"], data["passed"], data["tiles"]) == (1, 1, 15)
    assert data["stages"]["PX-1"]["error"] and data["stages"]["PX-2"]["view_digest"]
    error = capsys.readouterr().err
    assert "PX-1" in error and "private-folder" not in error
    assert b"private-folder" not in output.read_bytes()


def test_catalog_gaps_are_reported_even_when_every_remaining_map_is_valid(maps):
    references = combat_stats.views()
    references["PX-4"] = references.pop("PX-1")
    result = audit.audit(maps)
    assert (result["total"], result["passed"], result["failed"]) == (3, 1, 2)
    assert "摘要" in result["stages"]["PX-1"]["error"]
    assert "关卡资料" in result["stages"]["PX-4"]["error"]


def test_drag_projection_mismatch_is_detected_independently_of_digest(maps, monkeypatch):
    project = module_calibration.projected_views

    def shifted(*args, **kwargs):
        normal, drag = project(*args, **kwargs)
        drag[0] += 0.5
        return normal, drag

    monkeypatch.setattr(module_calibration, "projected_views", shifted)
    report = audit.audit(maps)
    assert report["failed"] == 2 and "投影" in report["stages"]["PX-1"]["error"]


def test_abs_path_required_and_map_export_stays_read_only(maps, tmp_path):
    with pytest.raises(SystemExit):
        audit.main(["--maps", "relative"])
    with pytest.raises(SystemExit):
        audit.main(["--maps", str(maps), "--report", str(maps / "unsafe.json")])
    assert not (maps / "unsafe.json").exists()
    output = tmp_path / "already-there.json"
    output.write_bytes(b"keep")
    assert audit.main(["--maps", str(maps), "--report", str(output)]) != 0
    assert output.read_bytes() == b"keep"
