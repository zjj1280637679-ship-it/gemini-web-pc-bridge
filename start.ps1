param(
    [switch]$Stop,
    [ValidateSet("", "ngrok", "worker_fixed", "named", "quick")][string]$Mode = "",
    [string]$NamedTunnel = "",
    [string]$PublicUrl = ""
)
$ErrorActionPreference = "Stop"

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) {
    $pyLauncher = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($pyLauncher) {
        $py = (& $pyLauncher -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1).Trim()
    }
}
if (-not $py) {
    $cand = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if ($cand) { $py = $cand.FullName }
}
if (-not $py) {
    throw "Python 3.10+ not found in PATH. Install Python and ensure 'python' is available."
}

$daemon = Join-Path $PSScriptRoot "bridge_daemon.py"
$rtPath = Join-Path $PSScriptRoot "runtime.json"

if ($Stop) {
    & $py $daemon --stop
    Write-Host "Bridge daemon stopped." -ForegroundColor Yellow
    exit 0
}

$argList = @("`"$daemon`"")
if ($Mode) { $argList += "--mode $Mode" }
if ($NamedTunnel) { $argList += "--mode named --named-tunnel `"$NamedTunnel`" --public-url `"$PublicUrl`"" }

Start-Process -FilePath $py -ArgumentList ($argList -join " ") -WorkingDirectory $PSScriptRoot -WindowStyle Hidden

for ($i = 0; $i -lt 70; $i++) {
    Start-Sleep -Milliseconds 500
    if (-not (Test-Path $rtPath)) { continue }
    try { $rt = Get-Content $rtPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { continue }
    if ($rt.status -eq "online" -and $rt.url -and $rt.pid -and (Get-Process -Id $rt.pid -ErrorAction SilentlyContinue)) {
        Write-Host "PC_URL   = $($rt.url)`nUpstream = $($rt.upstream_url)`nPC_TOKEN = $($rt.token)`nSkill    = $(Join-Path $PSScriptRoot 'windows-pc-bridge-skill.zip')" -ForegroundColor Green
        Set-Clipboard "WIN_MCP_URL = `"$($rt.url)`"`nWIN_MCP_KEY = `"$($rt.token)`""
        exit 0
    }
}
Write-Error "Timed out waiting for bridge daemon. Check $rtPath."
