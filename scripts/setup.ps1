$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
python -m pip install -e $ProjectRoot
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m autodata.cli init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m autodata.cli doctor
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
