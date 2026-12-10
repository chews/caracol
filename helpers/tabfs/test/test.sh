#!/bin/bash
# Mount test for caracol_tabfs against the fake browser peer (test/fake_peer.py).
# Two rounds, each in a fresh temporary folder:
#   stdin  - run the file checks, close the helper's stdin; the mount must go and the helper exit 0
#   sigterm - mount, send SIGTERM; the mount must go and the helper exit 0
# Always cleans up. Needs FUSE-T. Never leaves a mount behind on success.
set -u
cd "$(dirname "$0")/.."
HELPER="$PWD/caracol_tabfs"
PASS=0
FAIL=0
PEER=""
TMP=""
MNT=""

ok() { echo "PASS $1"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $1"; FAIL=$((FAIL + 1)); }
# Each check gets 10 s, so a wedged mount fails the test instead of hanging it.
check() { local name="$1"; shift; if perl -e 'alarm shift; exec @ARGV' 10 "$@"; then ok "$name"; else bad "$name"; fi; }
is_mounted() { /sbin/mount | grep -q " on $MNT "; }

cleanup() {
  if [ -n "$PEER" ]; then kill -USR1 "$PEER" 2>/dev/null; wait "$PEER" 2>/dev/null; fi
  [ -n "$TMP" ] || return 0
  if is_mounted; then
    echo "WARNING: $MNT is still mounted; not deleting $TMP"
    perl -e 'alarm 10; exec @ARGV' /sbin/umount "$MNT" 2>/dev/null
  fi
  is_mounted || rm -rf "$TMP"
}
trap cleanup EXIT

# start_peer <state-dir-name>: fresh temp folder, helper mounted through the fake peer.
start_peer() {
  TMP="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/caracol_tabfs_test.XXXXXX")" && pwd -P)"
  MNT="$TMP/mnt"
  STATE="$TMP/state"
  mkdir -p "$STATE"
  export MNT STATE
  python3 test/fake_peer.py "$HELPER" "$MNT" "$STATE" 2>"$TMP/peer.log" &
  PEER=$!
  for _ in $(seq 1 100); do
    [ -f "$STATE/mounted" ] && is_mounted && break
    sleep 0.1
  done
  if ! is_mounted; then
    echo "FAIL mount did not appear within 10 s"
    echo "--- helper/peer stderr:"; cat "$TMP/peer.log"
    exit 1
  fi
  ok "mounted (notice received: $(cat "$STATE/mounted"))"
}

# finish_peer <signal> <label>: end the helper, then check exit code and that the mount is gone.
finish_peer() {
  kill "-$1" "$PEER"
  wait "$PEER"
  local rc=$?
  PEER=""
  check "helper exited 0 after $2 (peer saw $(cat "$STATE/helper.exit" 2>/dev/null))" [ "$rc" = "0" ]
  check "mount gone after $2" bash -c "! /sbin/mount | grep -q ' on $MNT '"
  echo "--- helper/peer stderr:"; cat "$TMP/peer.log"
  is_mounted || { rm -rf "$TMP"; TMP=""; }
}

