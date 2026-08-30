param(
    [int]$Runs = 3,
    [string]$BaseUrl = "http://127.0.0.1:8000/v3",
    [string]$Model = "Qwen3-Coder-30B-A3B-Instruct",
    [int]$MaxTokens = 256,
    # -1이면 보내지 않는다. Qwen3.8 내장 MTP의 실효값을 2/3/5로 A/B 측정할 때 사용.
    [int]$AssistantTokens = -1,
    # 에이전트처럼 앞부분이 동일한 긴 프롬프트를 두 번 보내
    # prefix caching이 실제로 동작하는지 확인한다.
    [switch]$TestPrefixCache
)

$ErrorActionPreference = "Stop"

Write-Host ""
Write-Host "=== LocalCoder Turbo Benchmark ===" -ForegroundColor Cyan
Write-Host "Model : $Model"
Write-Host "API   : $BaseUrl"
Write-Host ""
Write-Host "TTFT = 첫 토큰까지 걸린 시간(prefill 성능)" -ForegroundColor DarkGray
Write-Host "Decode = 첫 토큰 이후 생성 속도(메모리 대역폭 성능)" -ForegroundColor DarkGray
Write-Host ""

Add-Type -AssemblyName System.Net.Http

function Invoke-StreamedCompletion {
    param([string]$Prompt, [string]$SystemPrompt = "You are a concise coding assistant.")

    $request = @{
        model    = $Model
        messages = @(
            @{ role = "system"; content = $SystemPrompt },
            @{ role = "user";   content = $Prompt }
        )
        temperature          = 0
        max_tokens           = $MaxTokens
        stream               = $true
        stream_options       = @{ include_usage = $true }
        chat_template_kwargs = @{ enable_thinking = $false }
    }
    if ($AssistantTokens -ge 0) {
        $request.num_assistant_tokens = $AssistantTokens
    }
    $body = $request | ConvertTo-Json -Depth 10 -Compress

    $client = New-Object System.Net.Http.HttpClient
    $client.Timeout = [TimeSpan]::FromMinutes(10)
    $content = New-Object System.Net.Http.StringContent($body, [System.Text.Encoding]::UTF8, "application/json")

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $ttft = $null
    $tokens = 0
    $promptTokens = $null
    $completionTokens = $null

    try {
        # PostAsync는 응답 전체를 버퍼링하므로 TTFT를 측정할 수 없다.
        # ResponseHeadersRead로 헤더만 받은 뒤 본문을 직접 스트리밍해야 한다.
        $req = New-Object System.Net.Http.HttpRequestMessage(
            [System.Net.Http.HttpMethod]::Post, "$BaseUrl/chat/completions")
        $req.Content = $content
        $resp = $client.SendAsync(
            $req, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead
        ).GetAwaiter().GetResult()
        if (-not $resp.IsSuccessStatusCode) {
            $detail = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            throw "HTTP $([int]$resp.StatusCode): $detail"
        }
        $stream = $resp.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
        $reader = New-Object System.IO.StreamReader($stream)

        while (-not $reader.EndOfStream) {
            $line = $reader.ReadLine()
            if (-not $line -or -not $line.StartsWith("data:")) { continue }
            $payload = $line.Substring(5).Trim()
            if ($payload -eq "[DONE]") { break }

            try { $obj = $payload | ConvertFrom-Json } catch { continue }

            if ($obj.usage) {
                if ($obj.usage.prompt_tokens)     { $promptTokens = $obj.usage.prompt_tokens }
                if ($obj.usage.completion_tokens) { $completionTokens = $obj.usage.completion_tokens }
            }
            $delta = $obj.choices[0].delta
            if ($delta -and $delta.content) {
                if ($null -eq $ttft) { $ttft = $sw.Elapsed.TotalSeconds }
                $tokens++
            }
        }
        $reader.Dispose()
    } finally {
        $client.Dispose()
    }

    $sw.Stop()
    $total = $sw.Elapsed.TotalSeconds
    if ($null -eq $ttft) { $ttft = $total }
    $decodeSec = $total - $ttft
    $emitted = if ($completionTokens) { $completionTokens } else { $tokens }

    [PSCustomObject]@{
        TotalSec     = [math]::Round($total, 2)
        TtftSec      = [math]::Round($ttft, 3)
        DecodeTokS   = if ($decodeSec -gt 0.05) { [math]::Round($emitted / $decodeSec, 1) } else { $null }
        OutTokens    = $emitted
        PromptTokens = $promptTokens
    }
}

$prompt = @"
다음 Python 함수를 더 안전하게 리팩터링하고 코드만 출력해:
def read_json(p):
    import json
    return json.load(open(p))
"@

# --- 1. 기본 벤치마크 -------------------------------------------------------
Write-Host "[1] 짧은 프롬프트 반복" -ForegroundColor Cyan
$rows = @()
for ($i = 1; $i -le $Runs; $i++) {
    $r = Invoke-StreamedCompletion -Prompt $prompt
    $rows += ($r | Add-Member -NotePropertyName Run -NotePropertyValue $i -PassThru)
}
$rows | Format-Table Run, TtftSec, DecodeTokS, OutTokens, PromptTokens, TotalSec -AutoSize

if ($rows.Count -gt 1) {
    $warm = $rows | Select-Object -Skip 1
    $avgTtft = ($warm | Measure-Object TtftSec -Average).Average
    $avgDec  = ($warm | Where-Object { $_.DecodeTokS } | Measure-Object DecodeTokS -Average).Average
    Write-Host ""
    Write-Host ("  Warm 평균 TTFT   : {0:N3} s" -f $avgTtft) -ForegroundColor Green
    if ($avgDec) {
        Write-Host ("  Warm 평균 Decode : {0:N1} tok/s" -f $avgDec) -ForegroundColor Green
    }
}

# --- 2. prefix caching 확인 -------------------------------------------------
if ($TestPrefixCache) {
    Write-Host ""
    Write-Host "[2] prefix caching 확인 (같은 긴 접두사를 두 번 전송)" -ForegroundColor Cyan

    $filler = ("# 이 줄은 프롬프트를 길게 만들기 위한 더미 컨텍스트입니다.`n" * 400)
    $long = $filler + "`n위 컨텍스트는 무시하고 답해라. 질문: "

    $a = Invoke-StreamedCompletion -Prompt ($long + "1 더하기 1은?")
    $b = Invoke-StreamedCompletion -Prompt ($long + "2 더하기 2는?")

    Write-Host ("  1회차 TTFT : {0:N3} s  (prompt {1} tok)" -f $a.TtftSec, $a.PromptTokens)
    Write-Host ("  2회차 TTFT : {0:N3} s  (prompt {1} tok)" -f $b.TtftSec, $b.PromptTokens)

    if ($a.TtftSec -gt 0 -and $b.TtftSec -lt ($a.TtftSec * 0.7)) {
        Write-Host "  => prefix caching 동작 중 (2회차 prefill이 크게 단축됨)" -ForegroundColor Green
    } else {
        Write-Host "  => 캐시 효과가 뚜렷하지 않습니다." -ForegroundColor Yellow
        Write-Host "     02-START-OVMS.ps1 을 -ForceRestart 로 다시 띄워 플래그를 확인하세요." -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "TTFT가 길면 prefill(컨텍스트 크기) 문제, Decode가 낮으면 메모리 대역폭 문제입니다." -ForegroundColor DarkGray
Write-Host "자세한 해석은 docs\SPEED-TUNING.md 참고." -ForegroundColor DarkGray
