$ErrorActionPreference = "SilentlyContinue"
Write-Host "=== GalaxyBook LocalCoder Turbo 진단 ===" -ForegroundColor Cyan

Write-Host "`n[GPU]"
Get-CimInstance Win32_VideoController |
    Select-Object Name, DriverVersion, AdapterRAM |
    Format-Table -AutoSize

Write-Host "[RAM]"
$cs = Get-CimInstance Win32_ComputerSystem
"{0:N1} GB" -f ($cs.TotalPhysicalMemory / 1GB)

Write-Host "`n[Python]"
py -0p

Write-Host "`n[OVMS]"
try {
    $models = Invoke-RestMethod http://127.0.0.1:8000/v1/models -TimeoutSec 3
    $models | ConvertTo-Json -Depth 6
} catch {
    Write-Host "OVMS API 응답 없음" -ForegroundColor Yellow
}

Write-Host "`n[OVMS Process]"
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -ieq "ovms.exe" } |
    Select-Object ProcessId, Name, CommandLine |
    Format-List

Write-Host "`n[Grok]"
if (Get-Command grok -ErrorAction SilentlyContinue) {
    grok --version
} else {
    Write-Host "grok 미설치"
}

Write-Host "`n[ripgrep]"
if (Get-Command rg -ErrorAction SilentlyContinue) {
    rg --version | Select-Object -First 1
} else {
    Write-Host "rg 미설치 - 자체 Python 검색으로 fallback (rg 설치 권장)" -ForegroundColor Yellow
}
