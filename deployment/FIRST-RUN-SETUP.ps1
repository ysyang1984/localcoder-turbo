param(
    [switch]$InstallRecommended,
    [switch]$InstallOllama,
    [switch]$InstallEmbedding,
    [string]$DataDir = "",
    [string]$ModelsDir = ""
)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = if (Test-Path (Join-Path $Here "app")) { $Here } else { Split-Path -Parent $Here }

function Have($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable('Path','Machine')
    $user = [Environment]::GetEnvironmentVariable('Path','User')
    $env:Path = (($machine,$user) -join ';').Trim(';')
}
function Test-Python312 {
    try {
        if (Have py) {
            & py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $true }
        }
        if (Have python) {
            & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $true }
        }
    } catch {}
    return $false
}
function WingetInstall($id,[bool]$Required=$false) {
    if (-not (Have winget)) {
        if ($Required) { throw "winget이 없어 필수 항목을 자동 설치할 수 없습니다: $id" }
        Write-Warning "winget이 없어 자동 설치를 건너뜁니다: $id"
        return $false
    }
    & winget install --id $id -e --accept-source-agreements --accept-package-agreements
    $ok = ($LASTEXITCODE -eq 0)
    Refresh-Path
    if (-not $ok -and $Required) { throw "필수 항목 설치 실패: $id (exit=$LASTEXITCODE)" }
    if (-not $ok) { Write-Warning "권장 항목 설치 실패: $id" }
    return $ok
}
function Resolve-DataDir {
    if ($DataDir) { return [IO.Path]::GetFullPath($DataDir) }
    if ($env:LOCALCODER_DATA_DIR) { return [IO.Path]::GetFullPath($env:LOCALCODER_DATA_DIR) }
    if (Test-Path (Join-Path $Root 'portable.flag')) { return (Join-Path $Root 'data') }
    $meta = Join-Path $Root 'install.json'
    if (Test-Path $meta) {
        try {
            $d = (Get-Content $meta -Raw -Encoding UTF8 | ConvertFrom-Json).data_dir
            if ($d) { return [IO.Path]::GetFullPath([string]$d) }
        } catch {}
    }
    return (Join-Path $Root 'runtime')
}

Write-Host "=== LocalCoder First Run ===" -ForegroundColor Cyan
$blockers = New-Object System.Collections.Generic.List[string]

$pythonOk = Test-Python312
if (-not $pythonOk -and $InstallRecommended) {
    Write-Host 'Python 3.12 설치 시도...' -ForegroundColor Yellow
    try { [void](WingetInstall 'Python.Python.3.12' $true) } catch { Write-Warning "Python 설치 실패: $_"; $blockers.Add('Python 3.12+') }
    Refresh-Path
    $pythonOk = Test-Python312
}
if (-not $pythonOk) {
    if (-not $blockers.Contains('Python 3.12+')) { $blockers.Add('Python 3.12+') }
    Write-Warning '필수: Python 3.12+를 찾지 못했습니다.'
}

if (-not (Have git)) {
    if ($InstallRecommended) { try { [void](WingetInstall 'Git.Git' $false) } catch { Write-Warning $_ } }
    if (-not (Have git)) { Write-Warning '권장: Git 미설치' }
}
if (-not (Have rg)) {
    if ($InstallRecommended) { try { [void](WingetInstall 'BurntSushi.ripgrep.MSVC' $false) } catch { Write-Warning $_ } }
    if (-not (Have rg)) { Write-Warning '권장: ripgrep 미설치' }
}
if (-not (Have ollama) -and ($InstallOllama -or $InstallEmbedding)) {
    [void](WingetInstall 'Ollama.Ollama' $true)
}
if ($InstallEmbedding) {
    if (-not (Have ollama)) { $blockers.Add('Ollama'); Write-Warning 'Embedding 설치에는 Ollama가 필요합니다.' }
    else {
        & ollama pull embeddinggemma:300m-qat-q4_0
        if ($LASTEXITCODE -ne 0) { throw 'embeddinggemma 다운로드 실패' }
    }
}

$ovms = Join-Path $Root 'runtime\ovms'
if (-not (Test-Path $ovms)) {
    if (-not $pythonOk) {
        $blockers.Add('Coder OVMS runtime')
        Write-Warning 'Python이 없어 OVMS bootstrap을 실행할 수 없습니다.'
    } else {
        Write-Host 'OVMS runtime 준비...' -ForegroundColor Yellow
        try {
            & (Join-Path $Root '01-INSTALL-FAST.ps1') -SkipGrok
        } catch {
            Write-Warning "OVMS runtime 준비 실패: $_"
        }
        if (-not (Test-Path $ovms)) { $blockers.Add('Coder OVMS runtime') }
    }
}

# De-duplicate blockers and fail hard on mandatory requirements.
$unique = @($blockers | Select-Object -Unique)
if ($unique.Count -gt 0) {
    Write-Host ''
    Write-Host 'First Run 실패 — 필수 항목이 준비되지 않았습니다:' -ForegroundColor Red
    foreach ($b in $unique) { Write-Host "  - $b" -ForegroundColor Red }
    Write-Host '필수 항목을 설치한 뒤 FIRST-RUN-SETUP.ps1을 다시 실행하세요.' -ForegroundColor Yellow
    exit 2
}

$resolvedData = Resolve-DataDir
New-Item -ItemType Directory -Force -Path $resolvedData | Out-Null
$record = @{
    completed = $true
    completed_at = [DateTimeOffset]::Now.ToUnixTimeSeconds()
    mode = if (Test-Path (Join-Path $Root 'portable.flag')) { 'portable' } else { 'installed' }
    root = $Root
    python = $true
    ovms = $true
} | ConvertTo-Json
Set-Content -LiteralPath (Join-Path $resolvedData 'first-run.json') -Value $record -Encoding UTF8
Write-Host 'First Run 필수 의존성 확인 완료. WebUI 설정센터에서 모델/Embedding 상태를 확인하세요.' -ForegroundColor Green
exit 0
