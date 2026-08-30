# Shared deployment copy helpers. PowerShell 5.1 compatible.
Set-StrictMode -Version 2.0

function Test-LocalCoderReparsePoint {
    param([Parameter(Mandatory=$true)][System.IO.FileSystemInfo]$Item)
    return (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
}

function Copy-LocalCoderTreeSafe {
    param(
        [Parameter(Mandatory=$true)][string]$Source,
        [Parameter(Mandatory=$true)][string]$Destination,
        [string[]]$ExcludeNames = @()
    )
    $src = Get-Item -LiteralPath $Source -Force -ErrorAction Stop
    if (Test-LocalCoderReparsePoint $src) {
        Write-Verbose "Skip reparse point: $($src.FullName)"
        return
    }
    if (-not $src.PSIsContainer) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
        Copy-Item -LiteralPath $src.FullName -Destination $Destination -Force
        return
    }

    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    foreach ($child in Get-ChildItem -LiteralPath $src.FullName -Force -ErrorAction Stop) {
        if ($ExcludeNames -contains $child.Name) { continue }
        if (Test-LocalCoderReparsePoint $child) {
            Write-Verbose "Skip reparse point: $($child.FullName)"
            continue
        }
        $dst = Join-Path $Destination $child.Name
        if ($child.PSIsContainer) {
            Copy-LocalCoderTreeSafe -Source $child.FullName -Destination $dst
        } else {
            Copy-Item -LiteralPath $child.FullName -Destination $dst -Force
        }
    }
}

function Copy-LocalCoderProgramFiles {
    param(
        [Parameter(Mandatory=$true)][string]$SourceRoot,
        [Parameter(Mandatory=$true)][string]$DestinationRoot,
        [switch]$IncludeOvms,
        [switch]$IncludeModels,
        [switch]$Portable
    )
    $topExclude = @(
        '.git','__pycache__','.pytest_cache','.ruff_cache','.mypy_cache',
        'tests','artifacts','dist','data','projects','runtime'
    )
    New-Item -ItemType Directory -Force -Path $DestinationRoot | Out-Null

    foreach ($item in Get-ChildItem -LiteralPath $SourceRoot -Force -ErrorAction Stop) {
        if ($topExclude -contains $item.Name) { continue }
        if (Test-LocalCoderReparsePoint $item) {
            Write-Verbose "Skip top-level reparse point: $($item.FullName)"
            continue
        }
        Copy-LocalCoderTreeSafe -Source $item.FullName -Destination (Join-Path $DestinationRoot $item.Name)
    }

    $runtimeSrc = Join-Path $SourceRoot 'runtime'
    $runtimeDst = Join-Path $DestinationRoot 'runtime'
    New-Item -ItemType Directory -Force -Path $runtimeDst | Out-Null
    if ($IncludeOvms -and (Test-Path -LiteralPath $runtimeSrc)) {
        foreach ($name in @('ovms','ovms_2026.4')) {
            $src = Join-Path $runtimeSrc $name
            if (Test-Path -LiteralPath $src) {
                Copy-LocalCoderTreeSafe -Source $src -Destination (Join-Path $runtimeDst $name)
            }
        }
    }

    if ($IncludeModels) {
        $modelsSrc = Join-Path $runtimeSrc 'models'
        if (Test-Path -LiteralPath $modelsSrc) {
            if ($Portable) {
                $modelsDst = Join-Path $DestinationRoot 'data\models'
            } else {
                $modelsDst = Join-Path $DestinationRoot 'models'
            }
            Copy-LocalCoderTreeSafe -Source $modelsSrc -Destination $modelsDst
        }
    }
}
