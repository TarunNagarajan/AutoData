#!/usr/bin/env sh
set -eu
python3 -m autodata.cli run --mode deterministic --policy local_replay_v1 --rounds 4 --candidates 8
