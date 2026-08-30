param(
    [string]$BaseUrl = "http://127.0.0.1:8000/v3",
    [string]$ModelName = "Qwen3-Coder-30B-A3B-Instruct"
)

$ErrorActionPreference = "Stop"
$GrokDir = Join-Path $HOME ".grok"
$Config = Join-Path $GrokDir "config.toml"
New-Item -ItemType Directory -Force -Path $GrokDir | Out-Null

$text = if (Test-Path $Config) { Get-Content $Config -Raw } else { "" }

# 이전 LocalCoder 블록/모델 섹션을 제거한다.
$begin = "# >>> LOCALCODER-TURBO >>>"
$end = "# <<< LOCALCODER-TURBO <<<"
$markerPattern = [regex]::Escape($begin) + ".*?" + [regex]::Escape($end)
$text = [regex]::Replace(
    $text,
    $markerPattern,
    "",
    [System.Text.RegularExpressions.RegexOptions]::Singleline
)

$modelSectionPattern = '(?ms)^\[model\.local-qwen-coder\]\s*.*?(?=^\[|\z)'
$text = [regex]::Replace($text, $modelSectionPattern, "")

# [models] 테이블은 중복 생성하지 않고 default만 갱신/추가한다.
$modelsMatch = [regex]::Match($text, '(?ms)^\[models\]\s*(.*?)(?=^\[|\z)')
if ($modelsMatch.Success) {
    $section = $modelsMatch.Value
    if ($section -match '(?m)^\s*default\s*=') {
        $updated = [regex]::Replace(
            $section,
            '(?m)^\s*default\s*=.*$',
            'default = "local-qwen-coder"',
            1
        )
    } else {
        $updated = $section.TrimEnd() + "`r`ndefault = `"local-qwen-coder`"`r`n"
    }
    $text = $text.Substring(0, $modelsMatch.Index) + $updated + $text.Substring($modelsMatch.Index + $modelsMatch.Length)
} else {
    if ($text.Trim().Length -gt 0) { $text = $text.TrimEnd() + "`r`n`r`n" }
    $text += "[models]`r`ndefault = `"local-qwen-coder`"`r`n"
}

$modelBlock = @"

$begin
[model.local-qwen-coder]
model = "$ModelName"
base_url = "$BaseUrl"
name = "Qwen3 Coder 30B - OpenVINO Arc"
api_backend = "chat_completions"
context_window = 32768
temperature = 0.05

[model.local-qwen38]
model = "Qwen3.8-27B"
base_url = "$BaseUrl"
name = "Qwen3.8 27B - OpenVINO Arc"
api_backend = "chat_completions"
context_window = 32768
temperature = 0.05
$end
"@

$text = $text.TrimEnd() + "`r`n" + $modelBlock.TrimStart() + "`r`n"
Set-Content -Path $Config -Value $text -Encoding UTF8

Write-Host "Grok Build 로컬 모델 설정 완료:" -ForegroundColor Green
Write-Host "  $Config"
Write-Host "  model = local-qwen-coder"
Write-Host "  base  = $BaseUrl"
