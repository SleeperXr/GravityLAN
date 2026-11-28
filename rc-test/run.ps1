<#
.SYNOPSIS
  Run the release checklist against a GravityLAN image in a Docker lab (Docker Desktop on Windows).

.EXAMPLE
  .\rc-test\run.ps1 0.8.1-rc.1
  Tests sleeperxr/gravitylan:0.8.1-rc.1 against the release before it and writes rc-test\out\latest-0.8.1-rc.1.md.

.EXAMPLE
  .\rc-test\run.ps1 0.8.1-rc.1 -Interactive
  Afterwards asks for the checks that need you (y/n/s) and adds the answers to the report.

.EXAMPLE
  .\rc-test\run.ps1 local
  Builds the checkout and tests that image.

.EXAMPLE
  .\rc-test\run.ps1 0.8.1-rc.1 -RealData D:\copy-of-gravitylan-data
  Also starts a COPY of a real data directory with the new image (isolated, removed afterwards).
#>
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Version,
    [string]$OldImage,
    [string]$RealData,
    [switch]$Interactive,
    [switch]$NoBrowser,
    [switch]$Keep,
    [switch]$Rebuild
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = Split-Path $here -Parent

if ($Version -eq 'local') {
    $image = 'gravitylan:rc-local'
    docker build -t $image $repo
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} elseif ($Version -match '[/:]') {
    $image = $Version
} else {
    $image = "sleeperxr/gravitylan:$($Version.TrimStart('v'))"
}

$runArgs = @('compose', '-p', 'glrc-runner', '-f', (Join-Path $here 'runner.yml'), 'run', '--rm')
if (-not $Interactive) { $runArgs += '-T' }
$rcArgs = @('--image', $image)
if ($RealData) {
    $src = (Resolve-Path $RealData).Path
    $runArgs += @('-v', "${src}:/realdata:ro")
    $rcArgs += @('--real-data', '/realdata')
}
if ($OldImage) { $rcArgs += @('--old-image', $OldImage) }
if ($Interactive) { $rcArgs += '--interactive' }
if ($NoBrowser) { $rcArgs += '--no-browser' }
if ($Keep) { $rcArgs += '--keep' }
if ($Rebuild) { $rcArgs += '--rebuild' }

New-Item -ItemType Directory -Force (Join-Path $here 'out') | Out-Null
if (Get-Command git -ErrorAction SilentlyContinue) {
    # The runner cannot read the tags of a worktree from inside its container: hand them over as a list
    git -C $repo fetch --quiet --tags 2>$null
    git -C $repo show-ref --tags -d | Set-Content -Encoding utf8 (Join-Path $here 'out\tags.txt')
}
docker compose -p glrc-runner -f (Join-Path $here 'runner.yml') build -q runner
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& docker @runArgs runner @rcArgs
exit $LASTEXITCODE
