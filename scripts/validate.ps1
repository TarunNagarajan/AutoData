$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONPATH = Join-Path $ProjectRoot "src"
python -m compileall -q (Join-Path $ProjectRoot "src") (Join-Path $ProjectRoot "tests")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m unittest discover -s (Join-Path $ProjectRoot "tests") -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m autodata.cli benchmark --output-dir (Join-Path $ProjectRoot "outputs\benchmarks")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
