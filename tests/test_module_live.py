"""Only synthetic 16:9 frames and a simulated, isolated native worker."""

import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as api
import test_material_daily as mat
import test_module_complex as complex_jobs
import test_module_field as field_frames
import test_module_tactics as tactics
import test_module_tracking as tracking
import test_module_vision as vision
import test_rotation as rot
import test_sanity_daily as combat
from fastapi.testclient import TestClient
from PIL import ImageDraw
from pydantic import ValidationError

from core.automation import (
    copilot,
    module_field,
    module_forecast,
    module_jobs,
    module_live,
    module_reader,
    module_steps,
    module_tactics,
)
from core.automation.session import ActionBlocked
from core.config import AppConfig, DailyPolicy, save_config
from core.services import combat_stats, stage_view
from server.app import create_app

LIVE = {
    "module_live": True,
    "module_live_skill": True,
    "module_live_deploy": True,
    "module_live_rescue": True,
    "module_live_interval": 500,
    "module_live_stall": 5,
}
RUN = copilot.run_copilot


@pytest.mark.parametrize(
    "overrides",
    [
        {"module_live_interval": 499},
        {"module_live_interval": 3001},
        {"module_live_stall": 4},
        {"module_live_stall": 61},
        {"module_live_limit": 0},
        {"module_live_limit": 13},
        {"module_rescue_limit": 4},
        {"module_rescue_limit": False},
        {"module_live": False},
        {"module_complex": False, "module_optimize": False},
        {"module_live_deploy": False, "module_live_skill": False},
        {"module_skill_timing": "off"},
        {"module_live_deploy": "true"},
    ],
)
def test_policy_boundaries(overrides):
    with pytest.raises(ValidationError):
        DailyPolicy(**(tactics.POLICY.model_dump() | LIVE | overrides))


def director(first=False, **changes):
    p = DailyPolicy(**(tactics.POLICY.model_dump() | LIVE | changes))
    analysis = tactics.data.__wrapped__()
    job, plan = module_tactics.plan(
        tactics.ROUTE, tactics.TARGET, tactics.box.__wrapped__(), p, {"first": first}, analysis
    )
    meta = {
        "slot": 4,
        "complex": True,
        "generated": True,
        "id": 0,
        "sha256": module_jobs.digest(job),
        "plan": plan,
        "enemy_total": 20,
        "route": tactics.ROUTE.model_dump(),
    }
    return module_live.Director("1-7", meta, module_jobs.encode(job), p)


def sample(control, t, dp=30, life=3, kills=0):
    return control.sample(Mock(), vision.screen(kills, 20, dp, life), t)


def test_insufficient_cost_can_skip_ahead_but_never_override_first():
    c = director()
    first, second = c.moves[:2]
    assert first["costs"] > second["costs"]
    assert sample(c, 0, second["costs"]) is None
    step = sample(c, 1, second["costs"])
    assert step == ("deploy", [1], "dp")
    c.accepted(Mock(), step, 1)
    assert sample(c, 2, second["costs"]) is None
    with pytest.raises(ActionBlocked, match="费用下降"):
        sample(c, 13, second["costs"])
    locked = director(first=True)
    assert sample(locked, 0, 5) is None and sample(locked, 10, 15) is None
    assert sample(locked, 11) is None
    assert sample(locked, 12) == ("deploy", [0], "plan")


def test_two_low_frames_required_for_rescue_and_no_repetition():
    c = director()
    assert sample(c, 0, 1) is None
    assert sample(c, 1, 1) is None
    assert sample(c, 2, 31, 2) is None
    assert sample(c, 3, 31, 3) is None
    assert c.rescues == 0
    assert sample(c, 4, 31, 2) is None
    step = sample(c, 5, 31, 2)
    assert step[0] == "deploy" and step[2] == "rescue"
    c.accepted(Mock(), step, 5)
    assert c.rescues == c.adjustments == 1
    assert sample(c, 6, 0, 2) is None
    assert sample(c, 7, 0, 1) is None
    step = sample(c, 8, 0, 1)
    assert not step or step[2] != "rescue"
    assert c.rescues == 1
    assert module_live.valid_report(c.meta, c.summary(), False)
    for field, value in (
        ("rescues", 2),
        ("kills", 21),
        ("life", 100),
        ("frames", True),
        ("skills", 99),
    ):
        assert not module_live.valid_report(c.meta, c.summary() | {field: value}, False)


