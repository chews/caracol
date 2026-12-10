#!/bin/bash
# Kernel log lines about NFS of the last N minutes (default 2), under a 45 s limit.
# Run it between mount checks; any "not responding" line is a reason to stop.
#   ./kernel_nfs.sh [minutes]
MIN="${1:-2}"
OUT="$(perl -e 'alarm 45; exec @ARGV' /usr/bin/log show --last "${MIN}m" --style compact \
  --predicate 'process == "kernel" AND eventMessage CONTAINS[c] "nfs"' 2>&1)"
RC=$?
LINES="$(printf '%s\n' "$OUT" | grep -v -E '^(Timestamp|Filtering the log data)' | grep -c .)"
echo "kernel NFS lines in the last ${MIN} min: $LINES (log rc $RC)"
printf '%s\n' "$OUT" | grep -v -E '^(Timestamp|Filtering the log data)' | tail -12 | cut -c1-220
