#!/bin/bash
# Smoke test for caracol_tabfs built with BACKEND=macfuse (macFUSE, FSKit backend).
#
# ONE mount against test/fake_peer.py; ls, cat, stat, one write, unmount. Nothing else.
# Every step runs under a 15 s timeout and is announced in a journal file with an fsync BEFORE it
# runs, so after a freeze or reset the last line says what was running.
#
# It does NOT run unless CARACOL_SMOKE_GO=1 is set. Run it once, only when the lead says so and
# nothing else runs on the Mac:
#     make -C helpers/tabfs BACKEND=macfuse OUT=caracol_tabfs_macfuse
#     CARACOL_SMOKE_GO=1 helpers/tabfs/test/smoke_macfuse.sh
#
# First failure or timeout: the script stops at once. It does not retry, does not unmount, does
# not kill anything (a helper that is killed with a busy mount can leave a dead mount). It prints
# what hung and how to end the helper by hand. Exit 0 only when every step passed.
set -u
cd "$(dirname "$0")/.."
HELPER="$PWD/caracol_tabfs_macfuse"
BASE="$HOME/caracol-smoke"          # new folder; nothing here is shared with other tests
RUN="$BASE/run.$(date +%Y%m%d-%H%M%S)"
JOURNAL="$BASE/journal.log"
MNT="$RUN/mnt"
STATE="$RUN/state"
PEER=""

if [ "${CARACOL_SMOKE_GO:-}" != 1 ]; then
  echo "refusing: set CARACOL_SMOKE_GO=1 (only on the lead's word, with nothing else running)"
  exit 64
fi
mkdir -p "$BASE" "$RUN" "$STATE" || exit 1
RUN="$(cd "$RUN" && pwd -P)"; MNT="$RUN/mnt"; STATE="$RUN/state"

# journal <text>: append one line and force it to the disk (F_FULLFSYNC) before returning.
journal() {
  python3 - "$JOURNAL" "$(date '+%H:%M:%S') $*" <<'E'
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
os.write(fd, (sys.argv[2] + "\n").encode())
try:
    fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
except OSError:
    os.fsync(fd)
os.close(fd)
E
}

STEP=0
stop_here() {   # stop_here <what> : no cleanup on purpose
  journal "STOP at step $STEP: $1"
  echo "STOP at step $STEP: $1"
  echo "Left as it is. Peer pid: ${PEER:-none}; state: $STATE; peer log: $RUN/peer.log"
  echo "To end the helper by hand (it unmounts itself): kill -USR1 ${PEER:-<peer pid>}"
  echo "Then check: /sbin/mount | grep '$MNT'   (never ls or stat the mount point while it hangs)"
  exit 1
}

# step <name> <command...>: journal, run under a 15 s alarm, stop at the first failure.
step() {
  local name="$1"; shift
  STEP=$((STEP + 1))
  journal "STEP $STEP begin: $name"
  if perl -e 'alarm 15; exec @ARGV' "$@"; then
    journal "STEP $STEP ok: $name"
    echo "PASS $STEP $name"
  else
    stop_here "$name failed or timed out (rc=$?)"
  fi
}

is_mounted() { /sbin/mount | grep -q " on $MNT "; }

journal "=== smoke run $RUN (helper $HELPER)"
[ -x "$HELPER" ] || stop_here "no $HELPER: build it with BACKEND=macfuse OUT=caracol_tabfs_macfuse"
step "macOS and macFUSE present" bash -c 'sw_vers -productVersion; [ -f /usr/local/lib/libfuse.2.dylib ] && [ -d /Library/Filesystems/macfuse.fs ]'
step "no macFUSE kernel extension is loaded" bash -c '! kextstat 2>/dev/null | grep -qi fuse'
step "helper links macFUSE, not FUSE-T" bash -c 'otool -L "$0" | grep -q "libfuse.2.dylib" && ! otool -L "$0" | grep -q -E "libfuse-t|libfuse3"' "$HELPER"
journal "FSKit modules registered: $(/usr/bin/pluginkit -m -A -D -i io.macfuse.app.fsmodule.macfuse-local 2>&1 | head -2 | tr '\n' ' ')"
journal "existing fuse mounts: $(/sbin/mount | grep -c -i -E 'fuse|macfuse')"

# The mount. Start the peer (it starts the helper) in the background; wait for the "mounted" notice.
STEP=$((STEP + 1))
journal "STEP $STEP begin: mount (peer + helper)"
python3 test/fake_peer.py "$HELPER" "$MNT" "$STATE" 2>"$RUN/peer.log" &
PEER=$!
for _ in $(seq 1 150); do   # 15 s; the first mount may show a macOS dialog, see MACFUSE-NOTES.md
  [ -f "$STATE/mounted" ] && is_mounted && break
  kill -0 "$PEER" 2>/dev/null || break
  sleep 0.1
done
if [ -f "$STATE/mounted" ] && is_mounted; then
  journal "STEP $STEP ok: mounted: $(/sbin/mount | grep " on $MNT " | cut -c1-200)"
  echo "PASS $STEP mounted"
else
  echo "--- peer log:"; cat "$RUN/peer.log"
  stop_here "mount did not appear in 15 s (helper alive: $(kill -0 "$PEER" 2>/dev/null && echo yes || echo no))"
fi

export MNT STATE
step "ls /"           bash -c '[ "$(ls "$MNT" | sort | tr "\n" " ")" = "append.txt big.bin clock.txt denied.txt dir hello.txt notes.txt " ]'
step "cat hello.txt"  bash -c '[ "$(cat "$MNT/hello.txt")" = "hello from the fake browser" ]'
step "stat hello.txt" bash -c '[ "$(stat -f %z "$MNT/hello.txt")" = 28 ] && [ "$(stat -f %HT "$MNT/dir")" = Directory ]'
step "write notes.txt, read back" bash -c 'echo "written via macfuse" > "$MNT/notes.txt" && [ "$(cat "$MNT/notes.txt")" = "written via macfuse" ]'

# Unmount: ask the helper to stop (it unmounts itself with unmount(2), then exits).
STEP=$((STEP + 1))
journal "STEP $STEP begin: stop helper (close its stdin) and wait for the unmount"
kill -USR1 "$PEER"
for _ in $(seq 1 300); do   # 30 s
  kill -0 "$PEER" 2>/dev/null || break
  sleep 0.1
done
if kill -0 "$PEER" 2>/dev/null; then
  echo "--- peer log:"; cat "$RUN/peer.log"
  stop_here "helper still running 30 s after stdin closed (mount present: $(is_mounted && echo yes || echo no))"
fi
wait "$PEER"; RC=$?
PEER=""
if [ "$RC" = 0 ] && ! is_mounted; then
  journal "STEP $STEP ok: helper exited 0, mount gone"
  echo "PASS $STEP unmount: helper exit 0, mount gone"
else
  echo "--- peer log:"; cat "$RUN/peer.log"
  stop_here "helper exit $RC, mount present: $(is_mounted && echo yes || echo no)"
fi

journal "=== smoke run passed"
echo "--- helper/peer stderr:"; cat "$RUN/peer.log"
echo "smoke test passed ($STEP steps). Journal: $JOURNAL"
rm -rf "$RUN"
exit 0
