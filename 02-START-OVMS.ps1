param(
    [ValidateSet("", "coder", "qwen38")]
    [string]$ModelId = "",
    [string]$Model = "OpenVINO/Qwen3-Coder-30B-A3B-Instruct-int4-ov",
    [string]$ModelName = "Qwen3-Coder-30B-A3B-Instruct",
    [string]$ToolParser = "qwen3coder",
    [string]$Task = "text_generation",
    [string]$ExtraArgs = "",
    # 모델별 OVMS runtime. 비어 있으면 ModelId에 맞는 기본 경로를 사용한다.
    [string]$RuntimeDir = "",
    # OVMS 버전/모델마다 compile cache를 분리해 stale blob 충돌을 막는다.
    [string]$CacheNamespace = "",
    [int]$Port = 8000,
    [ValidateSet("GPU", "CPU", "NPU", "AUTO")]
    [string]$Device = "GPU",
    # u8 KV 캐시: 정확도 손실은 거의 없고 KV 메모리를 절반으로 줄인다.
    # 32GB 공유 메모리(iGPU) 환경에서 컨텍스트를 두 배로 쓸 수 있게 해 준다.
    [ValidateSet("u8", "")]
    [string]$KvCachePrecision = "u8",
    # KV 캐시 고정 할당(GB). 0이면 동적 할당.
    #
    # 반드시 0으로 두십시오. Arc 140V(공유 메모리)에서 --cache_size 를 주면
    # KV 캐시가 static 풀로 잡히면서 디코드가 7배 느려집니다. 2026-08-29 실측:
    #   튜닝 없음            31.6 tok/s
    #   u8 만                34.9 tok/s
    #   cache_size 2 만       4.8 tok/s   <-- 이것만으로 붕괴
    #   max_num_seqs 4 만    33.3 tok/s
    #   u8 + dynamic + 4     34.7 tok/s   <-- 권장
    # 컨텍스트가 부족하면 cache_size 를 키우지 말고 u8 유지 + 프롬프트를 줄이십시오.
    [int]$CacheSizeGb = 0,
    # 1인 개발 환경에서는 동시 시퀀스가 많을 필요가 없다(기본 256 -> 4).
    [int]$MaxNumSeqs = 4,
    # 큰 모델 교체 직후 Arc 공유메모리가 실제로 회수될 때까지 기다린다.
    # 이 값 아래에서 다음 15~16GB 모델을 올리면 Windows paging/wedge 위험이 크다.
    [double]$MinFreeBeforeLoadGb = 10.0,
    [int]$MemoryReclaimTimeoutSec = 120,
    [int]$MemoryStableSamples = 3,
    [switch]$Foreground,
    [switch]$ForceRestart
)

$ErrorActionPreference = "Stop"
if ($ModelId -eq "coder") {
    $Model = "OpenVINO/Qwen3-Coder-30B-A3B-Instruct-int4-ov"
    $ModelName = "Qwen3-Coder-30B-A3B-Instruct"
    $ToolParser = "qwen3coder"
    $ExtraArgs = ""
} elseif ($ModelId -eq "qwen38") {
    # Intel 공식 예시는 --task/--tool_parser 없이 VLM로 기동한다.
    # 2026.3 + text_generation 조합은 로드 직후 프로세스가 죽었다.
    $Model = "OpenVINO/Qwen3.8-27B-int4-ov"
    $ModelName = "Qwen3.8-27B"
    $ToolParser = ""
    $Task = ""
    $KvCachePrecision = ""
    $CacheSizeGb = 0
    $MaxNumSeqs = 1
    if ($MinFreeBeforeLoadGb -lt 12.0) { $MinFreeBeforeLoadGb = 12.0 }
    $ExtraArgs = "--allowed_media_domains all"
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$RuntimeRoot = Join-Path $Root "runtime"
$DataRoot = if ($env:LOCALCODER_DATA_DIR) { [IO.Path]::GetFullPath($env:LOCALCODER_DATA_DIR) } elseif (Test-Path (Join-Path $Root "portable.flag")) { Join-Path $Root "data" } else { $RuntimeRoot }
$ModelsRoot = if ($env:LOCALCODER_MODELS_DIR) { [IO.Path]::GetFullPath($env:LOCALCODER_MODELS_DIR) } else { Join-Path $DataRoot "models" }
if (-not $RuntimeDir) {
    $RuntimeDir = if ($ModelId -eq "qwen38") { "ovms_2026.4" } else { "ovms" }
}
if (-not [System.IO.Path]::IsPathRooted($RuntimeDir)) {
    $RuntimeDir = Join-Path $RuntimeRoot $RuntimeDir
}
$OvmsDir = $RuntimeDir
if (-not $CacheNamespace) {
    $CacheNamespace = if ($ModelId -eq "qwen38") { "qwen38-2026.4" } else { "coder-2026.3" }
}
$ModelsDir = $ModelsRoot
$CacheDir = Join-Path (Join-Path $DataRoot "ovcache") $CacheNamespace
$LogsDir = Join-Path $DataRoot "logs"
New-Item -ItemType Directory -Force -Path $ModelsDir, $CacheDir, $LogsDir | Out-Null

# 현재 모델을 내리기 전에 target runtime이 실제로 준비됐는지 먼저 확인한다.
# Qwen3.8 runtime 누락 때문에 정상 Coder까지 내려가는 실패를 막는다.
$ovmsExe = Get-ChildItem $OvmsDir -Recurse -Filter "ovms.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
$setupVars = Get-ChildItem $OvmsDir -Recurse -Filter "setupvars.bat" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $ovmsExe -or -not $setupVars) {
    throw "요청 모델용 OVMS runtime이 없습니다: $OvmsDir"
}

