"""Run one local MAA Copilot job in a disposable worker, never the user's MAA GUI."""

from __future__ import annotations

import ctypes
import json
import multiprocessing
import os
import tempfile
import time
from collections.abc import Callable
from multiprocessing.connection import Connection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.adapters.maa_runner import _maa_is_running
from core.services.local_files import checked_path

if TYPE_CHECKING:
    from core.automation.module_live import Director
    from core.automation.session import LiveSession

# Deliberately exclude Click, Swipe, MoveCamera and arbitrary device/coordinate commands.
_BATTLE_ACTIONS = {
    "Deploy",
    "Skill",
    "Retreat",
    "SpeedUp",
    "BulletTime",
    "SkillUsage",
    "Output",
    "SkillDaemon",
    "ResetStopwatch",
    "部署",
    "技能",
    "撤退",
    "二倍速",
    "子弹时间",
    "技能用法",
    "打印",
    "摆完挂机",
    "重置全局计时器",
}
_KILL_ADB_ON_EXIT = 5
_DIRECTIONS = ("Left", "Right", "Up", "Down", "None", "左", "右", "上", "下", "无")
_TARGET_ACTIONS = (
    "Skill",
    "Retreat",
    "BulletTime",
    "SkillUsage",
    "技能",
    "撤退",
    "子弹时间",
    "技能用法",
)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("作业中包含重复字段。")
    return values


