#!/usr/bin/env sh
set -eu
PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export PYTHONPATH="$PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
python3 -m compileall -q "$PROJECT_ROOT/src" "$PROJECT_ROOT/tests"
python3 -m unittest discover -s "$PROJECT_ROOT/tests" -v
python3 -m autodata.cli benchmark --output-dir "$PROJECT_ROOT/outputs/benchmarks"
