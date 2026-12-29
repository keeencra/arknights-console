"""Run a trusted Windows portable build on isolated synthetic profiles only."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def check(ok: object, message: str) -> None:
    if not ok:
        raise RuntimeError(message)
    print(f"PASS  {message}", flush=True)


def fixture(root: Path) -> Path:
    data = root / "isolated-data"
    accounts = []
    now = datetime.now(UTC).isoformat()
    for i, name in enumerate(("alpha", "beta"), 1):
        accounts.append(
            {
                "id": name,
                "name": "Test " + name,
                "maa_dir": None,
                "maa_export_dir": None,
                "emulator": {"type": "none"},
                "autopilot": {"enabled": False},
            }
        )
        archive = data / "accounts" / name
        archive.mkdir(parents=True)
        operators = [
            {"name": f"测试{name}{n}", "elite": 2, "level": 60, "rarity": 6} for n in range(i)
        ]
        if name == "alpha":
            operators[0].update(id="char_248_mgllan", name="麦哲伦", potential=1,
                                skill_level=7, skills=[0, 0, 0])
        depot = {"4003": 1200 * i, "7003": 1, "4005": i * 50, "4004": i * 10}
        for key, payload in (("Depot", {"data": depot}), ("OperBox", {"own_opers": operators})):
            (archive / f"latest_{key}Data.json").write_text(
                json.dumps({"syncTime": now, "done": True, **payload}), encoding="utf-8"
            )
    config = root / "fixture.json"
    config.write_text(
        json.dumps(
            {
                "data_dir": str(data.resolve()),
                "accounts": accounts,
                "safety": {"read_only_mode": True, "allow_spend_currency": False},
                "server": {"host": "127.0.0.1", "open_browser": False},
                "scheduler": {
                    "enabled": False,
                    "sandbox_mode": True,
                    "windows_task_prefix": "TestConsole-",
                },
            }
        ),
        encoding="utf-8",
    )
    return config


def listener(pid: int) -> int:
    # Query only the newly spawned process, never a pre-existing client or its default port.
    cmd = (
        f"Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -OwningProcess {pid} "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True,
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    value = result.stdout.strip()
    return int(value) if value.isdigit() else 0


@contextmanager
def launch(root: Path, config: Path, *, demo: bool):
    exe = root / "便携 测试" / "arknights-console.exe"
    args = [str(exe), "--no-browser", "--host", "127.0.0.1", "--port", "0"]
    if demo:
        args.append("--demo")
    else:
        args.extend(["--config", str(config)])
        # The isolated verifier never contacts the release feed.
        prefs = Path(json.loads(config.read_bytes())["data_dir"]) / "state/client-updates.json"
        prefs.parent.mkdir(parents=True, exist_ok=True)
        prefs.write_text('{"automatic":false}', encoding="utf-8")
    env = dict(os.environ, ARK_CONSOLE_CONFIG=str(config), TEMP=str(root), TMP=str(root))
    with subprocess.Popen(
        args, cwd=exe.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW
    ) as proc:
        port = 0
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline and proc.poll() is None:
                if port := listener(proc.pid):
                    break
                time.sleep(0.25)
            if not port or proc.poll() is not None:
                raise RuntimeError("未找到测试进程自己的本机监听端口")

            def api(path: str, body=None, *, method: str | None = None, expected: int = 200, headers=None):
                if proc.poll() is not None:
                    raise RuntimeError("测试进程已退出")
                image = isinstance(body, bytes)
                payload = body if body is None or image else json.dumps(body).encode()
                conn = HTTPConnection("127.0.0.1", port, timeout=40)
                try:
                    conn.request(
                        method or ("GET" if body is None else "POST"),
                        "/api/" + path,
                        body=payload,
                        headers={
                            "Content-Type": "image/png" if image else "application/json",
                            **(headers or {}),
                        },
                    )
                    response = conn.getresponse()
                    raw = response.read()
                    if response.status != expected:
                        raise RuntimeError(f"{path} 返回 {response.status}，预期 {expected}")
                    return json.loads(raw)
                finally:
                    conn.close()

            health = api("health")
            check(health.get("edition") == "local", "本地发布版")
            settings = api("config")
            cfg = settings["config"]
            check(
                health["forced_demo"] == demo
                and health["read_only_mode"]
                and not cfg["safety"]["allow_spend_currency"]
                and cfg["scheduler"]["sandbox_mode"]
                and not cfg["scheduler"]["enabled"]
                and (
                    settings["config_path"] is None
                    if demo
                    else Path(settings["config_path"]) == config
                    and Path(cfg["data_dir"]) == root / "isolated-data"
                )
                and all(
                    not a["maa_dir"]
                    and not a["maa_export_dir"]
                    and a["emulator"]["type"] == "none"
                    and not a["autopilot"]["enabled"]
                    for a in cfg["accounts"]
                ),
                "隔离配置与只读保护",
            )
            yield api
        finally:
            try:
                if (
                    port
                    and proc.poll() is None
                    and listener(proc.pid) == port
                    and proc.poll() is None
                ):
                    api("server/shutdown", {})
                    proc.wait(timeout=6)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=6)


def verify_ocr(api) -> None:
    picture = Image.new("RGB", (1280, 900), "#16212c")
    font = ImageFont.truetype("msyh.ttc", 42)
    draw = ImageDraw.Draw(picture)
    labels = [
        "活动任务",
        "通关 AB-1 0/1",
        "通关 AB-EX-2 突袭模式",
        "已完成",
        "蚀刻章套组",
        "共计 10 枚 已获得 7 枚",
        "剿灭模式",
        "1200/1800",
        "保全派驻",
        "20/60",
        "8/24",
    ]
    for i, label in enumerate(labels):
        draw.text((68, 20 + i * 78), label, font=font, fill="#eeeeee")
    buf = io.BytesIO()
    picture.save(buf, format="PNG")
    result = api("accounts/alpha/progress/inspect", buf.getvalue())
    check(
        result["verified"] is False
        and result["observations"]
        == {
            "missions": {"AB-1": "open", "AB-EX-2#f#": "done"},
            "annihilation": 1200,
            "medals": {"obtained": 7, "total": 10},
            "sss": {"strip": 20, "device": 8},
        },
        "Windows 中文 OCR 合成图试读",
    )
    check(api("accounts/alpha/briefing")["observations"] == {}, "图片试读没有写入进度")


def verify_sandbox(api, data: Path) -> None:
    sandbox = data / "sandbox_windows_tasks.json"
    tasks = api("overview")["tasks"]
    check(
        tasks["sandbox"] and not tasks["enabled"] and not tasks["items"] and not sandbox.exists(),
        "调度使用空白临时沙盒",
    )
    for action in ("sync", "clear"):
        path = "scheduler/" + action
        request = {"times": [{"time": "08:30", "purpose": "QA"}]} if action == "sync" else {}
        before = sandbox.read_bytes() if sandbox.exists() else None
        plan = api(path, request)
        check(
            plan["sandbox"]
            and plan["mode"] == "sandbox-dry-run"
            and plan["preview_id"]
            and (sandbox.read_bytes() if sandbox.exists() else None) == before,
            f"沙盒 {action} 预览无写入",
        )
        confirm = {**request, "preview_id": plan["preview_id"], "dry_run": False}
        applied = api(path, confirm)
        api(path, confirm, expected=409)
        tasks = api("overview")["tasks"]
        check(
            applied["verified"]
            and applied["mode"] == "sandbox"
            and tasks["sandbox"]
            and len(tasks["items"]) == int(action == "sync")
            and (action != "sync" or sandbox.is_file()),
            f"沙盒 {action} 回读及重复确认拦截",
        )


def verify_release(api) -> None:
    api("config", headers={"Origin": "https://external.invalid"}, expected=403)
    api("config", headers={"Host": "other.invalid"}, expected=403)
    for path in ("autopilot/run", "riic/alpha/day", "riic/alpha/day/stop"):
        api(path, {}, expected=405)
    for action in ("orders", "harvest", "day", "rotate"):
        api(
            "riic/alpha/device",
            {"action": action, "revision": "test"},
            headers={"X-Ark-Local": "skland"},
            expected=403,
        )
    cfg = api("config")["config"]
    cfg["scheduler"].update(enabled=True, sandbox_mode=False)
    api("config", cfg, method="PUT", expected=403)
    check(api("config")["config"]["scheduler"]["sandbox_mode"], "旧入口、跨站访问及真实调度已拦截")


def verify_files(api, data: Path) -> None:
    accounts = api("overview")["accounts"]
    check(all(a["shift"]["status"] == "unbound" and not a["shift"]["stage"]
              and not a["shift"]["ap"] for a in accounts), "未关联角色不沿用示例主线和理智")
    link = api("accounts/alpha/skland")
    check(not link["linked"] and not link["automatic"], "森空岛默认未关联且自动读取关闭")
    check(
        [
            (a["id"], a["box"]["total"], a["certs"]["green"], a["pulls"]["available"])
            for a in accounts
        ]
        == [("alpha", 1, 50, 3), ("beta", 2, 100, 5)],
        "双号档案与抽数分离",
    )
    health = api("doctor?check_network=false&check_device=false")
    check(health["summary"]["ok"] >= 2 and not health["summary"]["error"], "本地自检读取虚构导出")
    for name in ("alpha", "beta"):
        report = api(f"accounts/{name}/briefing")
        check(
            report["account_id"] == name
            and sorted(row["name"] for row in report["operators"]) == (
                ["麦哲伦"] if name == "alpha" else ["测试beta0", "测试beta1"]
            ),
            f"{name} 干员归属",
        )
    url = "accounts/alpha/modules"
    draft = {
        "account_id": "alpha", "revision": api(url)["revision"], "reserve": 0,
        "targets": [
            {"module": "uniequip_002_mgllan", "priority": 1, "level": 1},
            {"module": "uniequip_002_mgllan", "priority": 2, "level": 3},
        ],
    }
    preview = api(url + "/preview", draft)
    check(
        [s["start"] for s in preview["steps"]] == [0, 1] and not api(url)["steps"],
        "模组离线目录和分段试算",
    )
    saved = api(url, draft, method="PUT")
    api(url, draft, method="PUT", expected=409)
    check(
        saved == api(url) and not api("accounts/beta/modules")["steps"],
        "模组计划回读、旧版本拦截和双号隔离",
    )
    event = {"active_event": "模拟活动", "material_target": 80}
    api("operations/alpha", {"event": event}, method="PUT")
    operations = {a["account_id"]: a for a in api("operations")["accounts"]}
    check(
        operations["alpha"]["state"]["event"]["material_target"] == 80
        and operations["beta"]["state"]["event"]["material_target"] == 0
        and operations["alpha"]["computed"]["materials"]["issue"],
        "活动目标分离，缺预设时无补货建议",
    )
    for layout in ("243", "252", "153"):
        plan = api("riic/alpha/generate?layout=" + layout, {})
        target = data / "riic" / f"riic-alpha-{layout}.json"
        check(
            Path(plan["saved_path"]) == target
            and target.is_file()
            and plan["layout"] == layout
            and plan["operator_pool_size"] == 1,
            f"排班 {layout} 写入临时目录",
        )
    book = "accounts/beta/collection"
    change = {
        "revision": api(book)["revision"],
        "name": "测试章",
        "kind": "蚀刻章",
        "status": "追踪",
    }
    saved = api(book, change, method="PUT")
    api(book, change, method="PUT", expected=409)
    check(
        saved["items"][0]["status"] == "追踪" and not api("accounts/alpha/collection")["items"],
        "收藏分离与旧版本写入拦截",
    )
    key = api("snapshots", {"confirm": True})["id"]
    url = "snapshots/" + key
    api(
        book,
        {"revision": saved["revision"], "key": saved["items"][0]["key"], "status": "完成"},
        method="PUT",
    )
    changed = [r["name"] for r in api(url) if r["status"] == "有变化"]
    dest = Path(api(url + "/extract", {"confirm": True})["destination"]).resolve()
    check(
        dest.parent == data / "recovered"
        and len(changed) == 1
        and changed[0].endswith("-beta.json")
        and (dest / changed[0]).read_bytes() != (data / changed[0]).read_bytes()
        and api(book)["items"][0]["status"] == "完成",
        "快照差异与隔离解包，原文件保留",
    )


def verify_plans(api) -> None:
    for strategy, target in (
        ("progress", "AB-2"),
        ("materials", "AB-3"),
        ("ordered", "AB-1"),
        ("inspect", "示例地图"),
    ):
        opts = {"strategy": strategy, "rounds": 4, "scan_event": True}
        res = api("autopilot/simulate", opts)
        rows = res["decisions"]
        check(
            res["simulation"]
            and "plan_id" not in res
            and rows[1]["target"] == target
            and (strategy != "inspect" or [r["step"] for r in rows] == ["event_scan", "sss_scan"]),
            f"{strategy} 推演顺序与权限",
        )
    plan = api("autopilot/dry-run", {"strategy": "inspect", "rounds": 4})["plan"]
    check(
        plan["executable_actions"] == 0 and not api("autopilot/status")["pending"],
        "无可执行项和待核实记录",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True, help="Expected hash of a trusted test build")
    parser.add_argument("--prts", action="store_true", help="Query public PRTS for 2-1")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("需要 Windows 和本机中文 OCR")
    with tempfile.TemporaryDirectory(prefix="ark-portable-qa-") as folder:
        root = Path(folder).resolve()
        bundle = root / "便携 测试"
        with args.archive.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
            check(digest == args.sha256.lower(), f"包校验 {digest}")
            handle.seek(0)
            with zipfile.ZipFile(handle) as archive:
                archive.extractall(bundle)
        config = fixture(root)
        original = config.read_bytes()
        data = root / "isolated-data"
        with launch(root, config, demo=True) as api:
            shift = api("overview")["accounts"][0]["shift"]
            check(shift["phase"] == "pioneer" and shift["stage"]["code"] == "2-1",
                  "首页展示演示账号当前班次与主线")
            result = api("prts/recommend?stage=2-1&account_id=demo-doctor")
            check(result["stage"]["code"] == "2-1" and result["feasible_count"], "离线作业匹配")
            api("accounts/demo-doctor/prts/export", {
                "stage": "2-1", "job_id": 456, "revision": "0" * 64,
            }, expected=403)
            check(api("accounts/demo-doctor/skland")["demo"], "森空岛离线样例")
            exported = api("riic/demo-doctor/roster")["entries"]
            check(len(exported) > 50 and set(exported[0]) ==
                  {"id","own","name","elite","level","rarity","potential"}, "可露希尔练度导出")
            training = api("accounts/demo-doctor/training")
            schedule = api("riic/demo-doctor/generate?shift_mode=3shift&preview_only=true", {})
            review = schedule["review"]
            check(len(training["rows"][0]["steps"]) == 5 and training["totals"],
                  "常规培养目录、精英化及专精试算")
            check(review["minutes"] == 1440 and not review["issues"] and review["daily"]
                  and not schedule["saved_path"] and review["skills"],
                  "基建技能、三班覆盖及日产试算")
            check(api("riic/demo-doctor/import", schedule["schedule"])["review"] == review,
                  "排班 JSON 回读预览一致")
            early = api("riic/demo-doctor/generate?layout=132", {})
            check(early["review"]["developing"] and early["review"]["daily"] is None
                  and not early["recommended_tasks"] and not early["saved_path"]
                  and all(s["count"] == 13 for s in early["review"]["shifts"]),
                  "发展中基建按工位预览，不写排班或按满级估产")
            for shift in early["schedule"]["plans"]:
                shift.pop("period")
                shift["duration"] = 720
            restored = api("riic/demo-doctor/import?first_shift_time=09:15", early["schedule"])
            check(restored["review"]["developing"] and restored["review"]["minutes"] == 1440
                  and restored["review"]["shifts"][0]["period"] == [["09:15", "21:15"]]
                  and not restored["recommended_tasks"], "外站时长班表回读与跨午夜预览")
            check(
                api("overview")["mode"] == "demo" and not (data / "state").exists(),
                "演示与双号数据隔离",
            )
        with launch(root, config, demo=False) as api:
            verify_release(api)
            verify_files(api, data)
            verify_sandbox(api, data)
            verify_ocr(api)
            verify_plans(api)
            if args.prts:
                jobs = api("prts/recommend?stage=2-1&account_id=alpha")
                check(
                    not jobs["error"] and jobs["stage"]["code"] == "2-1" and jobs["items"],
                    "PRTS 公开关卡查询与本机匹配",
                )
        with launch(root, config, demo=False) as api:
            check(
                api("accounts/beta/collection")["items"][0]["status"] == "完成"
                and len(api("accounts/alpha/modules")["steps"]) == 2
                and api("autopilot/status")["state"] == "idle",
                "重启保留本地记录，托管不自启",
            )
        check(
            original == config.read_bytes() and not (data / "state/autopilot.sqlite3").exists(),
            "临时配置字节不变，未创建行动账本",
        )


if __name__ == "__main__":
    main()
