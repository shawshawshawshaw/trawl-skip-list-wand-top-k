#!/bin/bash
# Reference solution. `files/` holds the changed files, `fix.patch` shows the same change as a diff.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
cp -R "$here/files/." /app/
