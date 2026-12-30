#!/bin/bash
# Grade a saved trial again: apply its final.diff to the shipped project and run test.sh offline.
# usage: harness/rescore.sh TASK_DIR TRIAL_DIR   (needs docker and patch; build the image first:
#        docker build -t trawl-task TASK_DIR/environment)
set -euo pipefail
task=$(cd "$1" && pwd); trial=$(cd "$2" && pwd); tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp -R "$task/environment/app" "$tmp/app"; mkdir "$tmp/logs"
# An empty diff is a trial that changed nothing; patch would reject it.
if [ -s "$trial/agent/final.diff" ]; then
  patch -s -f -E -p2 -d "$tmp/app" < "$trial/agent/final.diff"
fi
docker run --rm --network none --cpus 2 --memory 2g -v "$tmp/app:/app" -v "$task/tests:/tests:ro" \
  -v "$tmp/logs:/logs/verifier" trawl-task sh /tests/test.sh > /dev/null
cat "$tmp/logs/reward.json"
[ -z "${REPORT:-}" ] || cp "$tmp/logs/report.txt" "$REPORT"
