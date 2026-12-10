#!/bin/bash
# rebase.sh NEW_TAG: move the patches to another Chromium version.
#
#   scripts/rebase.sh 160.0.1234.56 [--src DIR]
#
# Checks out NEW_TAG, runs gclient sync, makes branch caracol = NEW_TAG and runs
# git am --3way patches/*.patch. On success it writes NEW_TAG to chromium.version
# and exports the rebased patches (scripts/export-patches.sh). On a conflict it
# stops and tells you what to do. The old branch is kept as caracol-<old tag>.
source "$(dirname "$0")/common.sh"
NEW_TAG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) CHROMIUM_SRC="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) die "Unknown option: $1" ;;
    *) NEW_TAG="$1"; shift ;;
  esac
done
[[ "$NEW_TAG" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: rebase.sh NEW_TAG (for example 160.0.1234.56)"
use_src
g() { git -C "$SRC" "$@"; }

g checkout -q -- chrome/app/theme/chromium/BRANDING   # build.sh writes it again
dirty="$(g status --porcelain --untracked-files=no --ignore-submodules=all)"
[[ -z "$dirty" ]] || die "Uncommitted changes in $SRC:
$dirty"
if g rev-parse -q --verify refs/heads/caracol >/dev/null; then
  g branch -f "caracol-$TAG" caracol
  echo "The old branch caracol is kept as caracol-$TAG."
fi

log "Checking out $NEW_TAG"
g fetch origin "+refs/tags/$NEW_TAG:refs/tags/$NEW_TAG"
g checkout -q -B caracol "refs/tags/$NEW_TAG"
log "gclient sync"
( cd "$(dirname "$SRC")" && gclient sync -D --with_branch_heads --with_tags )

log "git am --3way patches/*.patch"
id=()
[[ -n "$(g config user.email || true)" ]] || id=(-c user.name=Caracol -c user.email=caracol@localhost)
if ! g ${id[@]+"${id[@]}"} am --3way "$REPO"/patches/*.patch; then
  cat >&2 <<EOF

A patch does not apply to $NEW_TAG. In $SRC:
  git status                                   # the files with conflicts
  (fix them) && git add <files> && git am --continue
Repeat until git am is done, then in $REPO:
  echo $NEW_TAG > chromium.version
  scripts/export-patches.sh                    # writes the rebased patches/
  scripts/build.sh                             # build and test
To give up: git am --abort && git checkout caracol-$TAG
EOF
  exit 1
fi
echo "$NEW_TAG" > "$REPO/chromium.version"
"$REPO/scripts/export-patches.sh" --src "$SRC"
log "Rebased onto $NEW_TAG. Next: scripts/build.sh, then commit chromium.version and patches/."
