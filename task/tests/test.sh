#!/bin/sh
# Grade the task. /logs/verifier/reward.json is written whatever happens.
logs=/logs/verifier
mkdir -p "$logs"
rm -f "$logs/reward.json" "$logs/report.json" "$logs/report.txt"

python3 -I -B /tests/score.py

if [ ! -s "$logs/reward.json" ]; then
    printf '%s\n' '{"reward": 0, "code_quality": 0, "test_quality": 0, "scope": 0, "style": 0, "blocked": 0, "resolved": 0}' >"$logs/reward.json"
fi
if [ ! -s "$logs/report.txt" ]; then
    echo 'score.py did not run' >"$logs/report.txt"
fi
