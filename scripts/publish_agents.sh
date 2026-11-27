#!/usr/bin/env bash
# Fill a checkout of tuvl-io/tuvl-agents with plugins/tuvl and the licence. The destination's own .git is kept.
set -euo pipefail
dest=${1:?usage: scripts/publish_agents.sh <tuvl-agents checkout>}
root=$(cd "$(dirname "$0")/.." && pwd)
rsync -a --delete --exclude .git --exclude __pycache__ "$root/plugins/tuvl/" "$dest/"
cp "$root/LICENSE" "$dest/LICENSE"
