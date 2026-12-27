"""Amiya form screens using synthetic OCR and a session with no external adapter."""

from unittest.mock import Mock

import pytest
import test_battles as battle
import test_operator_daily as op
import test_training_daily as tr

from core.automation import module_forms as forms
from core.automation.session import ActionBlocked

JOB = {"name": "阿米娅", "operator": "char_002_amiya", "elite": 2, "level": 60}
STATE = {"templates": {}}
CONFIRM = ("确认升变", 972, 611)


def detail(role, *extra, level=60):
    return tr.page(
        ("返回", 76, 38),
        "阿米娅",
        "精英阶段2",
        f"当前等级{level}",
        "信赖",
        "潜能",
        f"当前职业:{forms.LABELS[role]}",
        ("升变", 344, 560),
        *extra,
    )


def frames(before, after, *, level=60):
    path = [
        op.home(),
        tr.page("干员列表", ("阿米娅", 410, 299)),
        detail(before, level=level),
    ]
    if before != after:
        path += [
            tr.page(
                "阿米娅",
                "选择升变职业",
                f"当前职业:{forms.LABELS[before]}",
                (f"{forms.LABELS[after]}(已解锁)", 607, 316),
            ),
            tr.page(
                "阿米娅",
                f"当前职业:{forms.LABELS[before]}",
                f"目标职业:{forms.LABELS[after]}",
                "无消耗",
                CONFIRM,
            ),
            detail(after, level=level),
        ]
    return [*path, op.home()]


def locked_frames(before="CASTER", desired="MEDIC", *, level=60, direct=False):
    path = frames(before, before, level=level)
    if direct:
        gate = {"WARRIOR": "JT8-2", "MEDIC": "14-22"}[desired]
        path[2].lines[-1]["text"] = f"通关{gate}后解锁{forms.LABELS[desired]}"
        return path
    picker = tr.page(
        ("返回", 76, 38),
        "阿米娅",
        "选择职业",
        f"当前职业:{forms.LABELS[before]}",
        (f"{forms.LABELS[desired]}(未解锁)", 607, 316),
    )
    return [*path[:3], picker, detail(before, level=level), op.home()]


def verify_frames(before="CASTER", desired="MEDIC", *, level=60, auto=False):
    if auto:
        return frames(desired, desired, level=level)
    path = locked_frames(before, desired, level=level)
    path[3].lines[-1]["text"] = f"{forms.LABELS[desired]}(已解锁)"
    return path


def session(path):
    s = battle.Session(*path[1:])
    s.home = Mock(return_value=path[0])
    s.pending = False

    def reserve(before, after):
        s.begin("升变", (before, after))
        s.pending = True

    return s, Mock(side_effect=reserve)


@pytest.mark.parametrize(
    "before, after",
    [
        ("CASTER", "WARRIOR"),
        ("WARRIOR", "MEDIC"),
        ("MEDIC", "CASTER"),
        ("WARRIOR", "CASTER"),
        ("MEDIC", "WARRIOR"),
        ("CASTER", "MEDIC"),
    ],
)
def test_switch_claim_then_readback_and_home(before, after):
    s, submit = session(frames(before, after))
    assert forms.perform(s, STATE, JOB, after, submit, expected=before)
    submit.assert_called_once_with(before, after)
    assert s.actions[-3:] == [
        ("begin", "升变", (before, after)),
        ("tap", 972, 611),
        ("tap", 76, 38),
    ]
    assert s.home.call_count == 2


def test_separate_unlock_badge_on_correct_tile():
    path = frames("CASTER", "MEDIC")
    path[3] = tr.page(
        "阿米娅", "选择职业", "当前职业:术师", ("咒愈师", 700, 330), ("已解锁", 700, 358)
    )
    s, submit = session(path)
    assert forms.perform(s, STATE, JOB, "MEDIC", submit)
    assert ("tap", 700, 330) in s.actions


def test_no_action_if_already_restored():
    s, submit = session(frames("CASTER", "CASTER"))
    assert not forms.perform(s, STATE, JOB, "CASTER", submit, expected="MEDIC")
    assert s.home.call_count == 2 and not submit.called and not s.claims
    assert ("tap", 344, 560) not in s.actions


@pytest.mark.parametrize(
    "alter", [{"name": "阿米娅2"}, {"operator": "char_1001_amiya2"}, {"elite": 1}]
)
def test_do_not_navigate_for_unrelated_job(alter):
    s, submit = session(frames("CASTER", "MEDIC"))
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB | alter, "MEDIC", submit)
    assert not s.actions and not submit.called


def test_no_restoration_if_user_switched_to_third_profession():
    s, submit = session(frames("WARRIOR", "CASTER"))
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB, "CASTER", submit, expected="MEDIC")
    assert not submit.called and ("tap", 344, 560) not in s.actions


