# Runs every experiment of the A1/A2 gate prototype and rebuilds RESULTS.md.
#
#   .\run_all.ps1              full run (about two hours on the reference host)
#   .\run_all.ps1 -Quick       reduced sizes, a few minutes, to check the setup
#   .\run_all.ps1 -Only e1,e4  selected experiments
#
# The virtual environment is created on first use, outside this folder.
param(
    [switch]$Quick,
    [string[]]$Only = @(),
    [string]$Venv = (Join-Path $env:USERPROFILE "venvs\ev-zt-prototype")
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $Venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment at $Venv"
    python -m venv $Venv
    & $py -m pip install --disable-pip-version-check -r (Join-Path $here "requirements.lock.txt")
}

$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONIOENCODING = "utf-8"

$arguments = @("-m", "experiments.run_all")
if ($Quick) { $arguments += "--quick" }
if ($Only.Count -gt 0) { $arguments += @("--only", ($Only -join ",")) }

Push-Location $here
try {
    & $py @arguments
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