echo "=== round 1: files, then stdin closed"
start_peer
check "ls /" bash -c '[ "$(ls "$MNT" | sort | tr "\n" " ")" = "append.txt big.bin clock.txt denied.txt dir hello.txt notes.txt " ]'
check "cat hello.txt" bash -c '[ "$(cat "$MNT/hello.txt")" = "hello from the fake browser" ]'
check "stat size hello.txt" bash -c '[ "$(stat -f %z "$MNT/hello.txt")" = 28 ]'
check "stat type dir" bash -c '[ "$(stat -f %HT "$MNT/dir")" = Directory ]'
check "stat type symlink" bash -c '[ "$(stat -f %HT "$MNT/dir/link")" = "Symbolic Link" ]'
check "readlink dir/link" bash -c '[ "$(readlink "$MNT/dir/link")" = ../hello.txt ]'
check "cat through symlink" bash -c '[ "$(cat "$MNT/dir/link")" = "hello from the fake browser" ]'
check "name with space" bash -c '[ "$(cat "$MNT/dir/name with space")" = x ]'
check "stat size big.bin" bash -c '[ "$(stat -f %z "$MNT/big.bin")" = 2097275 ]'
check "cat big.bin (2 MiB, chunked) equals expected" bash -c 'cmp -s "$MNT/big.bin" "$STATE/big.expected"'
check "md5 of big.bin" bash -c '[ "$(/sbin/md5 -q "$MNT/big.bin")" = "$(/sbin/md5 -q "$STATE/big.expected")" ]'
check "read by offset (dd skip 1 MiB, 4096 bytes)" bash -c '[ "$(dd if="$MNT/big.bin" bs=4096 skip=256 count=1 2>/dev/null | /sbin/md5 -q)" = "$(dd if="$STATE/big.expected" bs=4096 skip=256 count=1 2>/dev/null | /sbin/md5 -q)" ]'
check "dd 1 MiB block read of big.bin" bash -c 'dd if="$MNT/big.bin" bs=1048576 2>/dev/null | cmp -s - "$STATE/big.expected"'
check "missing file is ENOENT" bash -c '! cat "$MNT/nope" 2>/dev/null'
check "error path: open denied.txt fails (EACCES)" bash -c 'out=$(cat "$MNT/denied.txt" 2>&1); [ $? -ne 0 ] && echo "$out" | grep -qi "permission denied"'
check "write notes.txt" bash -c 'echo "written via mount" > "$MNT/notes.txt"'
check "read back notes.txt" bash -c '[ "$(cat "$MNT/notes.txt")" = "written via mount" ]'
check "write to read-only file fails" bash -c '! (echo x > "$MNT/hello.txt") 2>/dev/null'
check "touch existing file (utimens answered locally)" touch "$MNT/notes.txt"
# create (FUSE-T has no mknod+open fallback), flush, ftruncate-free shell writes.
head -c 102400 /dev/urandom > "$STATE/rand.src"
check "touch new.txt (create)" bash -c 'touch "$MNT/new.txt" && ls "$MNT" | grep -qx new.txt'
check "echo x > new2.txt, then cat == x" bash -c 'echo x > "$MNT/new2.txt" && [ "$(cat "$MNT/new2.txt")" = x ] && ls "$MNT" | grep -qx new2.txt'
check "cp hello.txt copy.txt" bash -c 'cp "$MNT/hello.txt" "$MNT/copy.txt" && cmp -s "$MNT/hello.txt" "$MNT/copy.txt" && ls "$MNT" | grep -qx copy.txt'
check "100 KiB write to big.w, size and content" bash -c 'head -c 102400 "$STATE/rand.src" > "$MNT/big.w" && [ "$(stat -f %z "$MNT/big.w")" = 102400 ] && cmp -s "$MNT/big.w" "$STATE/rand.src" && ls "$MNT" | grep -qx big.w'
echo "--- request sequence for /big.w (op path fh):"
grep ' /big.w ' "$STATE/requests.log"
check "big.w: writes, then flush, then release" bash -c 'grep " /big.w " "$STATE/requests.log" | awk "\$1==\"write\"{w=NR} \$1==\"flush\"{f=NR} \$1==\"release\"{r=NR} END{exit !(w && f>w && r>f)}"'
check "every close sends flush (new2.txt)" bash -c 'grep -q "^flush /new2.txt" "$STATE/requests.log"'