def test_invalid_or_conflicting_hud_never_dispatches():
    c = director()
    sample(c, 0, 1)
    sample(c, 1, 1, kills=5)
    assert sample(c, 2, kills=4) is None
    assert c.sample(Mock(), vision.screen(total=21), 3) is None
    assert sample(c, 4, kills=5) is None
    assert c.sample(Mock(), battle.frame("暂停"), 5) is None
    assert sample(c, 6, kills=5) is None
    assert c.frames == 1 and not c.placed


def test_skill_gate_and_adjustment_limit():
    c = director(module_live_limit=1)
    skilled = next(i for i, n in enumerate(c.names) if c.gates.get(n, 0) > 0)
    c.placed.add(skilled)
    assert sample(c, 0, 0) is None and sample(c, 1, 0) is None
    step = sample(c, 7, 0)
    assert step == ("skill", [skilled], "stall")
    c.accepted(Mock(), step, 7)
    assert sample(c, 8, 0, life=2) is None
    assert sample(c, 10, 0, life=2) == ("skill", [skilled], "plan")
    assert c.adjustments == 1 and not c.rescues
    assert c.summary()["skills"] == 1
    assert module_live.valid_report(c.meta, c.summary(), False)


def test_dynamic_skill_permission_cannot_change_deployment_and_vice_versa():
    c = director(module_live_deploy=False)
    assert sample(c, 0, 12) is None and sample(c, 1, 12) is None
    c = director(module_live_skill=False)
    i = next(i for i, n in enumerate(c.names) if c.gates.get(n, 0) > 0)
    c.placed.add(i)
    assert sample(c, 0, 0) is None and sample(c, 1, 0) is None and sample(c, 12, 0) is None
    assert sample(c, 13, 0, life=2) is None and sample(c, 14, 0, life=2) is None
    assert sample(c, 15, 0, life=2, kills=10) == ("skill", [i], "plan")


def test_observation_does_not_change_the_original_job():
    c = director(module_live_skill=False, module_live_deploy=False, module_live_rescue=False)
    assert not c.dynamic
    for i in range(4):
        assert sample(c, i * 6, dp=80, life=3 - int(i > 1)) is None
    assert not c.adjustments and not c.placed and not c.opened and not c.rescues
    assert c.summary()["life"] == 2


def test_only_authorized_indices_and_sequence_in_native_worker():
    c = director(first=True)
    plan = c.worker_plan()
    worker = module_steps.Orders(plan)
    for bad in (b"", b"Click", b"D", b"D\x01", b"D\x00\x01", b"S\x00", b"D\xff"):
        with pytest.raises(RuntimeError):
            worker.actions(bad)
    assert worker.actions(b"D\x00") == [c.moves[0]]
    with pytest.raises(RuntimeError):
        worker.actions(b"D\x00")
    for i in range(1, len(c.moves)):
        assert worker.actions(b"D" + bytes([i])) == [c.moves[i]]
    skills = worker.actions(b"S" + bytes(plan["skills"]))
    assert skills and all(a["type"] == "SkillUsage" and a["skill_usage"] == 1 for a in skills)
    assert skills[-1]["post_delay"] > 0
    assert [s["location"] for s in skills] == [c.moves[i]["location"] for i in plan["skills"]]
    disabled = module_steps.Orders(plan | {"deploy": False, "first": False})
    with pytest.raises(RuntimeError):
        disabled.actions(b"D\x01")


class Core:
    def __init__(self, bad):
        self.bad = bad
        self.tasks = []
        self.started = 0
        self.AsstCreateEx = Mock(side_effect=self.attach)
        self.AsstSetUserDir = self.AsstLoadResource = self.AsstConnected = self.AsstAsyncConnect = (
            self.AsstSetInstanceOption
        ) = Mock(return_value=1)
        self.AsstStop = Mock()
        self.AsstDestroy = Mock()
        self.AsstRunning = Mock(return_value=False)

    def attach(self, callback, user):
        self.callback = callback
        return 1

    def AsstAppendTask(self, handle, task, raw):
        args = json.loads(raw)
        self.tasks.append((task, args))
        if self.bad == "unsupported" and args.get("subtype") == "action":
            return 0
        return len(self.tasks)

    def AsstStart(self, handle):
        for i in range(self.started + 1, len(self.tasks) + 1):
            status = 10000 if i == 4 and self.bad == "error" else 10002
            self.callback(status, json.dumps({"taskid": i}).encode(), None)
        self.started = len(self.tasks)
        return 1


