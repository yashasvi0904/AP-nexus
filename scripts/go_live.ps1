# Put AP Nexus on a public HTTPS link from this laptop (free Cloudflare quick tunnel).
#   powershell -ExecutionPolicy Bypass -File scripts\go_live.ps1          (from the project folder)
# - The whole site is behind the shared demo password (HF_DEMO_PASSWORD in backend\.env).
# - The link works while this window stays open; the URL changes every time. Ctrl+C stops everything.
# - LLM keys stay on this laptop (backend\.env); nothing is uploaded except the pages people request.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$cloudflared = Join-Path $env:LOCALAPPDATA "apn-tools\cloudflared.exe"
if (-not (Test-Path $cloudflared)) {
    New-Item -ItemType Directory -Force (Split-Path $cloudflared) | Out-Null
    Invoke-WebRequest -UseBasicParsing "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile $cloudflared
}
$line = Select-String -Path (Join-Path $backend ".env") -Pattern '^\s*HF_DEMO_PASSWORD\s*=' | Select-Object -First 1
if (-not $line) { throw "Add HF_DEMO_PASSWORD=<a password> to backend\.env first" }
$env:APN_DEMO_PASSWORD = ($line.Line -split '=', 2)[1].Trim().Trim('"').Trim("'")
$env:PYTHONIOENCODING = "utf-8"

# free port 8000 if an earlier copy is still running
$busy = netstat -ano -p tcp | Select-String "127.0.0.1:8000\s+\S+\s+LISTENING"
if ($busy) { taskkill /F /T /PID (($busy.Line.Trim() -split '\s+')[-1]) | Out-Null; Start-Sleep 1 }

$server = Start-Process -PassThru -WindowStyle Hidden -WorkingDirectory $backend -FilePath (Join-Path $backend ".venv\Scripts\python.exe") `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--log-level", "warning"
for ($i = 0; $i -lt 90; $i++) { try { Invoke-RestMethod http://127.0.0.1:8000/api/health -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep 1 } }
Write-Host "AP Nexus is running locally (password gate on)."

$log = Join-Path $env:TEMP "apn-tunnel.log"
Remove-Item $log -ErrorAction SilentlyContinue
$tunnel = Start-Process -PassThru -WindowStyle Hidden -FilePath $cloudflared -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8000" -RedirectStandardError $log
$url = $null
for ($i = 0; $i -lt 60 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $log) { $m = Select-String -Path $log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1; if ($m) { $url = $m.Matches[0].Value } }
}
if (-not $url) { Stop-Process -Id $server.Id, $tunnel.Id -Force; throw "Tunnel did not start; see $log" }
Write-Host ""
Write-Host "  LIVE:      $url" -ForegroundColor Green
Write-Host "  Password:  (HF_DEMO_PASSWORD in backend\.env)"
Write-Host "  Keep this window open. Ctrl+C to stop."
try { Wait-Process -Id $tunnel.Id } finally { Stop-Process -Id $server.Id, $tunnel.Id -Force -ErrorAction SilentlyContinue; Write-Host "Stopped." }
