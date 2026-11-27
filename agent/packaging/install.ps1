<#  Installs the FlowIQ agent for the current Windows user: copies it to %LOCALAPPDATA%\FlowIQ\AgentApp, registers a
    Task Scheduler task that starts it at logon (no admin rights needed), starts it, and opens the setup page. #>
$ErrorActionPreference = "Stop"
$Target = Join-Path $env:LOCALAPPDATA "FlowIQ\AgentApp"
New-Item -ItemType Directory -Force $Target | Out-Null
Copy-Item -Recurse -Force (Join-Path $PSScriptRoot "*") $Target
$action  = New-ScheduledTaskAction -Execute (Join-Path $Target "runtime\pythonw.exe") -Argument "-m flowiq_agent run" -WorkingDirectory $Target
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 `
            -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "FlowIQ Agent" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "FlowIQ Agent"
Start-Sleep -Seconds 4
& (Join-Path $Target "runtime\python.exe") -m flowiq_agent setup
Write-Host "FlowIQ Agent installed. Finish setup in the browser page that opened."
