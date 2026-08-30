param([string]$Output = "")
$ErrorActionPreference='Stop'; $Here=Split-Path -Parent $MyInvocation.MyCommand.Path; $Root=if(Test-Path (Join-Path $Here "app")){$Here}else{Split-Path -Parent $Here}; Set-Location $Root
$expr = if($Output){"from app.backup_restore import create_backup; print(create_backup(r'''$Output'''))"}else{"from app.backup_restore import create_backup; print(create_backup())"}
py -3.12 -c $expr
