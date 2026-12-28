param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$statePath = Join-Path $projectRoot 'logs\local-processes.json'
$workspaceUrl = 'http://localhost:3000'

function Test-LocalApp {
    try {
        $page = Invoke-WebRequest 'http://127.0.0.1:3000/' -UseBasicParsing -TimeoutSec 2
        $api = Invoke-RestMethod 'http://127.0.0.1:3000/api/auth/status' -TimeoutSec 2
        return $page.StatusCode -eq 200 -and $api.data.enabled -eq $true
    } catch { return $false }
}

Set-Location -LiteralPath $projectRoot
if ((Test-Path -LiteralPath $statePath) -and (Test-LocalApp)) {
    Write-Host "NovelVids is already running: $workspaceUrl"
    if (!$NoBrowser) { Start-Process $workspaceUrl }
    exit 0
}
foreach ($port in @(3000,9000)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is already in use. Run stop-local.ps1 if it belongs to this workspace."
    }
}
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$vitePath = Join-Path $projectRoot 'web\node_modules\vite\bin\vite.js'
$ffmpegBin = Join-Path $projectRoot '.tools\ffmpeg\bin'
foreach ($requiredPath in @($pythonPath,$vitePath,(Join-Path $projectRoot 'web\dist\index.html'),(Join-Path $ffmpegBin 'ffmpeg.exe'),(Join-Path $ffmpegBin 'ffprobe.exe'))) {
    if (!(Test-Path -LiteralPath $requiredPath)) { throw "Missing local dependency: $requiredPath" }
}
New-Item -ItemType Directory -Path (Join-Path $projectRoot 'logs'),(Join-Path $projectRoot 'data'),(Join-Path $projectRoot 'media') -Force | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PATH = "$ffmpegBin;$env:PATH"
$env:CREATION_AGENT_OPTIONAL_SKILLS_PATH = Join-Path $projectRoot 'prompts\skills\video-optimizers'
$started = @()
try {
    $backend = Start-Process -FilePath $pythonPath -ArgumentList @('-X','utf8','-m','uvicorn','main:app','--host','127.0.0.1','--port','9000') -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot 'logs\backend.out.log') -RedirectStandardError (Join-Path $projectRoot 'logs\backend.err.log') -PassThru
    $started += $backend
    $frontend = Start-Process -FilePath (Get-Command node.exe).Source -ArgumentList @($vitePath,'preview','--host','127.0.0.1','--port','3000','--strictPort') -WorkingDirectory (Join-Path $projectRoot 'web') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot 'logs\frontend.out.log') -RedirectStandardError (Join-Path $projectRoot 'logs\frontend.err.log') -PassThru
    $started += $frontend
    $state = @($started | ForEach-Object { @{ Id=$_.Id; StartTicks=$_.StartTime.ToUniversalTime().Ticks } })
    $state | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
    $deadline = (Get-Date).AddSeconds(90)
    do {
        if (Test-LocalApp) {
            Write-Host "NovelVids is ready: $workspaceUrl"
            Write-Host 'Login: admin / 123456'
            Write-Host "Import a novel: $workspaceUrl/#/create/short-drama"
            if (!$NoBrowser) { Start-Process $workspaceUrl }
            exit 0
        }
        foreach ($process in $started) {
            $process.Refresh()
            if ($process.HasExited) { throw "A workspace process exited. See $projectRoot\logs" }
        }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "The workspace did not become ready. See $projectRoot\logs"
} catch {
    foreach ($process in $started) {
        if (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) {
            & taskkill.exe /PID $process.Id /T /F 2>$null | Out-Null
        }
    }
    if (Test-Path -LiteralPath $statePath) { Remove-Item -LiteralPath $statePath }
    throw
}