@pytest.mark.parametrize(
    "index,problem",
    [
        (2, "专精训练中"),
        (2, "当前职业:先锋"),
        (2, "职业:近卫"),
        (2, "职业:先锋"),
        (2, "职业切换"),
        (2, "无法升变"),
        (3, "医疗未解锁"),
        (3, "阿米娅"),
        (3, "拉普兰德"),
        (3, "医疗已解锁"),
        (3, "医疗"),
        (3, "咒愈师可切换"),
        (3, "解锁条件"),
        (4, "当前职业:医疗"),
        (4, "目标职业:近卫"),
        (4, "花费1000"),
        (4, "消耗源石"),
        (4, "龙门币"),
        (4, "需要支付"),
        (4, "确认升级"),
        (4, "连续升变"),
        (4, "×2"),
        (4, "x1"),
        (4, "3000"),
        (4, ("确定切换", 890, 602)),
    ],
)
def test_ambiguous_or_paid_switch_never_submits(index, problem):
    path = frames("CASTER", "MEDIC")
    path[index].lines.extend(battle.frame(problem).lines)
    s, submit = session(path)
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB, "MEDIC", submit)
    assert not submit.called and ("tap", 972, 611) not in s.actions


@pytest.mark.parametrize(
    "index,screen",
    [
        (3, tr.page("阿米娅", "选择职业", "当前职业:术师", ("医疗", 607, 316))),
        (
            3,
            tr.page(
                "阿米娅",
                "选择职业",
                "当前职业:术师",
                ("医疗", 607, 316),
                ("近卫", 701, 316),
                ("已解锁", 680, 350),
            ),
        ),
        (
            3,
            tr.page(
                "阿米娅",
                "选择职业",
                "当前职业:术师",
                ("医疗", 607, 316),
                ("医疗", 410, 45),
                ("已解锁", 650, 350),
            ),
        ),
        (
            3,
            tr.page(
                "阿米娅", "选择职业", "当前职业:术师", ("医疗", 607, 316), ("已解锁", 850, 520)
            ),
        ),
        (4, tr.page("阿米娅", "当前职业:术师", "目标职业:近卫", CONFIRM)),
        (4, tr.page("阿米娅", "当前职业:术师", "目标职业:医疗", ("确认", 972, 611))),
    ],
)
def test_no_inferred_unlock_or_unrelated_confirmation(index, screen):
    path = frames("CASTER", "MEDIC")
    path[index] = screen
    s, submit = session(path)
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB, "MEDIC", submit)
    assert not submit.called


def test_claim_refused_before_final_click():
    s, _ = session(frames("CASTER", "MEDIC"))
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB, "MEDIC", Mock())
    assert ("tap", 972, 611) not in s.actions


@pytest.mark.parametrize("issue", ["unchanged", "wrong", "level", "uid"])
def test_uncertain_result_keeps_one_pending_claim(issue):
    path = frames("CASTER", "MEDIC")
    if issue == "unchanged":
        path[5] = detail("CASTER")
    if issue == "wrong":
        path[5] = detail("WARRIOR")
    if issue == "level":
        path[5] = detail("MEDIC", level=61)
    s, submit = session(path)
    if issue == "uid":
        s.home.side_effect = [path[0], ActionBlocked("UID 变化")]
    with pytest.raises(ActionBlocked):
        forms.perform(s, STATE, JOB, "MEDIC", submit)
    assert s.pending and len(s.claims) == 1
    assert s.actions.count(("tap", 972, 611)) == 1 and not s.outcomes


@pytest.mark.parametrize("desired", ["WARRIOR", "MEDIC"])
@pytest.mark.parametrize("direct", [True, False])
def test_locked_requires_authorization_and_returns_to_verified_home(desired, direct):
    path = locked_frames(desired=desired, direct=direct)
    s, submit = session(path)
    with pytest.raises(forms.LockedForm) as exc:
        forms.perform(s, STATE, JOB, desired, submit, allow_locked=True)
    assert (exc.value.before, exc.value.desired) == ("CASTER", desired)
    assert not submit.called and not s.claims and s.home.call_count == 2
    assert ("tap", 607, 316) not in s.actions
    denied, submit = session(path)
    with pytest.raises(ActionBlocked) as exc:
        forms.perform(denied, STATE, JOB, desired, submit)
    assert not isinstance(exc.value, forms.LockedForm) and not submit.called


def test_another_locked_profession_does_not_hide_unlocked_target():
    path = frames("CASTER", "WARRIOR")
    path[3].lines.extend(battle.frame(("医疗(未解锁)", 960, 310)).lines)
    s, submit = session(path)
    assert forms.perform(s, STATE, JOB, "WARRIOR", submit, allow_locked=True)
    submit.assert_called_once_with("CASTER", "WARRIOR")
    assert ("tap", 960, 310) not in s.actions


