"""Exercise the first-sync adapters without running MAA, ADB, OCR or PowerShell."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from core.adapters import maa_runner
from core.automation import navigator
from core.automation.safety import EmergencyStopSignal
from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType


@pytest.fixture
def cfg(tmp_path: Path) -> AppConfig:
    # A byte-for-byte restore must preserve whitespace and the BOM.
    maa = tmp_path / "fixture"
    (maa / "config").mkdir(parents=True)
    (maa / "MAA.exe").touch()
    (maa / "config/gui.new.json").write_bytes(
        b'\xef\xbb\xbf{"Configurations": {"Default": {}}}\r\n'
    )
    config = AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[
            AccountConfig(
                id="test",
                name="Test",
                maa_dir=str(maa),
                emulator=EmulatorConfig(type=EmulatorType.NONE),
            )
        ],
    )
    config.accounts[0].emulator.adb_endpoint = "fake-serial"
    config.accounts[0].autopilot.expected_uid = "100001"
    return config


def screen(*labels):
    return [{"text": label, "x": 300, "y": 160, "w": 40, "h": 40} for label in labels]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Mock:
    deps = Mock()
    deps.probe.return_value.returncode = 0
    deps.probe.return_value.stdout = b"DONE\r\n"
    deps.launch.return_value.poll.return_value = 0
    deps.adapter.return_value.is_connected.return_value = True
    deps.adapter.return_value.bound_serial.return_value = "fake-serial"
    deps.adapter.return_value.foreground_package.return_value = "com.hypergryph.arknights"
    deps.adapter.return_value.capture_screen.return_value = Image.new("RGB", (1280, 720))
    deps.ocr.return_value = []
    monkeypatch.setattr(maa_runner.subprocess, "run", deps.probe)
    monkeypatch.setattr(maa_runner.subprocess, "Popen", deps.launch)
    monkeypatch.setattr(navigator, "create_emulator_adapter", deps.adapter)
    monkeypatch.setattr(navigator, "run_windows_ocr", deps.ocr)
    monkeypatch.setattr(navigator, "parse_terminal_screen", Mock(return_value={}))
    monkeypatch.setattr(navigator, "parse_cert_store_screen", Mock(return_value={}))
    return deps


@pytest.mark.parametrize("blocked_by", ["read_only", "emergency_stop"])
def test_adapters_block_before_probing(cfg: AppConfig, fake: Mock, blocked_by: str) -> None:
    signal = EmergencyStopSignal()
    if blocked_by == "emergency_stop":
        cfg.safety.read_only_mode = False
        signal.trigger()

    maa = maa_runner.run_maa_wakeup_and_update(cfg.accounts[0], cfg, signal)
    nav = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg, signal)
    assert not maa.ok and not nav.ok
    assert maa.stopped == nav.stopped == signal.is_triggered
    assert not Path(cfg.data_dir).exists()
    fake.probe.assert_not_called()
    fake.launch.assert_not_called()
    fake.adapter.assert_not_called()


@pytest.mark.parametrize("probe_code", [10, 1])
def test_existing_or_unknown_maa_is_left_alone(cfg: AppConfig, fake: Mock, probe_code: int) -> None:
    cfg.safety.read_only_mode = False
    fake.probe.return_value.returncode = probe_code
    result = maa_runner.run_maa_wakeup_and_update(cfg.accounts[0], cfg)
    assert not result.ok and result.restored_config
    assert "Stop-Process" not in str(fake.probe.call_args)
    fake.launch.assert_not_called()
    assert not Path(cfg.data_dir).exists()


def test_stop_during_maa_only_terminates_own_child_and_restores(cfg: AppConfig, fake: Mock) -> None:
    cfg.safety.read_only_mode = False

    class StopDuringWait(EmergencyStopSignal):
        def wait(self, timeout: float) -> bool:
            self.trigger()
            return True

    signal = StopDuringWait()
    gui = Path(cfg.accounts[0].maa_dir) / "config/gui.new.json"
    original = gui.read_bytes()
    child = fake.launch.return_value
    child.poll.return_value = None

    def launch(*args, **kwargs):
        assert b"UserDataUpdate" in gui.read_bytes()
        return child

    fake.launch.side_effect = launch
    result = maa_runner.run_maa_wakeup_and_update(cfg.accounts[0], cfg, signal)
    assert not result.ok and result.stopped and result.restored_config
    child.terminate.assert_called_once_with()
    child.wait.assert_called_once()
    fake.probe.assert_called_once()
    assert gui.read_bytes() == original


@pytest.mark.parametrize("exit_code", [0, 1, None])
def test_maa_always_restores_config(cfg: AppConfig, fake: Mock, exit_code: int | None) -> None:
    cfg.safety.read_only_mode = False
    gui = Path(cfg.accounts[0].maa_dir) / "config/gui.new.json"
    original = gui.read_bytes()
    if exit_code is None:
        fake.launch.side_effect = OSError("mock launch failure")
    else:
        fake.launch.return_value.poll.return_value = exit_code
    result = maa_runner.run_maa_wakeup_and_update(cfg.accounts[0], cfg, EmergencyStopSignal())
    assert result.ok == (exit_code == 0)
    assert result.restored_config and gui.read_bytes() == original
    fake.launch.return_value.terminate.assert_not_called()


@pytest.mark.parametrize("transient", [True, False])
def test_maa_restoration_failure_preserves_backup(
    cfg: AppConfig, fake: Mock, monkeypatch: pytest.MonkeyPatch, transient: bool
) -> None:
    cfg.safety.read_only_mode = False
    gui = Path(cfg.accounts[0].maa_dir) / "config/gui.new.json"
    original = gui.read_bytes()
    publish = maa_runner._replace_bytes
    attempts = 0

    def deny_restore(path: Path, data: bytes) -> None:
        nonlocal attempts
        if path == gui and data == original:
            attempts += 1
            if not transient or attempts == 1:
                raise PermissionError("mock sharing violation")
        publish(path, data)

    monkeypatch.setattr(maa_runner, "_replace_bytes", deny_restore)
    result = maa_runner.run_maa_wakeup_and_update(cfg.accounts[0], cfg)
    assert result.ok == result.restored_config == transient
    backup = Path(cfg.data_dir) / "backups/maa_gui_test.bak.json"
    assert backup.read_bytes() == original
    if transient:
        assert gui.read_bytes() == original
    else:
        assert str(backup) in result.message


def test_stop_during_ocr_prevents_taps(cfg: AppConfig, fake: Mock) -> None:
    cfg.safety.read_only_mode = False
    signal = EmergencyStopSignal()

    def stop_on_ocr(image):
        signal.trigger()
        return [{"text": "理智 任务 好友"}]

    fake.ocr.side_effect = stop_on_ocr
    result = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg, signal)
    assert not result.ok and result.stopped
    assert fake.adapter.return_value.stop_signal is signal
    fake.adapter.return_value.tap_normalized.assert_not_called()
    fake.adapter.return_value.swipe_normalized.assert_not_called()


def test_stop_after_home_button_prevents_followup_input(cfg: AppConfig, fake: Mock) -> None:
    cfg.safety.read_only_mode = False
    signal = EmergencyStopSignal()
    adapter = fake.adapter.return_value
    fake.ocr.return_value = screen("理智 任务 好友", "UID:100001", "采购中心")
    adapter.tap_normalized.side_effect = lambda *_: signal.trigger()
    result = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg, signal)
    assert not result.ok and result.stopped
    adapter.tap_normalized.assert_called_once_with(0.25, 0.25)
    adapter.capture_screen.assert_called_once()
    assert not Path(cfg.data_dir).exists()


def test_stop_after_shop_ocr_prevents_swipe_and_return_home(cfg: AppConfig, fake: Mock) -> None:
    cfg.safety.read_only_mode = False

    class NoDelaySignal(EmergencyStopSignal):
        def wait(self, timeout: float) -> bool:
            return self.is_triggered

    signal = NoDelaySignal()

    def read(image):
        if fake.ocr.call_count == 4:
            signal.trigger()
        return [
            screen("理智 任务 好友", "UID:100001", "终端"),
            screen("《测试》活动已开放"),
            screen("测试", "活动商店"),
            screen("活动商店", "限购"),
        ][fake.ocr.call_count - 1]

    fake.ocr.side_effect = read
    navigator.parse_terminal_screen.return_value = {"event_name": "测试"}
    result = navigator.run_handsfree_game_collection(
        cfg.accounts[0], cfg, signal, collect_certs=False
    )
    assert not result.ok and result.stopped
    assert fake.ocr.call_count == 4
    assert fake.adapter.return_value.tap_normalized.call_count == 3
    fake.adapter.return_value.swipe_normalized.assert_not_called()
    assert not Path(cfg.data_dir).exists()


@pytest.mark.parametrize("mismatch", ["uid", "app", "serial", "ambiguous", "button", "dialog"])
def test_navigation_requires_matching_identity_and_target(cfg, fake, mismatch):
    cfg.safety.read_only_mode = False
    device = fake.adapter.return_value
    labels = ["理智 好友 任务", "UID:100001", "采购中心"]
    if mismatch == "uid":
        labels[1] = "UID:1000010"
    elif mismatch == "app":
        device.foreground_package.return_value = "unknown.app"
    elif mismatch == "serial":
        device.bound_serial.return_value = "other"
    elif mismatch == "ambiguous":
        labels.append("UID:100002")
    elif mismatch == "dialog":
        labels.append("确认购买")
    else:
        labels[2] = "采购心"
    fake.ocr.return_value = screen(*labels)
    result = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg)
    assert not result.ok and not result.stopped
    device.tap_normalized.assert_not_called()
    device.swipe_normalized.assert_not_called()
    assert not Path(cfg.data_dir).exists()


def test_navigation_rechecks_foreground_after_ocr(cfg, fake):
    cfg.safety.read_only_mode = False
    device = fake.adapter.return_value
    fake.ocr.return_value = screen("理智 任务 好友", "UID:100001", "采购中心")
    device.foreground_package.side_effect = ["com.hypergryph.arknights", "other"]
    result = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg)
    assert not result.ok
    device.tap_normalized.assert_not_called()


@pytest.mark.parametrize("state", ["unknown", "changed", "wrong-home", "depot"])
def test_warehouse_exit_needs_preverified_account_and_two_matching_frames(
    cfg, fake, monkeypatch, state
):
    cfg.safety.read_only_mode = False
    reader = Mock()
    reader.home.side_effect = [True, True, True, False, False, state != "wrong-home"]
    monkeypatch.setattr(navigator, "reader_for", lambda _: reader)
    signal = EmergencyStopSignal()
    monkeypatch.setattr(signal, "wait", lambda _: False)
    nav = navigator.prepare_maa_navigation(cfg.accounts[0], cfg, signal)
    reader.line.side_effect = lambda image, rect, threshold: {
        502: "基础物品", 594: "养成材料", 686: "特别纪念", 685: "保险库"
    }.get(int(rect[0] / 1.25), "") if state != "unknown" else ""
    if state == "changed":
        device = fake.adapter.return_value
        im = device.capture_screen.return_value
        device.capture_screen.side_effect = [im, im, Image.new("RGB", im.size, "white")]
    if state == "depot":
        navigator._leave_depot(nav)
    else:
        from core.adapters.emulator import EmulatorError

        with pytest.raises(EmulatorError):
            navigator._leave_depot(nav)
    assert fake.adapter.return_value.tap_normalized.call_count == int(state in ("depot", "wrong-home"))


def test_maa_rejects_unrelated_profile_before_writing_or_starting(cfg, fake):
    cfg.safety.read_only_mode = False
    acc = cfg.accounts[0]
    acc.emulator.type = EmulatorType.GENERIC_ADB
    gui = Path(acc.maa_dir) / "config/gui.new.json"
    original = gui.read_bytes()
    result = maa_runner.run_maa_wakeup_and_update(acc, cfg)
    assert not result.ok and "地址" in result.message
    assert gui.read_bytes() == original
    fake.launch.assert_not_called()


def test_verified_navigation_collects_current_account_and_returns_home(cfg, fake, monkeypatch):
    cfg.safety.read_only_mode = False
    signal = EmergencyStopSignal()
    monkeypatch.setattr(signal, "wait", lambda seconds: False)
    monkeypatch.setattr(navigator, "parse_cert_store_screen", lambda image: {"green_certs": 42})
    monkeypatch.setattr(navigator, "parse_terminal_screen", lambda image: {
        "event_name": "测试", "annihilation_orundum": 123,
    })
    home = screen("理智 任务 好友", "UID:100001", "采购中心")
    drawer = screen("首页", "终端", "采购中心")
    shop = screen("活动商店", "D32钢 剩余 2")
    fake.ocr.side_effect = [
        home, screen("凭证交易所"), screen("资质凭证"),
        screen("资质凭证"), drawer, screen("《测试》活动已开放"),
        screen("测试", "活动商店"), shop, shop, drawer, home,
    ]
    result = navigator.run_handsfree_game_collection(cfg.accounts[0], cfg, signal, shop_pages=1)
    assert result.ok and result.activity_shop["items"][0]["name"] == "D32钢"
    assert result.activity_shop["scanned_at"]
    assert result.steps[-1]["step"] == "return_home"
    assert fake.adapter.return_value.tap_normalized.call_count == 8
    assert navigator._load_raw_store(Path(cfg.data_dir))["test"]["certs"]["green_certs"] == 42
