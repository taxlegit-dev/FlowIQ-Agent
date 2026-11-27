<#  Removes the scheduled task and the program. Company data in %LOCALAPPDATA%\FlowIQ\Agent is kept unless -RemoveData. #>
param([switch]$RemoveData)
Stop-ScheduledTask -TaskName "FlowIQ Agent" -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "FlowIQ Agent" -Confirm:$false -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path $env:LOCALAPPDATA "FlowIQ\AgentApp") -ErrorAction SilentlyContinue
if ($RemoveData) { Remove-Item -Recurse -Force (Join-Path $env:LOCALAPPDATA "FlowIQ\Agent") }
Write-Host "FlowIQ Agent removed."
