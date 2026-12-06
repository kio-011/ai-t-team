param([int]$Port = 8000)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$nemoPython = Join-Path (Get-Location) '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $nemoPython)) {
    $nemoPython = Join-Path (Get-Location) '.tools/python/python.exe'
}
if (-not (Test-Path -LiteralPath $nemoPython)) {
    throw 'Create a Python 3.12+ virtual environment and run: python -m pip install -e ".[test]"'
}
if (Test-Path -LiteralPath '.env') {
    foreach ($nemoLine in Get-Content -LiteralPath '.env') {
        if ($nemoLine -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim().Trim('"').Trim("'"), 'Process')
        }
    }
}
if (-not $env:NEMO_DEV_MODE) { $env:NEMO_DEV_MODE = 'true' }
if (-not $env:NEMO_SECURE_COOKIE) { $env:NEMO_SECURE_COOKIE = 'false' }
if (-not $env:NEMO_PUBLIC_URL) { $env:NEMO_PUBLIC_URL = "http://127.0.0.1:$Port" }
& $nemoPython -m uvicorn api.main:create_app --factory --host 127.0.0.1 --port $Port --log-level info --no-access-log
exit $LASTEXITCODE
