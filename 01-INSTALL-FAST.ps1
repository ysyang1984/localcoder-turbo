param(
    [string]$OvmsVersion = "2026.4.0",
    [switch]$SkipGrok
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Runtime = Join-Path $Root "runtime"
$DataRoot = if ($env:LOCALCODER_DATA_DIR) { [IO.Path]::GetFullPath($env:LOCALCODER_DATA_DIR) } elseif (Test-Path (Join-Path $Root "portable.flag")) { Join-Path $Root "data" } else { $Runtime }
$OvmsDir = Join-Path $Runtime "ovms"
$ModelsDir = if ($env:LOCALCODER_MODELS_DIR) { [IO.Path]::GetFullPath($env:LOCALCODER_MODELS_DIR) } else { Join-Path $DataRoot "models" }

Write-Host ""
Write-Host "=== GalaxyBook LocalCoder Turbo 설치 ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $Runtime, $ModelsDir | Out-Null

function Test-Python312 {
    try {
        & py -3.12 -c "import sys; assert sys.version_info >= (3,12)" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

if (-not (Test-Python312)) {
    Write-Host "[1/4] Python 3.12 설치 시도..." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
    } else {
        throw "Python 3.12가 필요하며 winget을 찾지 못했습니다. Python 3.12를 설치한 뒤 다시 실행하세요."
    }
} else {
    Write-Host "[1/4] Python 3.12 OK" -ForegroundColor Green
}

if (-not (Test-Path $OvmsDir)) {
    Write-Host "[2/4] OpenVINO Model Server 다운로드..." -ForegroundColor Yellow
    $zip = Join-Path $Runtime "ovms.zip"
    # Qwen3.8 VLM은 2026.3에서 로드 직후 크래시하므로 주간 2026.4를 쓴다.
    $url = "https://storage.openvinotoolkit.org/repositories/openvino_model_server/packages/weekly/latest/ovms_windows_2026.4.0_python_on.zip"
    Invoke-WebRequest -Uri $url -OutFile $zip
    New-Item -ItemType Directory -Force -Path $OvmsDir | Out-Null
    Expand-Archive -Path $zip -DestinationPath $OvmsDir -Force
    Remove-Item $zip -Force
} else {
    Write-Host "[2/4] OVMS 폴더가 이미 존재합니다." -ForegroundColor Green
}

$ovmsExe = Get-ChildItem $OvmsDir -Recurse -Filter "ovms.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
$setupVars = Get-ChildItem $OvmsDir -Recurse -Filter "setupvars.bat" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $ovmsExe -or -not $setupVars) {
    throw "OVMS 설치 파일에서 ovms.exe/setupvars.bat를 찾지 못했습니다."
}
Write-Host "OVMS: $($ovmsExe.FullName)" -ForegroundColor DarkGray

# Qwen3.8은 2026.4+ runtime을 명시적으로 요구한다. 현재 bootstrap이
# 2026.4 weekly를 받으므로 별도 runtime 이름으로도 준비해 모델 전환 시
# 정상 Coder를 내린 뒤 runtime missing이 되는 상황을 막는다.
$QwenRuntime = Join-Path $Runtime "ovms_2026.4"
if (-not (Test-Path $QwenRuntime)) {
    Write-Host "[runtime] Qwen3.8용 OVMS 2026.4 복제..." -ForegroundColor Yellow
    Copy-Item -LiteralPath $OvmsDir -Destination $QwenRuntime -Recurse -Force
}

if (-not (Get-Command rg -ErrorAction SilentlyContinue)) {
    Write-Host "[속도] ripgrep 설치..." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id BurntSushi.ripgrep.MSVC -e --accept-source-agreements --accept-package-agreements
    }
}

if (-not $SkipGrok) {
    Write-Host "[3/4] Grok Build 확인..." -ForegroundColor Yellow
    if (-not (Get-Command grok -ErrorAction SilentlyContinue)) {
        irm https://x.ai/cli/install.ps1 | iex
    } else {
        Write-Host "Grok Build 이미 설치됨." -ForegroundColor Green
    }
    & (Join-Path $Root "03-CONFIGURE-GROK.ps1")
} else {
    Write-Host "[3/4] Grok Build 설치 건너뜀" -ForegroundColor DarkGray
}

Write-Host "[4/4] 설치 완료" -ForegroundColor Green
Write-Host ""
Write-Host "다음 실행:" -ForegroundColor Cyan
Write-Host "  .\02-START-OVMS.ps1"
Write-Host ""
Write-Host "첫 실행 때 Qwen3-Coder INT4 모델이 자동 다운로드됩니다."
