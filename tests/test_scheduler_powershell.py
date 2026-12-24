"""Exercise the Windows PowerShell parser and JSON round trip with in-memory tasks only."""

import json
import sys

import pytest

from core.adapters import scheduler_win as scheduler

FIXTURE = r"""
$ErrorActionPreference = 'Stop'
$script:fixture = @()
function Get-FixtureTask($TaskPath,$TaskName) {
    if ($TaskPath -ne '\') {throw 'path'}
    $script:fixture | Where-Object { -not $TaskName -or $_.TaskName -eq $TaskName }
}
function Get-FixtureTaskInfo($TaskPath,$TaskName) {
    [pscustomobject]@{LastRunTime=$null;NextRunTime=$null;LastTaskResult=267011}
}
function New-FixtureTaskAction($Execute,$Argument,$WorkingDirectory) {
    [pscustomobject]@{Execute=$Execute;Arguments=$Argument;WorkingDirectory=$WorkingDirectory}
}
function New-FixtureTaskTrigger([switch]$Daily,$At) {
    if (-not $Daily) {throw 'daily'}
    [pscustomobject]@{Enabled=$true;DaysInterval=1;CimClass=@{CimClassName='MSFT_TaskDailyTrigger'};StartBoundary=$At.ToString('s')}
}
function New-FixtureTaskSettingsSet([switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries,[switch]$StartWhenAvailable) {
    [pscustomobject]@{Enabled=$true}
}
function Register-FixtureTask($TaskName,$TaskPath,$Action,$Trigger,$Settings,$Description) {
    if ($TaskPath -ne '\') {throw 'path'}
    $script:fixture += [pscustomobject]@{TaskName=$TaskName;Actions=@($Action);Triggers=@($Trigger);State=3;Settings=$Settings;Description=$Description}
}
function Unregister-FixtureTask($TaskPath,$TaskName,[switch]$Confirm) {
    if ($Confirm -or $TaskPath -ne '\') {throw 'unregister'}
    $script:fixture = @($script:fixture | Where-Object { $_.TaskName -ne $TaskName })
}
"""

CLEAR = r"""
$p.existing = @($p.create[0].name)
$p.remove = $p.existing
$p.create = @()
$env:ARK_CONSOLE_TASKS = ConvertTo-Json -InputObject $p -Depth 4 -Compress
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows PowerShell")
def test_powershell_fixture_round_trip():
    # Substitute every scheduler command before handing any text to PowerShell.
    write = scheduler._PS_WRITE.replace("ScheduledTask", "FixtureTask")
    read = scheduler._PS_READ.replace("ScheduledTask", "FixtureTask")
    script = FIXTURE + read + write + read + CLEAR + write + read
    if "scheduledtask" in script.lower() or "schtasks" in script.lower():
        pytest.fail("Unexpected real scheduler command")
    name = "调度 测试-Shift-0810"
    output = scheduler._run_ps(
        script,
        {
            "prefix": "调度 测试-",
            "cwd": r"X:\Test Path",
            "exe": "fixture.exe",
            "args": r'--collect --silent --config "X:\Test Path\f.json"',
            "marker": scheduler.MARKER,
            "create": [{"name": name, "time": "08:10"}],
            "existing": [],
            "remove": [],
        },
    )
    before, created, after = [json.loads(line) for line in output.splitlines()]
    assert before == [] and after == []
    assert created == [
        {
            "name": name,
            "owned": True,
            "schedule": "08:10",
            "state": 3,
            "lastRun": None,
            "nextRun": None,
            "lastResult": 267011,
        }
    ]
