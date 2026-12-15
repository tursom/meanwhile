$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Missing $python. See README.md for Windows setup."
}

Push-Location -LiteralPath (Join-Path $PSScriptRoot '..')
try {
    & $python -X utf8 -B -m story_server
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
