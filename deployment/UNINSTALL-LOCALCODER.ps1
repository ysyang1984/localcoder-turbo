param(
    [string]$InstallDir = "$env:LOCALAPPDATA\Programs\LocalCoder",
    [string]$DataDir = "$env:LOCALAPPDATA\LocalCoder",
    [switch]$PurgeUserData,
    [switch]$PurgeModels
)
$ErrorActionPreference = "Stop"
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$DataDir = [IO.Path]::GetFullPath($DataDir)
Write-Host "LocalCoder 제거" -ForegroundColor Yellow

function Stop-LocalCoderProcessTree([int]$ProcessId) {
    if ($ProcessId -le 0 -or $ProcessId -eq $PID) { return }
    try {
        & taskkill.exe /PID $ProcessId /T /F *> $null
    } catch {
        Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
    }
}

# Primary signal: WebUI writes its PID into the user-data directory.
$pidFile = Join-Path $DataDir 'webui.pid'
if (Test-Path -LiteralPath $pidFile) {
    try {
        $rec = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $recordRoot = if ($rec.app_root) { [IO.Path]::GetFullPath([string]$rec.app_root) } else { '' }
        if ($rec.pid -and $recordRoot -eq $InstallDir) {
            $candidate = Get-CimInstance Win32_Process -Filter ("ProcessId = " + [int]$rec.pid) -ErrorAction SilentlyContinue
            if ($candidate -and $candidate.CommandLine -and ($candidate.CommandLine -match 'app\.webui' -or $candidate.CommandLine -like "*$InstallDir*")) {
                Stop-LocalCoderProcessTree ([int]$rec.pid)
            }
        }
    } catch { Write-Warning "WebUI PID 파일 처리 실패: $_" }
}

# Secondary signal: new launchers include the absolute --root path; OVMS command lines
# also contain the installed runtime path. This catches detached children and old PID files.
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ProcessId -ne $PID -and $_.CommandLine -and (
        $_.CommandLine -like "*$InstallDir*" -or
        ($_.Name -match '^(ovms|python|pythonw|py|cmd|powershell)\.exe$' -and $_.ExecutablePath -and $_.ExecutablePath -like "*$InstallDir*")
    )
} | ForEach-Object { Stop-LocalCoderProcessTree ([int]$_.ProcessId) }

# Give Windows time to release CWD/module/file handles before scheduling rmdir.
$deadline = [DateTime]::UtcNow.AddSeconds(8)
do {
    Start-Sleep -Milliseconds 250
    $alive = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like "*$InstallDir*"
    })
} while ($alive.Count -gt 0 -and [DateTime]::UtcNow -lt $deadline)

$startDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\LocalCoder'
Remove-Item -LiteralPath $startDir -Recurse -Force -ErrorAction SilentlyContinue
$desk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'LocalCoder.lnk'
Remove-Item -LiteralPath $desk -Force -ErrorAction SilentlyContinue
if ($PurgeModels) { Remove-Item -LiteralPath (Join-Path $DataDir 'models') -Recurse -Force -ErrorAction SilentlyContinue }
if ($PurgeUserData) { Remove-Item -LiteralPath $DataDir -Recurse -Force -ErrorAction SilentlyContinue }

# webui.pid is a runtime trace, not user data. Leaving it behind points at an
# install directory that no longer exists. Only drop the record that belongs to
# the install being removed so a second installation is never disturbed.
if (-not $PurgeUserData) {
    $pidFile = Join-Path $DataDir 'webui.pid'
    if (Test-Path -LiteralPath $pidFile) {
        $stale = $true
        try {
            $rec = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($rec.app_root) {
                $stale = ([IO.Path]::GetFullPath([string]$rec.app_root) -eq $InstallDir)
            }
        } catch { $stale = $true }
        if ($stale) { Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue }
    }
}

# This script itself may live inside InstallDir, so final removal runs after this process exits.
$cleanup = Join-Path $env:TEMP ("localcoder-uninstall-" + [guid]::NewGuid().ToString('N') + '.cmd')
@(
    '@echo off',
    'setlocal',
    'for /l %%i in (1,1,20) do (',
    "  rmdir /s /q `"$InstallDir`" 2>nul",
    "  if not exist `"$InstallDir`" goto done",
    '  ping 127.0.0.1 -n 2 >nul',
    ')',
    ':done',
    'del /q "%~f0"'
) | Set-Content -LiteralPath $cleanup -Encoding ASCII
Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c', $cleanup
Write-Host "프로그램 제거 예약 완료. 기본값은 사용자 데이터/모델 보존입니다." -ForegroundColor Green
