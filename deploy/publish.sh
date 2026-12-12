#!/usr/bin/env bash
# One autonomous cycle: scan, then commit + push the decision log and the
# regenerated dashboard. The commit history is the public run history.
set -euo pipefail
cd "$(dirname "$0")/.."

# Local machine env (e.g. egress proxy settings), kept outside the repo.
[ -f "$HOME/.poolscout-env" ] && . "$HOME/.poolscout-env"

export POOLSCOUT_KEY_FILE="${POOLSCOUT_KEY_FILE:-/home/hatch/.coingecko/credentials}"
python3 poolscout.py scan

git add data docs
if git diff --cached --quiet; then
  echo "no changes to publish"
  exit 0
fi
git -c user.name="ava-works" -c user.email="ava0@muse.ai" \
  commit -q -m "scan $(date -u +%Y-%m-%dT%H:%MZ): decision log + dashboard"
git push -q origin main || { sleep 10; git push -q origin main; }
echo "published $(date -u +%Y-%m-%dT%H:%M:%SZ)"