def test_split_lock_badge_with_unrelated_unlocked_tile():
    path = locked_frames()
    path[3].lines[-1]["text"] = "咒愈师"
    path[3].lines.extend(battle.frame(("未解锁", 632, 347), ("近卫已解锁", 940, 310)).lines)
    s, submit = session(path)
    with pytest.raises(forms.LockedForm):
        forms.perform(s, STATE, JOB, "MEDIC", submit, allow_locked=True)
    assert not submit.called and not s.claims


@pytest.mark.parametrize("direct", [True, False])
def test_medical_gate_combines_both_stage_conditions(direct):
    path = locked_frames(direct=direct)
    condition = "医疗解锁条件：通关14-21和14-22"
    if direct:
        path[2].lines[-1]["text"] = condition
    else:
        path[3].lines.extend(battle.frame(condition).lines)
    s, submit = session(path)
    with pytest.raises(forms.LockedForm):
        forms.perform(s, STATE, JOB, "MEDIC", submit, allow_locked=True)
    assert s.home.call_count == 2 and not submit.called


@pytest.mark.parametrize(
    "gate",
    [
        "医疗未解锁",
        "医疗解锁条件:通关JT8-2",
        "通关14-22后解锁近卫",
        "解锁条件:通关14-220",
        "14-22",
        "通关14-22后解锁医疗并支付龙门币",
    ],
)
def test_no_entry_does_not_imply_missing_profession(gate):
    path = locked_frames(direct=True)
    path[2].lines[-1]["text"] = gate
    s, submit = session(path)
    with pytest.raises(ActionBlocked) as exc:
        forms.perform(s, STATE, JOB, "MEDIC", submit, allow_locked=True)
    assert not isinstance(exc.value, forms.LockedForm) and not submit.called


@pytest.mark.parametrize(
    "issue", ["third", "duplicate", "charge", "current", "restore", "caster", "uid", "pending"]
)
def test_ambiguous_or_unauthorized_lock_cannot_open_battle(issue):
    path = locked_frames()
    if issue == "third":
        path[3].lines[-1]["text"] = "近卫(未解锁)"
    elif issue == "duplicate":
        path[3].lines.extend(battle.frame(("医疗已解锁", 900, 310)).lines)
    elif issue == "charge":
        path[3].lines.extend(battle.frame("消耗道具").lines)
    elif issue == "current":
        path[3].lines.extend(battle.frame(("术师未解锁", 980, 340)).lines)
    elif issue == "caster":
        path = locked_frames("MEDIC", "CASTER")
    s, submit = session(path)
    if issue == "uid":
        s.home.side_effect = [path[0], ActionBlocked("UID 变化")]
    if issue == "pending":
        s.pending = True
    with pytest.raises(ActionBlocked) as exc:
        forms.perform(
            s,
            STATE,
            JOB,
            "CASTER" if issue == "caster" else "MEDIC",
            submit,
            expected="CASTER" if issue == "restore" else None,
            allow_locked=True,
        )
    assert not isinstance(exc.value, forms.LockedForm) and not submit.called
    assert ("tap", 607, 316) not in s.actions


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("before, desired", [("CASTER", "WARRIOR"), ("WARRIOR", "MEDIC")])
def test_readback_is_observational_and_records_current_profession(before, desired, auto):
    s, _ = session(verify_frames(before, desired, auto=auto))
    s.pending = True
    current = forms.verify_unlock(s, STATE, JOB, before, desired)
    assert current == (desired if auto else before)
    assert s.pending and s.home.call_count == 2 and not s.claims and not s.outcomes
    assert ("tap", 607, 316) not in s.actions
    assert ("tap", 972, 611) not in s.actions


@pytest.mark.parametrize("issue", ["locked", "uid", "level", "third", "training", "unrelated"])
def test_unlock_result_must_be_proven_on_the_original_account(issue):
    path = verify_frames()
    if issue == "locked":
        path = locked_frames()
    elif issue == "third":
        path = frames("WARRIOR", "WARRIOR")
    elif issue == "level":
        path = verify_frames(level=61)
    elif issue == "training":
        path[2].lines.extend(battle.frame("专精中").lines)
    elif issue == "unrelated":
        path[3].lines.extend(battle.frame("拉普兰德").lines)
    s, _ = session(path)
    s.pending = True
    if issue == "uid":
        s.home.side_effect = [path[0], ActionBlocked("UID 变化")]
    with pytest.raises(ActionBlocked):
        forms.verify_unlock(s, STATE, JOB, "CASTER", "MEDIC")
    assert s.pending and not s.claims and not s.outcomes
