#!/usr/bin/env python3
"""history-filter.py: ~/caracol-history/urls.jsonl + hosts-class-*.tsv -> crawl.jsonl (pages
to visit) and excluded.md (what is left out, and why). Only `public` hosts are visited, and
no URL that looks like a search result, a download, a sign-in or a one-time action link."""
import collections
import glob
import json
import os
import re
import urllib.parse

DIR = os.path.expanduser("~/caracol-history")
SEARCH = re.compile(r"google\.[^/]+/(search|url)|bing\.com/search|duckduckgo\.com/\?|youtube\.com/results")
ACTION = re.compile(r"(token|code|sig|signature|auth|session|key|password|reset|verify|confirm|"
                    r"unsubscribe|logout|signout|delete|oauth|callback|state)=|"
                    r"/(logout|signout|unsubscribe|oauth|callback|verify|reset|login|signin)\b", re.I)
DOWNLOAD = re.compile(r"\.(zip|dmg|pkg|exe|tar|gz|tgz|bz2|xz|7z|iso|mp4|mov|mkv|mp3|wav)$", re.I)
# Site-internal searches and form pages (reply, edit) hold nothing of their own.
SITE_SEARCH = re.compile(r"^/(s|search|results|sch/i\.html|travel/flights/search)$")
FORM_PAGE = re.compile(r"^/(reply|edit|vote|hide|fave|flag|submit)$")
# Pages that differ only by query are one page, except where the query names the page.
QUERY_IS_PAGE = {("news.ycombinator.com", "/item"), ("news.ycombinator.com", "/user"),
                 ("news.ycombinator.com", "/from"), ("www.youtube.com", "/watch")}
MAX_PER_PATH = 3

classes = {}
for path in sorted(glob.glob(os.path.join(DIR, "hosts-class-*.tsv"))):
    for line in open(path):
        cols = line.rstrip("\n").split("\t")
        if len(cols) >= 2 and cols[0] != "host":
            classes[cols[0]] = cols[1]

keep, dropped = [], collections.Counter()
by_host = collections.defaultdict(collections.Counter)
per_path = collections.Counter()  # urls.jsonl is newest first: the newest variants stay
for line in open(os.path.join(DIR, "urls.jsonl")):
    entry = json.loads(line)
    url = entry["url"]
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    reason = None
    if parts.scheme not in ("http", "https"):
        reason = "not http(s)"
    elif classes.get(host, "unclassified") != "public":
        reason = f"host {classes.get(host, 'unclassified')}"
    elif SEARCH.search(url) or SITE_SEARCH.match(parts.path):
        reason = "search results"
    elif FORM_PAGE.match(parts.path):
        reason = "form page"
    elif ACTION.search(url):
        reason = "sign-in or action link"
    elif DOWNLOAD.search(parts.path):
        reason = "download"
    elif (host, parts.path) not in QUERY_IS_PAGE:
        per_path[(host, parts.path)] += 1
        if per_path[(host, parts.path)] > MAX_PER_PATH:
            reason = f"more than {MAX_PER_PATH} query variants of one page"
    if reason:
        dropped[reason] += 1
        by_host[reason][host] += 1
    else:
        keep.append(entry)

# Most visited first (owner); the sort is stable, so newest first among equals.
keep.sort(key=lambda e: -int(e.get("visit_count") or 0))
with open(os.path.join(DIR, "crawl.jsonl"), "w") as out:
    for entry in keep:
        out.write(json.dumps(entry) + "\n")
with open(os.path.join(DIR, "excluded.md"), "w") as out:
    out.write(f"# Left out of the history crawl\n\nKept: {len(keep)} URLs. "
              f"Left out: {sum(dropped.values())}.\n")
    for reason, count in dropped.most_common():
        out.write(f"\n## {reason}: {count} URLs\n\n")
        for host, n in by_host[reason].most_common():
            out.write(f"- {host}: {n}\n")
print(f"kept {len(keep)}; left out {dict(dropped)}")
