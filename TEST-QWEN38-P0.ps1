param(
    [int]$ReadyTimeoutSec = 1800,
    [int]$AgentAttempts = 3,
    [switch]$KeepSmokeDir
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$SmokeDir = Join-Path $Root "runtime\p0-qwen38-smoke"
$Target = Join-Path $SmokeDir "qwen38_smoke.txt"
$Expected = "QWEN38_OK"

Write-Host "=== Qwen3.8 P0 실제 Tool Smoke Test ===" -ForegroundColor Cyan
Write-Host "1) Qwen3.8 OVMS 기동"
& (Join-Path $Root "02-START-OVMS.ps1") -ModelId qwen38 -ForceRestart

$deadline = (Get-Date).AddSeconds($ReadyTimeoutSec)
$ready = $false
while ((Get-Date) -lt $deadline) {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:8000/v1/models" -TimeoutSec 3
        $names = @($r.data | ForEach-Object { if ($_.id) { $_.id } elseif ($_.name) { $_.name } })
        if ($names -contains "Qwen3.8-27B") {
            $ready = $true
            break
        }
    } catch {}
    Start-Sleep -Seconds 3
}
if (-not $ready) {
    throw "Qwen3.8-27B가 /v1/models 에서 준비되지 않았습니다. runtime/logs/ovms.log 확인 필요."
}
Write-Host "2) /v1/models 확인 완료: Qwen3.8-27B" -ForegroundColor Green

New-Item -ItemType Directory -Force -Path $SmokeDir | Out-Null
Remove-Item $Target -Force -ErrorAction SilentlyContinue

$prompt = "qwen38_smoke.txt 파일을 새로 만들고 내용은 QWEN38_OK 한 줄만 넣어. 설명보다 write_file 도구를 즉시 사용하고 파일 생성 후 완료 여부만 짧게 답해."
$ok = $false
for ($i = 1; $i -le $AgentAttempts; $i++) {
    Write-Host "3) 에이전트 Tool 지시 시도 $i/$AgentAttempts" -ForegroundColor Yellow
    & py -3.12 -m app.cli --root $SmokeDir --profile turbo --model-id qwen38 -p $prompt
    if (Test-Path $Target) {
        $content = (Get-Content $Target -Raw -Encoding UTF8).Trim()
        if ($content -eq $Expected) {
            $ok = $true
            break
        }
    }
    Remove-Item $Target -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

if (-not $ok) {
    throw "Qwen3.8 에이전트가 $AgentAttempts 회 안에 write_file 지시를 성공하지 못했습니다."
}

Write-Host "PASS: qwen38_smoke.txt = QWEN38_OK" -ForegroundColor Green
if (-not $KeepSmokeDir) {
    Remove-Item $SmokeDir -Recurse -Force -ErrorAction SilentlyContinue
}
