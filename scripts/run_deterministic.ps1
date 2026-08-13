$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONPATH = Join-Path $ProjectRoot "src"
python -m autodata.cli run --mode deterministic --policy local_replay_v1 --rounds 4 --candidates 8 --output-dir (Join-Path $ProjectRoot "outputs\runs")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