function Get-ReadyModelNames {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/models" -TimeoutSec 2
        return @($r.data | ForEach-Object { if ($_.id) { $_.id } elseif ($_.name) { $_.name } })
    } catch { return @() }
}

function Get-FreePhysicalGb {
    try {
        $os = Get-CimInstance Win32_OperatingSystem
        return [double]$os.FreePhysicalMemory / 1MB
    } catch {
        return -1.0
    }
}

function Get-OvmsProcessesForPort {
    return @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -ieq "ovms.exe" -and (
            -not $_.CommandLine -or $_.CommandLine -match ("--rest_port\s+" + $Port + "(?:\s|$)")
        )
    })
}

function Wait-MemoryReclaim {
    param([double]$RequiredGb)
    $deadline = (Get-Date).AddSeconds([Math]::Max(5, $MemoryReclaimTimeoutSec))
    $stable = 0
    $lastFree = Get-FreePhysicalGb
    while ((Get-Date) -lt $deadline) {
        $procs = @(Get-OvmsProcessesForPort)
        $lastFree = Get-FreePhysicalGb
        if ($procs.Count -eq 0 -and ($lastFree -lt 0 -or $lastFree -ge $RequiredGb)) {
            $stable++
            if ($stable -ge [Math]::Max(1, $MemoryStableSamples)) {
                if ($lastFree -ge 0) {
                    Write-Host ("공유메모리 회수 완료: 가용 {0:N1} GB" -f $lastFree) -ForegroundColor Green
                }
                return
            }
        } else {
            $stable = 0
        }
        Start-Sleep -Seconds 1
    }
    if ($lastFree -ge 0) {
        throw ("모델 로드 전 메모리 회수 부족: 가용 {0:N1} GB / 필요 {1:N1} GB. 브라우저·Docker 등 메모리를 줄인 뒤 다시 시도하세요." -f $lastFree, $RequiredGb)
    }
    throw "모델 로드 전 OVMS 프로세스가 완전히 종료되지 않았습니다."
}

$readyNames = @(Get-ReadyModelNames)
if (($readyNames -contains $ModelName) -and -not $ForceRestart) {
    Write-Host "요청 모델이 이미 준비됨: $ModelName" -ForegroundColor Green
    exit 0
}
# 다른 모델이 같은 포트에 떠 있으면 새 OVMS를 겹쳐 띄우지 않고 교체한다.
if ($readyNames.Count -gt 0 -and -not $ForceRestart) {
    Write-Host "다른 모델이 실행 중이므로 $ModelName 으로 교체합니다: $($readyNames -join ', ')" -ForegroundColor Yellow
    $ForceRestart = $true
}