# D3: times move when content can have changed (helper-side after a write; browser-side
# through st_mtime_ms for /clock.txt).
check "mtime changes after a write through the mount" bash -c 'echo a > "$MNT/notes.txt"; m1=$(stat -f %Fm "$MNT/notes.txt"); sleep 1.2; echo b >> "$MNT/notes.txt"; sleep 1.2; m2=$(stat -f %Fm "$MNT/notes.txt"); echo "m1=$m1 m2=$m2"; [ "$m1" != "$m2" ]'
check "mtime follows the browser's st_mtime_ms (clock.txt)" bash -c 'm1=$(stat -f %Fm "$MNT/clock.txt"); sleep 2.5; m2=$(stat -f %Fm "$MNT/clock.txt"); echo "m1=$m1 m2=$m2"; [ "$m1" != "$m2" ]'
check "ctime changes after a write too" bash -c 'c1=$(stat -f %Fc "$MNT/notes.txt"); sleep 1.2; echo c >> "$MNT/notes.txt"; sleep 1.2; c2=$(stat -f %Fc "$MNT/notes.txt"); [ "$c1" != "$c2" ]'

# verify's D3 test: the browser stores the text + "\n" (fake peer, /append.txt). After
# `printf abc >`, a reader must see "abc\n" (4 bytes) within 2 s, not the 3 bytes written.
check "browser-changed content is seen within 2 s (printf abc > f; od -c of cat is abc\\n)" bash -c '
  printf abc > "$MNT/append.txt" || exit 1
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    out=$(cat "$MNT/append.txt" | od -An -c | tr -d " ")
    sz=$(stat -f %z "$MNT/append.txt")
    if [ "$out" = "abc\\n" ] && [ "$sz" = 4 ]; then exit 0; fi
    sleep 0.2
  done
  echo "stale: od=[$out] size=[$sz]"; exit 1'

# FUSE-T's noattrcache has a typo (noacc) and drops attrcache-timeout; the helper uses attrcache-timeout=1 (actimeo=1).
check "client attribute cache is short (nfsstat acregmax<=1)" bash -c 'nfsstat -m "$MNT" 2>/dev/null | grep -o "acregmax=[0-9]*" | grep -q -x -E "acregmax=[01]"'
check "size of a changing file is fresh within 3 s; cat is not cut at a stale size" bash -c 's1=$(stat -f %z "$MNT/clock.txt"); sleep 3; s2=$(stat -f %z "$MNT/clock.txt"); c=$(cat "$MNT/clock.txt" | wc -c | tr -d " "); [ "$s2" -ge $((s1 + 2)) ] && [ "$c" -ge "$s2" ]'
# W6: a second helper on a live mount point must refuse (exit 3) and leave the mount alone.
check "second helper on the same mount point exits 3" bash -c '"$0" "$MNT" </dev/null 2>/dev/null; [ $? = 3 ]' "$HELPER"
check "first mount still works after the refusal" bash -c '[ "$(cat "$MNT/hello.txt")" = "hello from the fake browser" ]'
finish_peer USR1 "stdin closed"

echo "=== round 2: SIGTERM"
start_peer
check "cat hello.txt" bash -c '[ "$(cat "$MNT/hello.txt")" = "hello from the fake browser" ]'
finish_peer USR2 "SIGTERM"

echo "=== round 3: busy mount (a shell has its cwd inside), stdin closed"
start_peer
HP=$(cat "$STATE/helper.pid")
( cd "$MNT" && sleep 7 ) &
SHELLPID=$!
sleep 1
kill -USR1 "$PEER"   # the peer closes the helper's stdin
sleep 3
check "helper still alive while the mount is busy" kill -0 "$HP"
check "mount still present while busy" bash -c "/sbin/mount | grep -q ' on $MNT '"
wait "$SHELLPID"     # the shell leaves the mount
wait "$PEER"
rc=$?
PEER=""
check "helper exited 0 after the shell left (peer saw $(cat "$STATE/helper.exit" 2>/dev/null))" [ "$rc" = "0" ]
check "mount gone after the shell left" bash -c "! /sbin/mount | grep -q ' on $MNT '"
echo "--- helper/peer stderr:"; cat "$TMP/peer.log"
is_mounted || { rm -rf "$TMP"; TMP=""; }

echo "passed $PASS, failed $FAIL"
[ "$FAIL" = 0 ]
