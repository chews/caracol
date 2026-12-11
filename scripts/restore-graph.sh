#!/bin/bash
# restore-graph.sh: put the sample memory graph (graph/*.part-*) back together.
#
#   scripts/restore-graph.sh [DEST]
#
# DEST is the folder the store goes into (default: graph/store). The result is a
# relate directory store, DEST/graph. To use it in Caracol, restore it into a
# profile while Caracol is closed:
#   scripts/restore-graph.sh "<user data dir>/Default/Caracol/memory"
# Needs zstd (brew install zstd). Does not overwrite an existing store.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-$REPO/graph/store}"
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

command -v zstd >/dev/null || die "zstd is not installed (brew install zstd)."
[[ ! -e "$DEST/graph" ]] || die "$DEST/graph exists already. Move it away first."
cd "$REPO/graph"
ls caracol-history-graph.tar.zst.part-* >/dev/null 2>&1 || die "No graph parts in $REPO/graph."
# The part lines of SHA256SUMS; the last line is the checksum of the joined file.
grep 'part-' SHA256SUMS | shasum -a 256 -c --quiet - || die "A part does not match SHA256SUMS."
want="$(grep -v 'part-' SHA256SUMS | awk '{print $1}')"
have="$(cat caracol-history-graph.tar.zst.part-* | shasum -a 256 | awk '{print $1}')"
[[ "$want" == "$have" ]] || die "The joined archive does not match SHA256SUMS."

mkdir -p "$DEST"
cat caracol-history-graph.tar.zst.part-* | zstd -d -q | tar -x -C "$DEST"
echo "Restored: $DEST/graph"
if command -v relate >/dev/null; then
  relate query --read-only=live --database "$DEST/graph" \
    'MATCH (p:Page) WITH count(p) AS pages MATCH (c:Chunk) RETURN pages, count(c) AS chunks'
else
  echo "Install relate (https://github.com/relatedb/relate) to query it."
fi