def _matches_stage(name: str, stage: str, maa_dir: str | None) -> bool:
    if name == stage:
        return True
    if not maa_dir or not name or "#" in name:
        return False
    # Standard MAA files can identify the same map by name, stageId or levelId.
    try:
        folder = "resource/Arknights-Tile-Pos/"
        catalog = checked_path(Path(maa_dir), folder + "overview.json")
        if not catalog.exists():
            catalog = checked_path(Path(maa_dir), folder + "summary.json")
        if catalog.stat().st_size > 4 * 1024 * 1024:
            return False
        index = json.loads(catalog.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(index, dict):
        return False
    codes = {
        str(row.get("code"))
        for row in index.values()
        if isinstance(row, dict)
        and name in (row.get("name"), row.get("stageId"), row.get("levelId"))
    }
    return codes == {stage}


def _valid_name(name: Any) -> bool:
    return isinstance(name, str) and bool(name.strip()) and name.isprintable()


def _check_unit_fields(row: dict[str, Any]) -> None:
    for key in ("skill", "skill_usage"):
        if type(row.get(key, 0)) is not int or row.get(key, 0) not in range(4):
            raise ValueError("作业技能编号或用法超出范围。")
    if not isinstance(row.get("role", ""), str):
        raise ValueError("干员职业应为英文名称。")  # noqa: TRY004
    if type(row.get("skill_times", 1)) is not int or row.get("skill_times", 1) < 0:
        raise ValueError("技能使用次数无效。")


def validate_job(stage: str, data: bytes, maa_dir: str | None = None) -> None:
    """Reject mismatched maps or commands that can act outside ordinary battles."""
    if not data or len(data) > 2 * 1024 * 1024:
        raise ValueError("作业为空或大于 2 MiB。")
    try:
        job = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("作业不是有效且字段唯一的 JSON。") from exc
    if (
        not isinstance(job, dict)
        or not job.get("stage_name")
        or not isinstance(job["stage_name"], str)
    ):
        raise ValueError("作业未指定 stage_name。")
    if not _matches_stage(job["stage_name"], stage, maa_dir) or job.get("is_raid"):
        raise ValueError(f"未能核对 {stage} 普通难度作业。")
    if any(key in job for key in ("copilot_list", "use_sanity_potion", "loop_times", "filename")):
        raise ValueError("作业不应包含任务队列、补理智、循环或文件参数。")
    actions = job.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 1000:
        raise ValueError("作业必须包含 1 至 1000 条战斗指令。")
    for action in actions:
        if not isinstance(action, dict) or not action:
            raise ValueError("无效战斗指令。")
        kind = action.get("type", "Deploy")
        if (
            not isinstance(kind, str)
            or kind not in _BATTLE_ACTIONS
            or any(key in action for key in ("rect", "begin", "end", "start_rect", "end_rect"))
        ):
            raise ValueError("只支持标准战斗指令，禁止直接点击、滑动和未知动作。")
        point = action.get("location")
        if point is not None and not (
            isinstance(point, list)
            and len(point) == 2
            and all(type(n) is int and 0 <= n < 32 for n in point)
        ):
            raise ValueError("作业中的战场格子坐标无效。")
        _check_unit_fields(action)
        if kind in ("Deploy", "部署") and (
            not _valid_name(action.get("name"))
            or point is None
            or action.get("direction") not in _DIRECTIONS
        ):
            raise ValueError("部署指令缺少有效的干员、位置或朝向。")
        if kind in _TARGET_ACTIONS and point is None and not _valid_name(action.get("name")):
            raise ValueError("战斗指令未指定目标。")
        if kind in ("SkillUsage", "技能用法") and "skill_usage" not in action:
            raise ValueError("战斗指令未指定技能用法。")
    if not isinstance(job.get("opers", []), list) or not isinstance(job.get("groups", []), list):
        raise ValueError("无效的编队格式。")  # noqa: TRY004
    units = list(job.get("opers", []))
    for group in job.get("groups", []):
        if (
            not isinstance(group, dict)
            or not _valid_name(group.get("name"))
            or not isinstance(group.get("opers"), list)
            or not group["opers"]
        ):
            raise ValueError("无效的作业干员组。")
        units.extend(group["opers"])
    for unit in units:
        if not isinstance(unit, dict) or not _valid_name(unit.get("name")):
            raise ValueError("无效的作业干员。")
        _check_unit_fields(unit)


def _load_core(root: Path) -> Any:
    """Signatures from MAA's include/AsstCaller.h. Do this in the worker only."""
    native = ctypes.WinDLL(str(root / "MaaCore.dll"))
    handle, string, ok, number = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint8, ctypes.c_int32
    signatures = {
        "AsstSetUserDir": (ok, [string]),
        "AsstLoadResource": (ok, [string]),
        "AsstCreate": (handle, []),
        "AsstSetInstanceOption": (ok, [handle, number, string]),
        "AsstAsyncConnect": (number, [handle, string, string, string, ok]),
        "AsstConnected": (ok, [handle]),
        "AsstAppendTask": (number, [handle, string, string]),
        "AsstStart": (ok, [handle]),
        "AsstRunning": (ok, [handle]),
        "AsstStop": (ok, [handle]),
        "AsstDestroy": (None, [handle]),
    }
    for name, (returns, args) in signatures.items():
        func = getattr(native, name)
        func.restype = returns
        func.argtypes = args
    return native


class JobRejected(RuntimeError):
    """MAA refused the job before the worker was permitted to start."""


def _drive_core(core: Any, pipe: Connection, root: Path, work: Path, adb: str, serial: str,
                formation_index: int = 0, *, formation: bool = True, support: str = "",
                steps: dict | None = None) -> None:
    if support and (not formation or not 1 <= formation_index <= 4):
        raise ValueError("借助战需要已授权的可编辑编队。")
    if not core.AsstSetUserDir(str(work).encode()) or not core.AsstLoadResource(str(root).encode()):
        raise RuntimeError("无法初始化 MAA 独立用户目录或加载资源。")
    native = None
    if steps is not None:
        from core.automation.module_steps import NativeSteps

        native = NativeSteps(core, steps, root=root, work=work)
    handle = native.create() if native else core.AsstCreate()
    if not handle:
        raise RuntimeError("无法创建 MAA 实例。")
    try:
        if not core.AsstSetInstanceOption(handle, _KILL_ADB_ON_EXIT, b"0"):
            raise RuntimeError("当前 MaaCore 无法关闭退出时终止 ADB 的选项。")
        if not core.AsstAsyncConnect(
            handle, adb.encode(), serial.encode(), b"General", 1
        ) or not core.AsstConnected(handle):
            raise RuntimeError("MaaCore 无法连接已核对的设备。")
        params = {
            "filename": str(work / "job.json"),
            "loop_times": 1,
            "use_sanity_potion": False,
            "formation": formation,
            "ignore_requirements": False,
            "add_trust": False,
            "support_unit_usage": 1 if support else 0,
        }
        if formation and formation_index:
            params["formation_index"] = formation_index
        opening = core.AsstAppendTask(handle, b"Copilot", json.dumps(params).encode())
        if opening <= 0:
            raise JobRejected("MAA 拒绝该作业，请检查地图资源及作业格式。")
        if native and not native.prepare(handle, opening):
            raise JobRejected("本机 MaaCore 不支持演练要求的单步作战，未启动关卡。")
        # Never start autonomously. The parent has to verify the page again and persist intent.
        pipe.send_bytes(b"ready")
        if not pipe.poll(90) or pipe.recv_bytes() != b"start":
            return
        if not core.AsstStart(handle):
            raise RuntimeError("MAA 作业启动失败，请核对设备状态。")
        while core.AsstRunning(handle):
            # Abort on cancellation or loss of the parent connection.
            if pipe.poll(0.2):
                return
        if native:
            native.serve(pipe, handle)
    finally:
        core.AsstStop(handle)
        core.AsstDestroy(handle)
    # Completion of the native task is NOT evidence that the battle succeeded.
    pipe.send_bytes(b"finished")


def _worker(pipe: Connection, root: Path, work: Path, adb: str, serial: str,
            formation_index: int = 0, formation: bool = True, support: str = "",
            steps: dict | None = None) -> None:
    with pipe:
        try:
            os.chdir(work)
            with os.add_dll_directory(str(root)):
                core = _load_core(root)
                _drive_core(core, pipe, root, work, adb, serial, formation_index,
                            formation=formation, support=support, steps=steps)
        except JobRejected:
            pipe.send_bytes(b"rejected")
        except RuntimeError as exc:
            pipe.send_bytes(str(exc).encode())
        except (OSError, AttributeError):
            pipe.send_bytes("无法运行 MaaCore，请检查安装目录、版本和依赖。".encode())


def _expect(pipe: Connection, message: bytes, session: LiveSession, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session.check()
        if pipe.poll(0.4):
            response = pipe.recv_bytes()
            if message == b"ready" and response == b"rejected":
                raise JobRejected("MAA 拒绝该作业，请检查地图资源及作业格式。")
            if response != message:
                raise RuntimeError(response.decode(errors="replace"))
            return
    raise RuntimeError("MAA 等待超时，已停止客户端启动的作业。")


def run_copilot(session: LiveSession, stage: str, recheck: Callable[[], None], *,
                job_data: bytes | None = None, formation_index: int = 0,
                submit: Callable[[], None] | None = None, formation: bool = True,
                support: str = "", live: Director | None = None) -> None:
    """Run the exact bytes confirmed during preview, once, against the bound serial."""
    if type(formation) is not bool or (
        not formation and (formation_index or submit is None or job_data is None
                           or session.step != "module_training")
    ):
        raise ValueError("固定编队只允许使用已演练的模组前置作业。")
    if support:
        if (not formation or not 1 <= formation_index <= 4 or job_data is None
                or submit is None or session.step != "module_training" or not _valid_name(support)):
            raise ValueError("借助战只允许用于已演练的模组自动编队。")
        policy = session.account.autopilot.daily
        if not policy.module_support or (policy.module_support_names and support not in policy.module_support_names):
            raise ValueError("本号未授权借用该助战干员。")
    if os.name != "nt" or not session.account.maa_dir:
        raise RuntimeError("本地作业要求 Windows 和已配置的 MAA 安装目录。")
    root = Path(session.account.maa_dir).resolve()
    if not (root / "MaaCore.dll").is_file() or not (root / "resource").is_dir():
        raise RuntimeError("未找到 MaaCore.dll 或 MAA 资源目录。")
    if not session.adb_path or not session.serial or _maa_is_running(root / "MAA.exe"):
        raise RuntimeError("请使用独立空闲的 MAA 目录和明确绑定的设备。")
    job = session.jobs[stage] if job_data is None else job_data
    validate_job(stage, job, str(root))
    steps = None
    if live is not None:
        from core.automation.module_live import Director, authorized

        if (type(live) is not Director or session.step != "module_training" or support
                or not formation or not 1 <= formation_index <= 4 or submit is None
                or job_data is None or live.stage != stage or live.meta["slot"] != formation_index
                or live.job != json.loads(job) or not authorized(session.account.autopilot.daily, live.meta)):
            raise ValueError("仅允许已演练的本地复杂作业启用实战调整。")
        if live.dynamic:
            steps = live.worker_plan()
            job = json.dumps(live.opening()).encode()
            validate_job(stage, job, str(root))
    if support:
        compiled = json.loads(job, object_pairs_hook=_unique_keys)
        if compiled.get("groups") or sum(o["name"] == support for o in compiled.get("opers", [])) != 1:
            raise ValueError("借用的干员与演练编队不符。")
    session.check()
    ctx = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="arkconsole-copilot-") as folder:
        work = Path(folder)
        (work / "job.json").write_bytes(job.removeprefix(b"\xef\xbb\xbf"))
        parent, child = ctx.Pipe()
        process = ctx.Process(
            target=_worker,
            args=(child, root, work, str(session.adb_path), session.serial),
            kwargs={"formation_index": formation_index, "formation": formation,
                    **({"steps": steps} if steps else {}),
                    **({"support": support} if support else {})},
            daemon=True,
        )
        with parent, child:
            process.start()
            child.close()
            try:
                _expect(parent, b"ready", session, 120)
                if _maa_is_running(root / "MAA.exe"):
                    raise RuntimeError("检测到 MAA 已在运行，已取消作业。")
                recheck()
                if live is not None:
                    live.verify_view(session.account.maa_dir)
                if submit is None:
                    session.begin(stage, {"method": "copilot", "difficulty": "normal"})
                else:
                    submit()
                session.check()
                parent.send_bytes(b"start")
                if live is None:
                    _expect(parent, b"finished", session, 900)
                else:
                    live.follow(parent, session, _expect)
            except (EOFError, BrokenPipeError) as exc:
                raise RuntimeError("MAA 作业进程意外退出。") from exc
            finally:
                parent.close()
                process.join(timeout=3)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=3)
                process.close()
