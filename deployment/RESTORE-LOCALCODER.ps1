param([Parameter(Mandatory=$true)][string]$Backup,[switch]$Confirm)
if(-not $Confirm){throw '복원은 -Confirm이 필요합니다.'}
$ErrorActionPreference='Stop'; $Here=Split-Path -Parent $MyInvocation.MyCommand.Path; $Root=if(Test-Path (Join-Path $Here "app")){$Here}else{Split-Path -Parent $Here}; Set-Location $Root
py -3.12 -c "from app.backup_restore import restore_backup; print(restore_backup(r'''$Backup''', confirm=True))"
