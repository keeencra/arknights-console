"""Lobby OCR on synthetic frames. No Windows OCR service or device is needed."""

from unittest.mock import Mock

import pytest
from PIL import Image

from core.adapters.emulator import EmulatorError
from core.automation import session
from core.automation.navigator import _button, matches_home_uid, read_game_screen
from core.automation.safety import EmergencyStopSignal
from core.config import AccountConfig, EmulatorConfig, EmulatorType

UID = "100020003"


def rows(*texts):
    return [{"text": text, "x": 1200, "y": 300, "w": 120, "h": 60} for text in texts]


def test_retry_preserves_raw_warnings_and_button_location():
    image = Image.new("RGB", (1280, 720))
    raw = rows("理智", "仓库", "支付密码")
    retry = rows("理智", "任务", "仓库", "采购中心", "ID: " + UID)
    ocr = Mock(side_effect=[raw, retry])
    lines = read_game_screen(image, ocr)
    assert [call.args[0].size for call in ocr.call_args_list] == [(1280, 720), (1920, 1080)]
    assert [row["text"] for row in lines].count("仓库") == 1
    assert "支付密码" in [row["text"] for row in lines]
    assert _button(image, lines, "采购中心") == (1260 / 1920, 330 / 1080)
    assert matches_home_uid(image, lines, UID, ocr)
    assert ocr.call_count == 2


def test_two_incomplete_passes_are_not_a_home_screen():
    image = Image.new("RGB", (1280, 720))
    raw = rows("理智", "仓库")
    ocr = Mock(side_effect=[raw, rows("任务", "好友", "ID:" + UID)])
    assert read_game_screen(image, ocr) == raw
    assert not matches_home_uid(image, raw, UID, ocr)


def test_drawer_never_retries():
    image = Image.new("RGB", (1280, 720))
    ocr = Mock(return_value=rows("首页", "理智", "仓库", "ID:" + UID))
    lines = read_game_screen(image, ocr, expect_home=True)
    assert not matches_home_uid(image, lines, UID, ocr)
    ocr.assert_called_once_with(image)


def test_sparse_text_is_retried_only_when_expecting_home():
    image = Image.new("RGB", (1280, 720))
    raw = rows("寻访")
    ocr = Mock(side_effect=[raw, raw, rows("理智", "仓库", "好友", "ID:" + UID)])
    assert read_game_screen(image, ocr) == raw
    assert ocr.call_count == 1
    lines = read_game_screen(image, ocr, expect_home=True)
    assert matches_home_uid(image, lines, UID, ocr)
    assert ocr.call_count == 3


def test_two_scales_cannot_disagree_on_uid():
    image = Image.new("RGB", (1280, 720))
    ocr = Mock(side_effect=[
        rows("理智", "仓库", "UID:100020004"),
        rows("理智", "任务", "仓库", "ID:" + UID),
    ])
    with pytest.raises(EmulatorError, match="UID"):
        read_game_screen(image, ocr)


def test_deduplication_cannot_turn_an_incomplete_label_into_a_match():
    image = Image.new("RGB", (1280, 720))
    retry = rows("理智", "任务", "仓库", "ID:", "仓库", UID)
    retry[-1]["x"] = 1325
    ocr = Mock(side_effect=[rows("理智", "仓库"), retry])
    with pytest.raises(EmulatorError, match="UID"):
        read_game_screen(image, ocr)


def test_split_id_on_retry_is_kept_together_even_if_digits_were_seen_before():
    image = Image.new("RGB", (1280, 720))
    retry = rows("理智", "任务", "仓库", "ID:", UID)
    retry[-1]["x"] = 1325
    ocr = Mock(side_effect=[rows("理智", "仓库", UID), retry])
    assert matches_home_uid(image, read_game_screen(image, ocr), UID, ocr)
    assert ocr.call_count == 2


@pytest.mark.parametrize("conflict", [False, True])
def test_session_checks_home_without_input(monkeypatch, conflict):
    account = AccountConfig(
        id="fixture", name="Test",
        emulator=EmulatorConfig(
            type=EmulatorType.NONE, adb_endpoint="fake-serial", expected_resolution=(1280, 720)
        ),
    )
    account.autopilot.expected_uid = UID
    account.autopilot.enabled = True
    adapter = Mock()
    adapter.bound_serial.return_value = "fake-serial"
    adapter.foreground_package.return_value = "com.hypergryph.arknights"
    adapter.capture_screen.return_value = Image.new("RGB", (1280, 720))
    monkeypatch.setattr(session, "create_emulator_adapter", lambda _: adapter)
    guard = Mock(emergency_stop=EmergencyStopSignal(), assert_can_apply=Mock())
    guard.safety.external_lock_paths = []
    live = session.LiveSession(account, guard, Mock(), session.Budget(1), Mock())
    passes = [rows("理智", "仓库"), rows("理智", "任务", "仓库")]
    if conflict:
        passes[0].extend(rows("ID:100020004"))
        passes[1].extend(rows("ID:" + UID))
    else:
        passes.extend([rows("ID:" + UID), rows("ID:" + UID)])
    reader = Mock(side_effect=passes)
    monkeypatch.setattr(session, "run_windows_ocr", reader)
    if conflict:
        with pytest.raises(session.ActionBlocked, match="UID"):
            live.home()
    else:
        assert "任务" in live.home().text
    assert reader.call_count == len(passes)
    adapter.tap_px.assert_not_called()
    adapter.swipe_px.assert_not_called()


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
def test_missing_label_requires_two_complete_crop_reads(size):
    image = Image.new("RGB", size, "gray")
    ocr = Mock(side_effect=[rows("ID: " + UID), rows("ID：" + UID)])
    assert matches_home_uid(image, rows("理智 任务 好友"), UID, ocr)
    assert [call.args[0].size for call in ocr.call_args_list] == [(776, 236)] * 2


@pytest.mark.parametrize("label", ["ID:100020004", "ID:100020003X", "ID:", "UID:1000200030"])
def test_never_override_conflicting_or_partial_label(label):
    image = Image.new("RGB", (1920, 1080))
    ocr = Mock(side_effect=AssertionError("a labelled mismatch must block immediately"))
    assert not matches_home_uid(image, rows("理智 任务 好友", label), UID, ocr)


@pytest.mark.parametrize("second", [[], rows(UID), rows("ID:100020004"), rows("ID:" + UID, "ID:" + UID)])
def test_one_good_crop_is_insufficient(second):
    image = Image.new("RGB", (1920, 1080))
    ocr = Mock(side_effect=[rows("ID:" + UID), second])
    assert not matches_home_uid(image, rows("理智 任务 好友"), UID, ocr)
