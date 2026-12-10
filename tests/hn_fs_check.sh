#!/bin/bash
# hn_fs_check.sh: checks that the first Hacker News story seen through the TabFS
# folder (File Provider) matches the first story on the live web page.
#
# Needs: Caracol running with TabFS on (chrome://caracol > TabFS > Read-only) and
# a tab open on https://news.ycombinator.com/.
# Usage: tests/hn_fs_check.sh [TabFS folder]
#   Without an argument it searches ~/Library/CloudStorage/Caracol*TabFS*.
# Run it from Terminal (agent shells may have dataless-file reads turned off).
set -uo pipefail

if [[ $# -ge 1 ]]; then
  roots=("$1")
else
  roots=("$HOME"/Library/CloudStorage/Caracol*TabFS*)
fi

# 1. Find the tab whose url.txt is Hacker News.
tab=""
for root in "${roots[@]}"; do
  [[ -d "$root/tabs/by-id" ]] || continue
  for dir in "$root"/tabs/by-id/*/; do
    url="$(cat "$dir/url.txt" 2>/dev/null)"
    if [[ "$url" == https://news.ycombinator.com* ]]; then
      tab="$dir"; break 2
    fi
  done
done
if [[ -z "$tab" ]]; then
  echo "FAIL: no tab on news.ycombinator.com in: ${roots[*]}"
  echo "      (Is TabFS on, and is the folder listed? Try: ls ${roots[0]}/tabs/by-id)"
  exit 1
fi
echo "Tab folder: $tab"
echo "  url.txt:   $(cat "$tab/url.txt")"
echo "  title.txt: $(cat "$tab/title.txt")"

# 2. The first story from the tab (body.html through TabFS) and from the web.
fs_html="$(cat "$tab/body.html")" || { echo "FAIL: cannot read body.html"; exit 1; }
web_html="$(curl -fsSL --max-time 20 https://news.ycombinator.com/)" ||
  { echo "FAIL: cannot fetch https://news.ycombinator.com/"; exit 1; }

FS_HTML="$fs_html" WEB_HTML="$web_html" python3 - <<'EOF'
import html, os, re, sys

LINE = re.compile(r'<span class="titleline"><a href="([^"]*)"[^>]*>(.*?)</a>', re.S)

def stories(page):
    return [(html.unescape(re.sub(r"<[^>]+>", "", t)).strip(), html.unescape(u))
            for u, t in LINE.findall(page)]

fs, web = stories(os.environ["FS_HTML"]), stories(os.environ["WEB_HTML"])
if not fs:
    sys.exit("FAIL: no story found in the tab's body.html")
if not web:
    sys.exit("FAIL: no story found on the web page")
print(f"\nFirst story, TabFS: {fs[0][0]}\n                    {fs[0][1]}")
print(f"First story, web:   {web[0][0]}\n                    {web[0][1]}")
if fs[0] == web[0]:
    print(f"\nPASS: the first story matches ({len(fs)} stories in the tab, {len(web)} on the web)")
    sys.exit(0)
# The ranking can change between the tab's load and the fetch.
rank = next((i + 1 for i, s in enumerate(web) if s == fs[0]), None)
if rank:
    print(f"\nMOVED: the tab's first story is now number {rank} on the web "
          "(the ranking changed since the tab loaded; reload the tab and run again)")
    sys.exit(2)
print("\nFAIL: the tab's first story is not on the web page")
sys.exit(1)
EOF
