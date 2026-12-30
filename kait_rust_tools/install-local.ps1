$ErrorActionPreference = 'Stop'

$workspaceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $workspaceRoot
try {
    cargo install --path crates/validate-cli --force
    $cargoBin = Join-Path $env:USERPROFILE '.cargo\bin'
    $binary = Join-Path $cargoBin 'kait-validate.exe'
    Write-Host "Installed kait-validate to: $binary"
    if (Test-Path $binary) {
        Write-Host "Smoke test example:"
        Write-Host "  kait-validate < input.json"
    }
}
finally {
    Pop-Location
}
