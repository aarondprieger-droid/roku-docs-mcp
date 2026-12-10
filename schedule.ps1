# Registers (or removes) a weekly Windows Task Scheduler job that runs refresh.cmd.
# Usage:
#   .\schedule.ps1                         # Sundays at 03:00
#   .\schedule.ps1 -Day Monday -Time 4:30AM
#   .\schedule.ps1 -Remove
param(
    [ValidateSet('Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')]
    [string]$Day = 'Sunday',
    [string]$Time = '3:00AM',
    [string]$TaskName = 'RokuDocsRefresh',
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed task '$TaskName'."
    return
}

$repo = $PSScriptRoot
if (-not (Test-Path "$repo\.venv\Scripts\python.exe")) {
    throw "No .venv found in $repo. Run setup first."
}

$action = New-ScheduledTaskAction -Execute "$repo\refresh.cmd" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Description 'Weekly incremental Roku docs sync' -Force | Out-Null

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered '$TaskName': weekly on $Day at $Time. Next run: $($info.NextRunTime)"
Write-Host "Test now with: Start-ScheduledTask -TaskName $TaskName   (output goes to data\sync.log)"
