param(
    [switch]$NoBrowser,
    [switch]$CheckOnly,
    [ValidateRange(0, 86400)][int]$WaitSeconds = 900
)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$maintenance = Join-Path $PSScriptRoot 'local-maintenance.py'
$buildState = Join-Path $PSScriptRoot '.git\local-build.json'

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed (exit $LASTEXITCODE)." }
}

function Get-LockHash([string]$Path) {
    if (Test-Path -LiteralPath $Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash }
    return ''
}

$oldBuild = $null
if (Test-Path -LiteralPath $buildState) { $oldBuild = Get-Content -LiteralPath $buildState -Raw | ConvertFrom-Json }
& git fetch origin main
if ($LASTEXITCODE -ne 0) {
    Write-Host '常规连接失败，正在尝试直接连接 GitHub。' -ForegroundColor Yellow
    Invoke-Checked -Program 'git' -Arguments @('-c', 'http.https://github.com/.proxy=', '-c', 'http.version=HTTP/1.1', '-c', 'protocol.version=1', 'fetch', '--no-tags', 'origin', 'main')
}
$head = & git rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0) { throw '无法读取本地提交。' }
$target = & git rev-parse --verify origin/main
if ($LASTEXITCODE -ne 0) { throw '无法读取已获取的上游提交。' }
& git merge-base --is-ancestor $target $head
$hasUpdates = $LASTEXITCODE -eq 1
if ($LASTEXITCODE -gt 1) { throw 'Cannot compare the upstream version.' }
if (!$hasUpdates -and $oldBuild -and $oldBuild.commit -eq $head) {
    Write-Host 'Already up to date. Your projects have not been changed.'
    exit 0
}

if ($hasUpdates) {
    # Check the committed histories before stopping the workstation.
    $mergePreview = @(& git -c core.quotePath=false merge-tree --write-tree --name-only --no-messages $head $target)
    $mergeStatus = $LASTEXITCODE
    if ($mergeStatus -eq 1) {
        Write-Host '上游与本地定制代码存在合并冲突，当前工作台可继续使用。请先处理以下文件。' -ForegroundColor Yellow
        $mergePreview | Select-Object -Skip 1 | ForEach-Object { Write-Host "  $_" }
        exit 4
    }
    if ($mergeStatus -ne 0) { throw 'Git 无法预检合并，工作台仍使用当前版本。' }
}

$wait = if ($CheckOnly) { 0 } else { $WaitSeconds }
& $python $maintenance idle --wait-seconds $wait
$idleStatus = $LASTEXITCODE
if ($idleStatus -eq 3) { exit 3 }
if ($idleStatus -ne 0) { throw "无法检查后台任务状态（退出码 $idleStatus）。" }
if ($CheckOnly) {
    Write-Host '更新预检通过。'
    exit 0
}
$currentHead = & git rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or $currentHead -ne $head) {
    throw '等待期间本地 Git 提交已变化，请重新运行更新。'
}
$dirty = & git status --porcelain
if ($LASTEXITCODE -ne 0) { throw 'Cannot read the Git repository.' }
& (Join-Path $PSScriptRoot 'stop-local.ps1')
foreach ($port in @(3000,9000)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is still in use. Update stopped before changing code."
    }
}
$backupReady = $false
$savedChanges = $null
try {
    Invoke-Checked -Program $python -Arguments @($maintenance, 'backup')
    $backupReady = $true
    if ($dirty -and $hasUpdates) {
        $stashMessage = 'OraDeck 工作台更新前自动保存 ' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
        Invoke-Checked -Program 'git' -Arguments @('stash', 'push', '--include-untracked', '--message', $stashMessage)
        $savedChanges = (& git rev-parse 'refs/stash').Trim()
        if ($LASTEXITCODE -ne 0 -or !$savedChanges) { throw '无法确认本地修改备份，更新已停止。' }
        Write-Host "本地代码已暂存，备份标识：$savedChanges"
    }
    Invoke-Checked -Program 'git' -Arguments @('merge', '--no-edit', $target)
    if ($savedChanges) {
        & git stash apply --index $savedChanges
        if ($LASTEXITCODE -ne 0) {
            throw "云端代码已合并，但恢复本地修改时出现冲突。自动备份 $savedChanges 仍保留，请解决冲突后重试构建。"
        }
        Write-Host '本地修改已恢复，自动备份仍保留在 Git stash 中。'
    }
    $backendHash = Get-LockHash (Join-Path $PSScriptRoot 'uv.lock')
    $frontendHash = Get-LockHash (Join-Path $PSScriptRoot 'web\package-lock.json')
    if (!$oldBuild -or $oldBuild.backend_lock -ne $backendHash) {
        Invoke-Checked -Program $python -Arguments @($maintenance, 'ensure-uv')
        Invoke-Checked -Program (Join-Path $PSScriptRoot '.tools\uv\uv.exe') -Arguments @('sync', '--frozen')
    }
    Push-Location -LiteralPath (Join-Path $PSScriptRoot 'web')
    try {
        if (!$oldBuild -or $oldBuild.frontend_lock -ne $frontendHash) {
            Invoke-Checked -Program 'npm.cmd' -Arguments @('ci')
        }
        Invoke-Checked -Program 'npm.cmd' -Arguments @('run', 'build')
    } finally { Pop-Location }
    Invoke-Checked -Program $python -Arguments @($maintenance, 'verify')
    & (Join-Path $PSScriptRoot 'start-local.ps1') -NoBrowser
    Invoke-Checked -Program $python -Arguments @($maintenance, 'verify-after-start')
    $state = @{commit=(& git rev-parse HEAD).Trim(); backend_lock=$backendHash; frontend_lock=$frontendHash}
    $state | ConvertTo-Json | Set-Content -LiteralPath $buildState -Encoding UTF8
    Write-Host 'Update complete. Existing projects and media were verified.'
    if (!$NoBrowser) { Start-Process 'http://localhost:3000' }
} catch {
    if ($backupReady) {
        $backupPath = Get-Content -LiteralPath (Join-Path $PSScriptRoot '.git\local-last-backup.txt') -Raw
        Write-Host "Update stopped. Verified backup: $backupPath"
    }
    if ($savedChanges) { Write-Host "本地代码备份仍保存在 Git stash：$savedChanges" }
    Write-Host 'No automatic restore or deletion was performed. Resolve the reported error before restarting.'
    throw
}
