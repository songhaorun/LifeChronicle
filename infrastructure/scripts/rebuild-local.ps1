param([Parameter(Mandatory)][string]$Name)
$ErrorActionPreference = 'Stop'
Push-Location "$PSScriptRoot/../.."
try {
    python infrastructure/scripts/foundation.py rebuild $Name
    if ($LASTEXITCODE -ne 0) { throw 'R1-01 rebuild failed' }
} finally {
    Pop-Location
}
