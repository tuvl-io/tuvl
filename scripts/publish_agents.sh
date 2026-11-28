#!/usr/bin/env bash
# Publish plugins/tuvl and the licence to a checkout of tuvl-io/tuvl-agents. The copy is one-way: anything edited
# only in tuvl-agents is overwritten.
#
#   scripts/publish_agents.sh <checkout>           bring tuvl-agents main up to date (every merge to tuvl main)
#   scripts/publish_agents.sh <checkout> <tag>     push a release tag only; main is left where it is, so releasing an
#                                                  older commit never rolls main back
set -euo pipefail
dest=${1:?usage: scripts/publish_agents.sh <tuvl-agents checkout> [release tag]}
tag=${2:-}
root=$(cd "$(dirname "$0")/.." && pwd)

# rsync --delete from a missing or half-empty source would empty the published repository
[[ -f "$root/plugins/tuvl/plugin.json" ]] || { echo "plugins/tuvl is missing in $root" >&2; exit 1; }
[[ -d "$dest/.git" ]] || { echo "$dest is not a git checkout" >&2; exit 1; }

if [[ -n "$tag" ]] && git -C "$dest" ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null 2>&1; then
  echo "$tag is already on tuvl-agents"
  exit 0
fi

rsync -a --delete --exclude .git --exclude __pycache__ "$root/plugins/tuvl/" "$dest/"
cp "$root/LICENSE" "$dest/LICENSE"
git -C "$dest" add -A

source_commit=$(git -C "$root" rev-parse --short HEAD)
if ! git -C "$dest" diff --cached --quiet; then
  title=${tag:+tuvl ${tag#v}}
  git -C "$dest" commit -q -m "${title:-Sync from tuvl main}" -m "Source: tuvl-io/tuvl@$source_commit"
elif [[ -z "$tag" ]]; then
  echo "tuvl-agents is already up to date"
  exit 0
fi

if [[ -n "$tag" ]]; then
  git -C "$dest" tag "$tag"
  git -C "$dest" push -q origin "refs/tags/$tag"
  echo "tagged tuvl-agents $tag"
else
  git -C "$dest" push -q origin HEAD:main
  echo "tuvl-agents main updated from tuvl-io/tuvl@$source_commit"
fi
