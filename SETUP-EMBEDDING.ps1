param(
    [string]$Model = "embeddinggemma:300m-qat-q4_0",
    [string]$BaseUrl = "http://127.0.0.1:11434/v1",
    [switch]$Persist
)

$ErrorActionPreference = "Stop"
Write-Host "=== LocalCoder optional embedding setup ===" -ForegroundColor Cyan

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    throw "ollama 명령을 찾지 못했습니다. Ollama를 설치/실행한 뒤 다시 시도하세요."
}

Write-Host "[1/3] 모델 확인: $Model"
$names = @(& ollama list 2>$null | Select-Object -Skip 1 | ForEach-Object {
    $line = $_.ToString().Trim()
    if ($line) { ($line -split '\s+')[0] }
})
if ($names -notcontains $Model) {
    Write-Host "모델이 없어 내려받습니다..." -ForegroundColor Yellow
    & ollama pull $Model
    if ($LASTEXITCODE -ne 0) { throw "ollama pull 실패: $Model" }
} else {
    Write-Host "이미 설치되어 있습니다." -ForegroundColor Green
}

Write-Host "[2/3] OpenAI-compatible embeddings endpoint 확인"
$body = @{
    model = $Model
    input = @("localcoder embedding health check")
} | ConvertTo-Json -Depth 5
try {
    $resp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/embeddings" -ContentType "application/json" -Body $body -TimeoutSec 60
    if (-not $resp.data -or -not $resp.data[0].embedding) {
        throw "embedding vector가 응답에 없습니다."
    }
    Write-Host "Embedding API 정상" -ForegroundColor Green
} catch {
    Write-Warning "Embedding API 확인 실패: $($_.Exception.Message)"
    Write-Host "Ollama 서버가 실행 중인지 확인한 뒤 다시 실행하세요. 모델 설치 자체는 유지됩니다."
    exit 2
}

Write-Host "[3/3] LocalCoder 설정"
if ($Persist) {
    [Environment]::SetEnvironmentVariable("LOCALCODER_EMBEDDING_BASE_URL", $BaseUrl, "User")
    [Environment]::SetEnvironmentVariable("LOCALCODER_EMBEDDING_MODEL", $Model, "User")
    Write-Host "사용자 환경변수에 영구 저장했습니다. LocalCoder를 다시 실행하세요." -ForegroundColor Green
} else {
    Write-Host "현재 PowerShell 세션에서 사용하려면:" -ForegroundColor Yellow
    Write-Host "  `$env:LOCALCODER_EMBEDDING_BASE_URL = '$BaseUrl'"
    Write-Host "  `$env:LOCALCODER_EMBEDDING_MODEL = '$Model'"
    Write-Host "영구 저장까지 하려면: .\SETUP-EMBEDDING.ps1 -Persist"
}
