$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path (Split-Path -Parent $here) "bin"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
dotnet publish (Join-Path $here "DesktopHelper.csproj") -c Release -r win-x64 --self-contained false -p:DebugType=None -p:DebugSymbols=false -o $out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Published DesktopHelper to $out"
