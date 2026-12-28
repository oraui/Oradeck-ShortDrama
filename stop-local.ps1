$ErrorActionPreference = 'Stop'
$statePath = Join-Path $PSScriptRoot 'logs\local-processes.json'
if (Test-Path -LiteralPath $statePath) {
    $entries = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
    foreach ($entry in $entries) {
        $process = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
        if ($process -and $process.StartTime.ToUniversalTime().Ticks -eq [long]$entry.StartTicks) {
            & taskkill.exe /PID $process.Id /T /F | Out-Null
        }
    }
    Remove-Item -LiteralPath $statePath
}
Write-Host 'NovelVids stopped. Your projects remain in data and media.'
