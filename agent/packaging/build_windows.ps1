<#  Builds dist\FlowIQAgent: an embedded Python runtime + the agent + the vendored connector scripts.
    Run on Windows from the agent folder:  powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
    Then sign dist\FlowIQAgent\*.exe / *.cmd with your code-signing certificate and wrap with your installer (MSIX/Inno). #>
$ErrorActionPreference = "Stop"
$PyVer = "3.12.8"
$Root  = Split-Path -Parent $PSScriptRoot
$Dist  = Join-Path $Root "dist\FlowIQAgent"
Remove-Item -Recurse -Force $Dist -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $Dist | Out-Null

python (Join-Path $Root "tools\vendor_legacy.py")

$zip = Join-Path $env:TEMP "python-$PyVer-embed-amd64.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$PyVer/python-$PyVer-embed-amd64.zip" -OutFile $zip
Expand-Archive $zip -DestinationPath (Join-Path $Dist "runtime")
# enable site-packages in the embedded runtime
$pth = Get-ChildItem (Join-Path $Dist "runtime") -Filter "python*._pth" | Select-Object -First 1
(Get-Content $pth.FullName) -replace "#import site", "import site" | Set-Content $pth.FullName
Add-Content $pth.FullName "..\app"

python -m pip install --no-cache-dir --only-binary=:all: --platform win_amd64 --python-version 3.12 `
    --target (Join-Path $Dist "runtime\Lib\site-packages") -r (Join-Path $Root "requirements.txt")

New-Item -ItemType Directory -Force (Join-Path $Dist "app") | Out-Null
Copy-Item -Recurse (Join-Path $Root "flowiq_agent") (Join-Path $Dist "app\flowiq_agent")
Get-ChildItem -Recurse (Join-Path $Dist "app") -Include "__pycache__","tests" | Remove-Item -Recurse -Force
Copy-Item (Join-Path $PSScriptRoot "install.ps1"), (Join-Path $PSScriptRoot "uninstall.ps1") $Dist

Set-Content (Join-Path $Dist "FlowIQAgent.cmd") '@echo off
"%~dp0runtime\pythonw.exe" -m flowiq_agent run'
Set-Content (Join-Path $Dist "FlowIQ Setup.cmd") '@echo off
"%~dp0runtime\python.exe" -m flowiq_agent setup'
Write-Host "Built $Dist"