@pytest.mark.parametrize("bad", ["", "unsupported", "error"])
def test_single_step_preflight_and_worker_receipts(tmp_path, bad):
    c = director()
    core, pipe = Core(bad), Mock()
    pipe.recv_bytes.side_effect = [b"start", b"D\x00", b"done"]

    def run():
        copilot._drive_core(
            core, pipe, tmp_path, tmp_path, "fixture", "fixture", 4, steps=c.worker_plan()
        )

    if bad == "unsupported":
        with pytest.raises(copilot.JobRejected):
            run()
        assert not core.started and not pipe.send_bytes.called
    elif bad:
        with pytest.raises(RuntimeError, match="回执"):
            run()
        assert not any(call.args == (b"step",) for call in pipe.send_bytes.call_args_list)
    else:
        run()
        assert [call.args[0] for call in pipe.send_bytes.call_args_list] == [
            b"ready",
            b"battle",
            b"step",
            b"finished",
        ]
        assert [name for name, args in core.tasks] == [b"Copilot"] + [b"SingleStep"] * 3
        assert not core.tasks[0][1]["use_sanity_potion"]
        assert core.tasks[1][1]["details"] == {"stage_name": "1-7"}
        assert core.tasks[-1][1]["details"]["actions"] == [c.moves[0]]
    core.AsstDestroy.assert_called_once()


def test_offline_catalog_without_any_accounts_or_queries(tmp_path, monkeypatch):
    monkeypatch.setattr(module_forecast, "_fetch", Mock(side_effect=AssertionError))
    path = save_config(
        AppConfig(data_dir=str(tmp_path / "data"), accounts=[]), tmp_path / "cfg.json"
    )
    with TestClient(
        create_app(config_path=path, release=True), base_url="http://127.0.0.1"
    ) as client:
        stages = client.get("/api/module-stages").json()["stages"]
        assert len(stages) == 592 and set(stages) == set(combat_stats.levels())
        assert client.get("/api/module-stages/7-18").json()["waves"][1]["sections"]
        assert client.get("/api/module-stages/unknown").status_code == 404
        for code, record in combat_stats.forecasts().items():
            d = stage_view.describe(record["analysis"])
            assert d["stage"] == code and d["width"] and d["height"] and d["waves"]
            assert sum(w["count"] for w in d["waves"]) == d["total"]
            assert all(set(w["routes"]) <= {r["id"] for r in d["routes"]} for w in d["waves"])
            if d["analysis_only"]:
                assert "仅供分析" in module_forecast.describe(code, record["analysis"])
                assert not module_forecast.candidates(
                    None, None, None, tactics.POLICY, None, None, record
                )
        assert not module_forecast._fetch.called


def test_post_deploy_cost_requires_two_new_readings():
    c = director()
    sample(c, 0, 50)
    cmd = sample(c, 1, 50)
    c.accepted(Mock(), cmd, 1)
    assert sample(c, 2, 25) is None and c.payment
    assert sample(c, 3, 51) is None and c.payment
    assert sample(c, 4, 25) is None and c.payment
    sample(c, 5, 26)
    assert not c.payment


