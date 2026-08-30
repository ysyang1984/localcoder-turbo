param([Parameter(Mandatory=$true)][string]$Package,[switch]$Confirm)
if(-not $Confirm){throw '업데이트는 -Confirm이 필요합니다.'}
$ErrorActionPreference='Stop'
$InstallDir=Split-Path -Parent $MyInvocation.MyCommand.Path
$DataDir=if($env:LOCALCODER_DATA_DIR){$env:LOCALCODER_DATA_DIR}else{"$env:LOCALAPPDATA\LocalCoder"}
$updateRoot=Join-Path $DataDir 'updates'; New-Item -ItemType Directory -Force -Path $updateRoot|Out-Null
$stamp=Get-Date -Format 'yyyyMMdd-HHmmss'; $rollback=Join-Path $updateRoot "rollback-$stamp"; $stage=Join-Path $updateRoot "stage-$stamp"
New-Item -ItemType Directory -Force -Path $rollback,$stage|Out-Null
Write-Host "업데이트 전 프로그램 스냅샷: $rollback" -ForegroundColor Cyan
# Keep runtime binaries but exclude transient/user data.
Get-ChildItem $InstallDir -Force | Where-Object {$_.Name -notin @('runtime','data')} | ForEach-Object { Copy-Item $_.FullName -Destination $rollback -Recurse -Force }
$baseline = @(Get-ChildItem $InstallDir -File -Recurse -Force | Where-Object { $_.FullName -notlike (Join-Path $InstallDir 'runtime*') -and $_.FullName -notlike (Join-Path $InstallDir 'data*') } | ForEach-Object { $_.FullName.Substring($InstallDir.Length).TrimStart('\') })
Expand-Archive -LiteralPath $Package -DestinationPath $stage -Force
$source=$stage
$children=@(Get-ChildItem $stage -Force); if($children.Count -eq 1 -and $children[0].PSIsContainer){$source=$children[0].FullName}
try {
    Get-ChildItem $source -Force | ForEach-Object {
        if($_.Name -in @('runtime','data')) { return }
        Copy-Item $_.FullName -Destination $InstallDir -Recurse -Force
    }
    Push-Location $InstallDir
    py -3.12 -m compileall -q app
    if($LASTEXITCODE -ne 0){throw 'compileall health check failed'}
    py -3.12 -c "import app.webui, app.models, app.paths; print('health ok')"
    if($LASTEXITCODE -ne 0){throw 'import health check failed'}
    Pop-Location
    Write-Host '업데이트 health check PASS' -ForegroundColor Green
} catch {
    Write-Warning "업데이트 실패 → 자동 롤백: $($_.Exception.Message)"
    # Remove files introduced only by the failed update before restoring the baseline.
    Get-ChildItem $InstallDir -File -Recurse -Force | Where-Object {
        $_.FullName -notlike (Join-Path $InstallDir 'runtime*') -and $_.FullName -notlike (Join-Path $InstallDir 'data*')
    } | ForEach-Object {
        $rel=$_.FullName.Substring($InstallDir.Length).TrimStart('\')
        if($baseline -notcontains $rel){Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue}
    }
    Get-ChildItem $rollback -Force | ForEach-Object { Copy-Item $_.FullName -Destination $InstallDir -Recurse -Force }
    throw
} finally { Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue }
