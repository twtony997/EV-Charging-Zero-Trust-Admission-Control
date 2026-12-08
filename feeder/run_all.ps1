# Re-run the whole feeder study: profiles -> scenarios -> tables and figures.
# Usage (PowerShell, from this folder):   .\run_all.ps1            full run
#                                         .\run_all.ps1 -Seeds 2   quick check
param(
    [string]$Venv = (Join-Path $env:USERPROFILE "venvs\ev-zt-feeder"),
    [int]$Seeds = 0
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv $Venv
    & $py -m pip install --disable-pip-version-check -r requirements.txt
}
if (-not (Test-Path "data\profiles_days.csv")) { & $py -m gridstudy.extract_profiles }
if ($Seeds -gt 0) { & $py -m gridstudy.run_all --seeds $Seeds } else { & $py -m gridstudy.run_all }
if ($LASTEXITCODE -ne 0) { throw "run_all failed" }
& $py -m gridstudy.report
