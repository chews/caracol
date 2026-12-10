#!/bin/bash
# Runs every live acceptance check, one after the other, and prints a table.
#   ./run_all.sh                  checks 01-05 and 12 on the newest dist/*.app
#   ./run_all.sh 01 03            only these
#   CARACOL_APP=/path/App.app ./run_all.sh
# 06, 07, 09, 10, 11 mount FUSE-T: not run on this Mac (docs/MANUAL.md, "The FUSE warning", stop
# rule; the 'relate' step of 10 is obsolete from train 6: relate runs in-process).
# 12 (File Provider over XPC) mounts nothing; it SKIPs if another Caracol runs.
# It runs under ./materialize (built from materialize.c if missing): a File Provider
# folder answers EDEADLK to a process without dataless-file materialization.
# Exit code: 0 if no check failed.
cd "$(dirname "$0")" || exit 2
names=("$@")
[[ ${#names[@]} -eq 0 ]] && names=(01 02 03 04 05 12)
mkdir -p results
[[ -x materialize ]] || cc -O2 -o materialize materialize.c || exit 2
failed=0
summary=""
for n in "${names[@]}"; do
  script="$(ls ${n}_*.py 2>/dev/null | head -1)"
  [[ -n "$script" ]] || { echo "no check $n"; failed=1; continue; }
  log="results/${script%.py}.log"
  wrap=()
  [[ "$script" == 12_* ]] && wrap=(./materialize)
  "${wrap[@]}" python3 "$script" 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  last="$(grep '^=== .*passed' "$log" | tail -1)"
  [[ $rc -eq 0 ]] || failed=1
  word=OK
  [[ "$last" == *": 0 passed, 0 failed"* ]] && word=SKIPPED
  [[ $rc -eq 0 ]] || word=FAILED
  summary+="$(printf '%-22s %-8s %s' "$script" "$word" "${last#=== }")"$'\n'
  echo
done
echo "================ summary"
printf '%s' "$summary"
exit $failed
