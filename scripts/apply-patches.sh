#!/bin/bash
# apply-patches.sh: make branch `caracol` = the tag in chromium.version plus
# patches/*.patch (git am --3way). Does nothing when the branch already has
# exactly the tree the patches make.
#
#   scripts/apply-patches.sh [--src DIR]
#
# A `caracol` branch with other commits is kept as `caracol-old`, then reset.
# build.sh writes MAC_BUNDLE_ID/MAC_TEAM_ID into chrome/app/theme/chromium/BRANDING;
# that edit is undone before git am. Any other uncommitted change stops the script.
source "$(dirname "$0")/common.sh"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) CHROMIUM_SRC="$2"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
use_src
g() { git -C "$SRC" "$@"; }
BRANDING=chrome/app/theme/chromium/BRANDING

g rev-parse -q --verify "refs/tags/$TAG^{commit}" >/dev/null ||
  die "Tag $TAG is not in $SRC. Run scripts/fetch-chromium.sh."
PATCHES=("$REPO"/patches/*.patch)
[[ -f "${PATCHES[0]}" ]] || die "No patches in $REPO/patches."

# The tree the patches make, built in a temporary index (the work tree is not
# touched). Same subjects with new content must not count as applied.
tmp_index="$(mktemp)"; trap 'rm -f "$tmp_index"' EXIT
patched_tree() {
  GIT_INDEX_FILE="$tmp_index" g read-tree "$TAG^{tree}" || return 1
  for p in "${PATCHES[@]}"; do
    GIT_INDEX_FILE="$tmp_index" g apply --cached "$p" 2>/dev/null || return 1
  done
  GIT_INDEX_FILE="$tmp_index" g write-tree
}
want="$(patched_tree || true)"
if [[ -n "$want" && "$(g branch --show-current)" == caracol &&
      "$(g rev-parse "HEAD^{tree}")" == "$want" ]]; then
  echo "Branch caracol already has the ${#PATCHES[@]} patches."
  exit 0
fi

g checkout -q -- "$BRANDING"
dirty="$(g status --porcelain --untracked-files=no --ignore-submodules=all)"
[[ -z "$dirty" ]] || die "Uncommitted changes in $SRC:
$dirty
Commit, stash or undo them first."

if g rev-parse -q --verify refs/heads/caracol >/dev/null &&
   [[ "$(g rev-parse caracol)" != "$(g rev-parse "$TAG^{commit}")" ]]; then
  g branch -f caracol-old caracol
  echo "The old branch caracol is kept as caracol-old."
fi
log "Branch caracol at $TAG, then git am ${#PATCHES[@]} patches"
g checkout -q -B caracol "refs/tags/$TAG"
# git am needs a committer; a build machine can have none configured.
id=()
[[ -n "$(g config user.email || true)" ]] || id=(-c user.name=Caracol -c user.email=caracol@localhost)
if ! g ${id[@]+"${id[@]}"} am --3way "${PATCHES[@]}"; then
  cat >&2 <<EOF

A patch does not apply. In $SRC:
  git status                      # see the conflicts
  (fix the files) && git add <files> && git am --continue
  git am --abort                  # or give up; branch caracol stays at the last good patch
After the fix, run scripts/export-patches.sh to write the new patches/.
EOF
  exit 1
fi
log "Branch caracol: $(g log --oneline "$TAG..HEAD" | wc -l | tr -d ' ') commits on $TAG"
