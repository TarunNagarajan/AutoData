#!/usr/bin/env sh
set -eu
python3 -m pip install -e .
python3 -m autodata.cli init
python3 -m autodata.cli doctor
