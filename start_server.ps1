param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8001
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $bankPassword = Read-Host 'Existing BANK_PRODUCT_ELIGIBILITY password' -AsSecureString
    $env:IAT_BANK_PASSWORD = [pscredential]::new('BANK_PRODUCT_ELIGIBILITY', $bankPassword).GetNetworkCredential().Password
    $bankPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'

    & $bankPython -m database
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }

    Write-Host "Open http://127.0.0.1:$Port/ui/ after Uvicorn starts."
    & $bankPython -m uvicorn service_pipeline.app:app --host 127.0.0.1 --port $Port
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