if ($ForceRestart) {
    $beforeFree = Get-FreePhysicalGb
    $procs = @(Get-OvmsProcessesForPort)
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($procs.Count -gt 0) {
        Write-Host ("기존 OVMS 종료 · 공유메모리 회수 대기 (최소 {0:N1} GB)" -f $MinFreeBeforeLoadGb) -ForegroundColor Yellow
    }
    Wait-MemoryReclaim -RequiredGb $MinFreeBeforeLoadGb
}
elseif (@(Get-OvmsProcessesForPort).Count -eq 0) {
    # 초기 기동도 메모리가 이미 바닥난 상태라면 wedge 대신 명확히 중단한다.
    $freeNow = Get-FreePhysicalGb
    if ($freeNow -ge 0 -and $freeNow -lt $MinFreeBeforeLoadGb) {
        throw ("모델 로드 전 가용 메모리 부족: {0:N1} GB / 필요 {1:N1} GB" -f $freeNow, $MinFreeBeforeLoadGb)
    }
}

$log = Join-Path $LogsDir ("ovms-" + $(if($ModelId){$ModelId}else{"custom"}) + ".log")
$argList = @(
    "--model_repository_path `"$ModelsDir`""
    "--source_model $Model"
    "--target_device $Device"
    "--rest_port $Port"
    "--cache_dir `"$CacheDir`""
    "--model_name $ModelName"
)
if ($Task) { $argList += "--task $Task" }
if ($ToolParser) { $argList += "--tool_parser $ToolParser" }
# Qwen3.8은 네이티브 VLM이라 --task를 생략해 자동 감지하지만, 연속 배칭
# 스케줄러 튜닝은 텍스트 전용 모델과 똑같이 필요하다. 이전에는 이 블록이
# text_generation에만 걸려 Qwen3.8의 MaxNumSeqs=1 설정이 실제 그래프에
# 전달되지 않고 OVMS 기본값 256으로 남았다.
$argList += "--enable_prefix_caching true"
$argList += "--dynamic_split_fuse true"
$argList += "--max_num_seqs $MaxNumSeqs"
if ($KvCachePrecision) { $argList += "--kv_cache_precision $KvCachePrecision" }
if ($CacheSizeGb -gt 0) { $argList += "--cache_size $CacheSizeGb" }
if ($ExtraArgs) { $argList += $ExtraArgs }
$argsText = $argList -join " "

$cmd = "call `"$($setupVars.FullName)`" && `"$($ovmsExe.FullName)`" $argsText"

Write-Host ""
Write-Host "=== OpenVINO 로컬 모델 시작 ===" -ForegroundColor Cyan
Write-Host "Model : $Model"
Write-Host "Device: $Device"
Write-Host "API   : http://127.0.0.1:$Port/v3"
Write-Host "Runtime: $OvmsDir"
Write-Host "Cache : $CacheDir"
Write-Host "Tuning: prefix_caching=on, split_fuse=on, kv=$(if($KvCachePrecision){$KvCachePrecision}else{'model default'}), max_num_seqs=$MaxNumSeqs"
Write-Host ("Memory barrier: before load >= {0:N1} GB free" -f $MinFreeBeforeLoadGb)
Write-Host ""

if ($Foreground) {
    & cmd.exe /d /c $cmd
    exit $LASTEXITCODE
}

# 에이전트/작업 스케줄러의 Job Object가 자식 프로세스를 같이 죽이지 않게
# WMI로 분리 기동한다. 작은 launch 스크립트에 인자를 고정한다.
$launcher = Join-Path $LogsDir "ovms-launch.cmd"
@(
    "@echo off"
    "set OVMS_MEDIA_URL_ALLOW_REDIRECTS=1"
    "call `"$($setupVars.FullName)`""
    "`"$($ovmsExe.FullName)`" $argsText >> `"$log`" 2>&1"
) | Set-Content -Path $launcher -Encoding ASCII
$created = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = "cmd.exe /d /c `"$launcher`""
}
if ($created.ReturnValue -ne 0) {
    throw "OVMS 기동 실패 (WMI ReturnValue=$($created.ReturnValue))"
}
Write-Host "OVMS 프로세스를 시작했습니다. (pid $($created.ProcessId))" -ForegroundColor Green
Write-Host "첫 모델 다운로드/로드 상태는 다음 파일에서 확인할 수 있습니다:"
Write-Host "  $log"
Write-Host ""
Write-Host "준비 확인:"
Write-Host "  Invoke-RestMethod http://127.0.0.1:$Port/v1/models"