@pytest.mark.parametrize("missing", [True, False])
def test_one_ocr_process_per_battle_with_media_cleanup(tmp_path, monkeypatch, missing):
    outputs = [json.dumps([{"text": str(i)}]).encode() + b"\n" for i in range(2)]
    process = Mock(stdin=BytesIO(), stdout=BytesIO(b"".join(outputs[:1] if missing else outputs)))
    launch = Mock(return_value=process)
    monkeypatch.setattr(module_reader, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(module_reader.subprocess, "Popen", launch)
    monkeypatch.setattr(module_reader.tempfile, "tempdir", str(tmp_path))
    with module_reader.battle_reader() as ocr:
        assert not launch.called
        frame = vision.screen()
        assert ocr(frame.image) == [{"text": "0"}]
        file = next(tmp_path.glob("arkconsole-battle-*/frame.png"))
        assert file.is_file() and str(file) in launch.call_args.args[0][-1]
        if missing:
            with pytest.raises(ActionBlocked):
                ocr(frame.image)
        else:
            assert ocr(frame.image) == [{"text": "1"}]
        assert process.stdin.getvalue() == b"frame\nframe\n"
    assert launch.call_count == 1 and process.stdin.closed and process.stdout.closed
    assert not Path(file).exists() and not file.parent.exists()
    process.wait.assert_called_once()


def _scenery_samples(controller, mode, controls):
    if mode == "field_road":
        # Ordinary deployments alone cover the obstacle. Never issue an F packet.
        actor = controller.policy["field"][0]["actor"]
        for i in range(actor + 1):
            for _ in range(2):
                sample = vision.screen(dp=45, kills=0)
                strip = (700, 170, 880, 360)
                sample.image.paste(field_frames.screen(road=True).image.crop(strip), strip)
                yield sample
            for _ in range(2):
                yield vision.screen(dp=0)
        for _ in range(3):
            yield vision.screen(dp=0)
    else:
        x, y = module_field.project([4, 1], [6, 5], tracking.CAMERA)
        for _ in range(8):
            if controls:
                break
            ready = vision.screen(dp=15, kills=5)
            if mode == "field_card":
                strip = (700, 575, 1190, 720)
                ready.image.paste(field_frames.screen(card=True).image.crop(strip), strip)
            else:
                ImageDraw.Draw(ready.image).polygon(
                    [(x - 8, y - 108), (x + 4, y - 120), (x + 16, y - 108), (x + 4, y - 96)],
                    fill=(245, 205, 30),
                )
            yield ready
        if mode != "field_uncertain":
            # Start a new HUD pair, then confirm the scene twice.
            for _ in range(3):
                yield vision.screen(dp=10 if mode == "field_card" else 5, kills=5)
    yield battle.settled("1-7")


@pytest.mark.parametrize(
    "mode",
    [
        "dynamic",
        "daily",
        "timed",
        "passive",
        "expired",
        "bad_hud",
        "stale",
        "intercept",
        "lost_track",
        "changed_camera",
        "special_daily",
        "special_timed",
        "special_pan",
        "field_daily",
        "field_timed",
        "field_card",
        "field_road",
        "field_stale",
        "field_uncertain",
        "field_expired",
        "field_changed",
    ],
)
def test_daily_flow_with_single_owner_and_real_parent_loop(tmp_path, monkeypatch, mode):
    opts = LIVE.copy()
    field = mode.startswith("field_")
    special = mode.startswith("special_") or field
    schedule = mode.removeprefix("special_").removeprefix("field_")
    if mode == "special_pan":
        schedule = "daily"
        opts.update(module_moving_camera=True, module_barless=True)
    track = (special and not field) or mode in {"intercept", "lost_track", "changed_camera"}
    if track:
        opts.update(
            module_tracking=True,
            module_reposition=True,
            module_intercept=True,
            module_intercept_distance=4,
            module_special=True,
        )
    if field:
        opts.update(
            module_special=True,
            module_mechanism=mode not in ("field_card", "field_road"),
            module_device_card=mode == "field_card",
            module_roadblock=mode == "field_road",
            module_field_stages=["1-7"],
            module_field_reserve=5,
            module_live_interval=3000,
        )
    if mode == "passive" or field:
        opts.update(module_live_skill=False, module_live_deploy=False, module_live_rescue=False)
    cfg, d = complex_jobs.setup(tmp_path, monkeypatch, **opts)
    if special:
        stage = combat_stats.forecasts()["1-7"]["analysis"]
        if mode == "special_pan":
            stage["dynamic_camera"] = True
        stage["analysis_only"] = "关卡内有禁用格"
        stage["special"] = {
            "reserved": [[5, 4]],
            "excluded": [],
            "active_groups": [],
            "tags": ["禁用格"],
            "dp_cap": 99,
            "normal_total": 7,
            "hostile_total": 7,
        }
        if mode == "field_card":
            stage["special"]["cards"] = [{"id": "trap_123_stmbot", "count": 1, "hidden": False}]
            folder = Path(cfg.accounts[0].maa_dir) / "resource/template/Battle/OperRole"
            folder.mkdir(parents=True)
            field_frames.role_mark().save(folder / "BattleOperRoleDrone.png")
        elif field:
            kind = "trap_020_roadblock" if mode == "field_road" else "trap_002_emp"
            stage["special"].update(
                reserved=[[4, 1]], devices=[{"id": kind, "at": [4, 1], "hidden": False}]
            )
    if track or field:
        tile = json.loads(d.tile.read_text())
        tile["view"] = [tracking.CAMERA]
        if special:
            from core.automation import module_calibration, module_jobs

            tile["view"].append([0.7, -5.3, -8.9])
            for row in tile["tiles"]:
                for cell in row:
                    cell.setdefault("heightType", int(cell["buildableType"] == 2))
            reviewed = module_jobs.digest(module_calibration.geometry(tile))
            monkeypatch.setattr(combat_stats, "views", lambda: {"1-7": reviewed})
        d.tile.write_text(json.dumps(tile))
    d.frames = complex_jobs.winner()
    # A simulated worker owns formation. Screen samples don't advance the navigation fixture.
    ctx, parent, child = Mock(), Mock(), Mock()
    for conn in (parent, child):
        conn.__enter__ = Mock(return_value=conn)
        conn.__exit__ = Mock(return_value=False)
    ctx.Pipe.return_value = (parent, child)
    ctx.Process.return_value.is_alive.return_value = False
    replies = [b"ready"]
    parent.poll.side_effect = lambda timeout: bool(replies)

    def receive():
        reply = replies.pop(0)
        if mode == "field_changed" and reply == b"ready":
            tile["tiles"][1][4]["heightType"] = 1
            d.tile.write_text(json.dumps(tile))
        return reply

    parent.recv_bytes.side_effect = receive
    controls = []

    def send(packet):
        if packet == b"start":
            d.tap_px(777, 333)
            if mode != "passive":
                replies.append(b"battle")
        elif packet == b"done":
            replies.append(b"finished")
        else:
            controls.append(packet)
            replies.append(b"step")

    parent.send_bytes.side_effect = send
    monkeypatch.setattr(copilot, "multiprocessing", SimpleNamespace(get_context=lambda _: ctx))
    monkeypatch.setattr(copilot, "_maa_is_running", lambda _: False)
    monkeypatch.setattr(copilot, "run_copilot", RUN)
    clock = iter(i * 0.25 for i in range(10000))
    monkeypatch.setattr(module_live, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    original = module_live.Director.follow

    def follow(controller, pipe, s, expect):
        frames = iter(
            [
                vision.screen(dp=50),
                vision.screen(dp=50),
                vision.screen(dp=5),
                vision.screen(dp=7),
                vision.screen(dp=35, life=2),
                vision.screen(dp=35, life=2),
                battle.settled("1-7"),
            ]
        )
        prev = s.capture
        prev_raw = s.adapter.capture_screen
        if track:
            synthetic = []
            # On the second lane the enemy has passed Fang's original tile (2,3).
            for x, dp in [(2.75, 1), (2.4, 1), (2.0, 35), (1.6, 35)]:
                image = vision.screen(dp=dp)
                art = tracking.frame((x, 3))
                strip = (80, 130, 1180, 480)
                image.image.paste(art.crop(strip), strip)
                synthetic.append(image)
            frames = iter([*synthetic, battle.settled("1-7")])
        if mode == "special_pan":
            import test_module_motion as motion

            # The moving foreground can issue warnings but a displaced camera
            # must inhibit even the otherwise affordable ordinary deployment.
            synthetic = []
            for n, x in enumerate((None, 4.5, 4, 3.5, 3, 2.5, 2, 1.5)):
                image = vision.screen(dp=45)
                strip = (0, 80, 1280, 592)
                art = motion.screen(x, scroll=n * 25)
                image.image.paste(art.crop(strip), strip)
                synthetic.append(image)
            frames = iter([*synthetic, battle.settled("1-7")])

        if field:
            frames = _scenery_samples(controller, mode, controls)

        def capture(*, battle_reader):
            assert callable(battle_reader)
            if mode == "bad_hud":
                return vision.screen(total=8)
            frame = next(frames)

            def fresh():
                if mode == "field_stale":
                    return vision.screen(dp=15, kills=5).image
                if mode == "stale":
                    return battle.settled("1-7").image
                return vision.screen(dp=35).image if mode == "lost_track" else frame.image

            s.adapter.capture_screen = fresh
            if mode == "passive" and "行动结束" in frame.text:
                replies.append(b"finished")
            return frame

        s.capture = capture
        try:
            return original(controller, pipe, s, expect)
        finally:
            s.capture = prev
            s.adapter.capture_screen = prev_raw

    monkeypatch.setattr(module_live.Director, "follow", follow)
    with api.client_for(tmp_path, cfg) as client:
        plan = (
            client.post(api.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            if schedule == "daily"
            else rot.preview(client, "timed" if schedule == "timed" else "now")
        )
        assert plan["executable_actions"] and "实战识别" in str(plan["actions"])
        if field:
            label = {"field_card": "水汽汽水瓶", "field_road": "覆盖道路障碍物"}.get(
                mode, "震撼装置"
            )
            assert label in str(plan["actions"])
        elif special:
            assert "避开 1 格" in str(plan["actions"]) and "备选部署" in str(plan["actions"])
        assert not d.taps and not ctx.Process.called
        if mode in ("expired", "changed_camera", "field_expired"):
            if mode == "field_expired":
                client.app.state.config.accounts[0].autopilot.daily.module_field_stages = ["1-12"]
            elif mode == "changed_camera":
                d.tile.write_text(json.dumps(tile | {"view": [[0, -4.5, -8]]}))
            else:
                client.app.state.config.accounts[0].autopilot.daily.module_live_limit = 1
            assert (
                api.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 409
            )
            assert not d.taps and not ctx.Process.called
            return
        if schedule == "timed":
            assert (
                api.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 202
            )
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = api.completed(client)
        elif schedule == "daily":
            result = combat.submit(client, plan)
        else:
            result = mat.execute(client, plan)
        if mode == "field_changed":
            assert not controls and (777, 333) not in d.taps and result["state"] != "completed", (
                result
            )
            assert "场地视角" in str(result)
            return
        if mode == "field_uncertain":
            assert result["state"] == "pending" and controls == [b"F\x00"], result["results"]
            assert not rot.preview(client)["executable_actions"]
            return
        if mode == "bad_hud":
            assert result["state"] == "pending" and not controls, result["results"]
            assert not rot.preview(client)["executable_actions"]
            return
        assert result["state"] == "completed", result["results"]
        receipt = client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"][0]
        assert receipt["facts"]["live"] and receipt["evidence"]["recorded"]
        report = receipt["evidence"]["live"]
        if mode == "field_road":
            assert controls and all(packet.startswith(b"D") for packet in controls)
            assert report["barrier_orders"] == report["barriers"] == 1
            assert report["deployments"] == len(controls)
            return
        if field:
            assert controls == ([] if mode == "field_stale" else [b"F\x00"])
            assert report["cards"] == int(mode == "field_card")
            assert report["devices"] + report["cards"] == len(controls)
            assert not (report["barrier_orders"] or report["barriers"])
            return
        if mode == "special_pan":
            assert not controls and report["camera_pans"] > 0
            assert report["tracked"] == report["warnings"] == report["barless_tracks"] == 1
            return
        if track:
            assert report["life"] == 3
            assert report["tracked"] == report["warnings"] == 1
            expected = int(special or mode == "intercept")
            assert report["repositions"] == report["interceptions"] == expected, (controls, report)
            assert report["deployments"] == len(controls) == expected
            assert not controls or controls[0].startswith(b"P")
            assert report["rescues"] == 0
            return
        assert report["life"] == 2 and report["frames"] >= 2
        active = mode in {"dynamic", "daily", "timed"}
        assert report["rescues"] == int(active)
        assert report["deployments"] == len(controls) == (2 if active else 0)
        assert ("steps" in ctx.Process.call_args.kwargs["kwargs"]) == (mode != "passive")
        assert ctx.Process.call_count == 1
