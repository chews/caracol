#!/bin/bash
# build-deps.sh: build the two Rust libraries that run inside Caracol and put them
# where GN finds them, $CHROMIUM_SRC/third_party/caracol_prebuilt/:
#   librelate_ffi.dylib   relate (RELATE_REPO at RELATE_TAG, deps.conf), C ABI v2
#   libcaracol_llm.dylib  rust/caracol_llm_ffi (rullama engine at RULLAMA_COMMIT)
# Install names are @loader_path/Libraries/<name>; build.sh packages them into the
# framework's Libraries/. cargo runs with 2 jobs, one library at a time.
#
#   scripts/build-deps.sh [--src DIR]
#
# Env: DEPS_DIR (default .deps in this repo) holds the relate clone; cargo's target
# folder is CARGO_TARGET_DIR (default $DEPS_DIR/target).
source "$(dirname "$0")/common.sh"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) CHROMIUM_SRC="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
use_src
DEPS_DIR="${DEPS_DIR:-$REPO/.deps}"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$DEPS_DIR/target}"
export PATH="$HOME/.cargo/bin:$PATH" RUSTUP_AUTO_INSTALL=0
command -v cargo >/dev/null || die "cargo not found. Install Rust stable: https://rustup.rs"
PREBUILT="$SRC/$PREBUILT_DIR"
# The C header of libcaracol_llm comes with the patches; its tests check it.
export CARACOL_LLM_HEADER="$SRC/chrome/services/caracol_llm/caracol_llm.h"
[[ -f "$CARACOL_LLM_HEADER" ]] || die "$CARACOL_LLM_HEADER is missing. Run scripts/apply-patches.sh first."
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

# put_dylib <built dylib>: sets the install name on a copy, then copies it to
# $PREBUILT only when the bytes differ (a new file time costs a relink).
put_dylib() {
  local n t; n="$(basename "$1")"; t="$WORK/$n"
  [[ -f "$1" ]] || die "$1 was not built."
  cp "$1" "$t"; chmod u+w "$t"
  if [[ "$(otool -D "$t" | sed -n 2p)" != "@loader_path/Libraries/$n" ]]; then
    install_name_tool -id "@loader_path/Libraries/$n" "$t"
    codesign --force --sign - "$t" 2>/dev/null   # arm64 needs a signature; sign.sh signs again
  fi
  mkdir -p "$PREBUILT"
  cmp -s "$t" "$PREBUILT/$n" || cp "$t" "$PREBUILT/$n"
  echo "  $PREBUILT/$n"
}

# ------------------------------------------------------------------ relate ---
RELATE_SRC="$DEPS_DIR/relate-$RELATE_TAG"
if [[ ! -d "$RELATE_SRC/.git" ]]; then
  log "Cloning relate $RELATE_TAG"
  mkdir -p "$DEPS_DIR"
  git -c advice.detachedHead=false clone -q --depth 1 --branch "$RELATE_TAG" "$RELATE_REPO" "$RELATE_SRC"
fi
[[ "$(git -C "$RELATE_SRC" rev-parse HEAD)" == "$(git -C "$RELATE_SRC" rev-parse "refs/tags/$RELATE_TAG^{commit}")" ]] ||
  die "$RELATE_SRC is not at $RELATE_TAG."
# relate's pinned toolchain if it is installed, else stable; rustup never downloads.
pin="$(sed -n 's/^channel *= *"\(.*\)"/\1/p' "$RELATE_SRC/rust-toolchain.toml" 2>/dev/null | head -1)"
if [[ -n "$pin" ]] && ls -d "$HOME/.rustup/toolchains/$pin"-* >/dev/null 2>&1; then tc="$pin"; else tc=stable; fi
log "Building librelate_ffi (relate $RELATE_TAG, toolchain $tc, cargo -j 2)"
( cd "$RELATE_SRC" && RUSTUP_TOOLCHAIN=$tc cargo build -p relate-ffi --release --locked -j 2 )
RELATE_LIB="$CARGO_TARGET_DIR/release/librelate_ffi.dylib"
nm -gU "$RELATE_LIB" | grep -q ' _relate_abi_version$' || die "relate_abi_version is not exported by $RELATE_LIB."
put_dylib "$RELATE_LIB"

# Smoke test: ABI version 2, open :memory:, RETURN 1. The program sits next to
# Libraries/, so the @loader_path install name is used too.
mkdir "$WORK/smoke" "$WORK/smoke/Libraries"
cp "$PREBUILT/librelate_ffi.dylib" "$WORK/smoke/Libraries/"
cat > "$WORK/smoke/smoke.c" <<'EOF'
#include <stdint.h>
#include <stdio.h>
#include "relate.h"

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "smoke: FAILED %s (line %d)\n", #c, __LINE__); return 1; } } while (0)

int main(void) {
  CHECK(relate_abi_version() == 2);
  relate_database db = NULL;
  relate_connection conn = NULL;
  relate_query_result r = NULL;
  char *err = NULL;
  CHECK(relate_database_open(":memory:", &db, &err) == RELATE_OK);
  CHECK(relate_connect_namespace(db, NULL, &conn, &err) == RELATE_OK);
  CHECK(relate_conn_set_statement_timeout(conn, 15000, &err) == RELATE_OK);
  relate_params p = relate_params_new();
  CHECK(p != NULL);
  CHECK(relate_query_params(conn, "RETURN 1 AS one", p, &r, &err) == RELATE_OK);
  CHECK(!relate_result_is_error(r));
  CHECK(relate_row_count(r) == 1 && relate_column_count(r) == 1);
  relate_value v = relate_value_at(r, 0, 0);
  int64_t one = 0;
  CHECK(v != NULL && relate_value_kind(v) == RELATE_V_INT);
  CHECK(relate_value_int(v, &one) == RELATE_OK && one == 1);
  relate_destroy_result(r);
  relate_params_free(p);
  relate_disconnect(conn);
  relate_database_close(db);
  printf("relate-ffi smoke OK (abi 2, :memory:, RETURN 1)\n");
  return 0;
}
EOF
cc -Wall -I "$RELATE_SRC/surfaces/relate-ffi/include" -o "$WORK/smoke/smoke" \
  "$WORK/smoke/smoke.c" "$WORK/smoke/Libraries/librelate_ffi.dylib"
"$WORK/smoke/smoke"

# --------------------------------------------------------------- local model ---
log "Building libcaracol_llm (rust/caracol_llm_ffi, cargo -j 2) and its tests"
( cd "$REPO/rust/caracol_llm_ffi" && export RUSTUP_TOOLCHAIN=stable &&
  cargo build --release --locked -j 2 && cargo test --release --locked -j 2 )
put_dylib "$CARGO_TARGET_DIR/release/libcaracol_llm.dylib"
