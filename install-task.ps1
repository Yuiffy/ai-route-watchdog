param(
    [string]$TaskName = 'ClashVerge-AI-CurrentNode-Watchdog',
    [string]$PythonwPath = ''
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$SettingsPath = Join-Path $Here 'settings.json'
$ExamplePath = Join-Path $Here 'settings.example.json'

if (-not (Test-Path $SettingsPath)) {
    Copy-Item -Path $ExamplePath -Destination $SettingsPath
    Write-Host "Initialized settings.json from settings.example.json (please verify executable paths)."
}

if (-not $PythonwPath) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) {
        $PythonwPath = $cmd.Source
    } else {
        $candidate = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\pythonw.exe'
        if (Test-Path $candidate) {
            $PythonwPath = $candidate
        } else {
            throw 'pythonw.exe not found. Pass -PythonwPath explicitly.'
        }
    }
}

$ScriptPath = Join-Path $Here 'ai-current-watchdog.py'
$Action = New-ScheduledTaskAction -Execute $PythonwPath -Argument "`"$ScriptPath`"" -WorkingDirectory $Here
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$TaskSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $TaskSettings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Registered and started scheduled task: $TaskName"
