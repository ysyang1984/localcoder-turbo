param([switch]$Json)
$ErrorActionPreference='Continue'
$Root=Split-Path -Parent $PSScriptRoot
$rows=@()
function Add($name,$ok,$detail){$script:rows += [pscustomobject]@{name=$name;pass=[bool]$ok;detail=$detail}}
Add 'non-admin install target' (-not ($Root -like 'C:\Program Files*')) $Root
Add 'python launcher' ([bool](Get-Command py -ErrorAction SilentlyContinue)) ((Get-Command py -ErrorAction SilentlyContinue).Source)
Add 'CodeMirror assets' (Test-Path (Join-Path $Root 'app\ui\vendor\codemirror\lib\codemirror.js')) 'offline vendor'
Add 'installer' (Test-Path (Join-Path $Root 'deployment\INSTALL-LOCALCODER.ps1')) 'present'
Add 'uninstaller' (Test-Path (Join-Path $Root 'deployment\UNINSTALL-LOCALCODER.ps1')) 'present'
Add 'portable builder' (Test-Path (Join-Path $Root 'deployment\BUILD-PORTABLE.ps1')) 'present'
Add 'deployment common' (Test-Path (Join-Path $Root 'deployment\DEPLOYMENT-COMMON.ps1')) 'safe copy helper present'
Add 'developer projects excluded' (-not (Test-Path (Join-Path $Root 'projects'))) 'projects/ must never ship'
Add 'runtime state excluded' (-not (Test-Path (Join-Path $Root 'runtime\webui-state.json'))) 'mutable developer state must never ship'
Add 'update rollback' ((Get-Content (Join-Path $Root 'deployment\UPDATE-LOCALCODER.ps1') -Raw) -match '자동 롤백') 'transactional patch update'
if($Json){$rows|ConvertTo-Json -Depth 4}else{$rows|Format-Table -AutoSize}
if(@($rows|Where-Object{-not $_.pass}).Count -gt 0){exit 1}
