#!/usr/bin/env python3
"""Export browser history from Chromium-family and Safari sources.

Reads copies of History SQLite files (never the live files) and an optional
Safari "Browsing Data" export, merges duplicates, and writes:
  urls.jsonl, hosts.tsv, extract_summary.md  under ~/caracol-history/
"""

import argparse
import datetime
import glob
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from collections import defaultdict
from urllib.parse import urlsplit, urlunsplit

HOME = os.path.expanduser("~")
OUT_DIR = os.path.join(HOME, "caracol-history")
APP_SUPPORT = os.path.join(HOME, "Library", "Application Support")

# Chromium-family profile roots; "History" files are searched beneath these.
CFT_MARKER = os.path.join("Google", "Chrome for Testing")

CHROMIUM_ROOTS = [
    "Chromium",
    "Caracol",
    os.path.join("Google", "Chrome"),
    CFT_MARKER,
    os.path.join("BraveSoftware", "Brave-Browser"),
    os.path.join("Microsoft Edge"),
    os.path.join("Arc", "User Data"),
    "Vivaldi",
    "com.operasoftware.Opera",
]

CHROME_EPOCH_OFFSET_S = 11644473600  # seconds from 1601-01-01 to 1970-01-01


def chrome_time_to_iso(usec):
    if not usec:
        return None
    try:
        secs = usec / 1_000_000 - CHROME_EPOCH_OFFSET_S
        dt = datetime.datetime.fromtimestamp(secs, tz=datetime.timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def unix_usec_to_iso(usec):
    if not usec:
        return None
    try:
        dt = datetime.datetime.fromtimestamp(usec / 1_000_000, tz=datetime.timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def normalize_url(url):
    """Drop the #fragment; keep the query."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def find_chromium_histories(include_cft):
    found = []
    for root in CHROMIUM_ROOTS:
        base = os.path.join(APP_SUPPORT, root)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            # Limit depth to avoid walking caches deeply.
            depth = dirpath[len(base):].count(os.sep)
            if depth >= 3:
                dirnames[:] = []
            if "History" in filenames:
                path = os.path.join(dirpath, "History")
                if not include_cft and CFT_MARKER in path:
                    continue
                found.append(path)
    return sorted(set(found))


def copy_with_sidecars(src, dest_dir, tag):
    """Copy History plus -wal/-shm sidecars into dest_dir; return copy path."""
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, tag)
    shutil.copy2(src, dest)
    for suffix in ("-wal", "-shm"):
        side = src + suffix
        if os.path.exists(side):
            shutil.copy2(side, dest + suffix)
    return dest


def read_chromium(path, tmp):
    records = []
    try:
        copy = copy_with_sidecars(path, tmp, "history_%d" % len(os.listdir(tmp)))
    except OSError as e:
        print("skip (copy failed): %s: %s" % (path, e), file=sys.stderr)
        return records
    try:
        con = sqlite3.connect("file:%s?mode=ro" % copy, uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT url, title, visit_count, last_visit_time FROM urls"
        ).fetchall()
        con.close()
    except sqlite3.Error as e:
        print("skip (sqlite error): %s: %s" % (path, e), file=sys.stderr)
        return records
    label = source_label(path)
    for r in rows:
        if not r["url"]:
            continue
        records.append({
            "url": r["url"],
            "title": r["title"] or "",
            "visit_count": int(r["visit_count"] or 0),
            "last_visit": chrome_time_to_iso(r["last_visit_time"]),
            "source": label,
        })
    return records


def source_label(path):
    rel = os.path.relpath(path, APP_SUPPORT)
    parts = rel.split(os.sep)
    # e.g. "Chromium/Default/History" -> "Chromium"
    return parts[0] if parts[0] != "Google" else "/".join(parts[:2])


def find_safari_export(explicit):
    if explicit:
        return explicit
    dl = os.path.join(HOME, "Downloads")
    cands = []
    for pat in ("Safari Export*.zip", "*Browsing Data*.zip"):
        cands.extend(glob.glob(os.path.join(dl, pat)))
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def load_safari_json(data):
    """Accept {"history":[...]} or a plain array of entries."""
    if isinstance(data, dict):
        entries = data.get("history") or data.get("History") or []
    else:
        entries = data
    return entries if isinstance(entries, list) else []


def read_safari(export_path, tmp):
    records = []
    if export_path is None:
        return None, records
    if not os.path.exists(export_path):
        print("safari export not found: %s" % export_path, file=sys.stderr)
        return None, records

    raw = None
    if os.path.isdir(export_path):
        for dirpath, _, filenames in os.walk(export_path):
            if "History.json" in filenames:
                with open(os.path.join(dirpath, "History.json"), "rb") as f:
                    raw = f.read()
                break
    elif zipfile.is_zipfile(export_path):
        with zipfile.ZipFile(export_path) as z:
            for name in z.namelist():
                if os.path.basename(name) == "History.json":
                    raw = z.read(name)
                    break
    else:
        print("safari export is neither zip nor folder: %s" % export_path, file=sys.stderr)
        return export_path, records

    if raw is None:
        print("History.json not found in %s" % export_path, file=sys.stderr)
        return export_path, records

    try:
        entries = load_safari_json(json.loads(raw.decode("utf-8", "replace")))
    except json.JSONDecodeError as e:
        print("bad History.json: %s" % e, file=sys.stderr)
        return export_path, records

    for e in entries:
        if not isinstance(e, dict) or not e.get("url"):
            continue
        t = e.get("time_usec")
        if t is None and e.get("time") is not None:
            # Fallback: Safari "time" is seconds since 2001-01-01 (Cocoa epoch).
            try:
                t = int((float(e["time"]) + 978307200) * 1_000_000)
            except (TypeError, ValueError):
                t = None
        records.append({
            "url": e["url"],
            "title": e.get("title") or "",
            "visit_count": int(e.get("visit_count") or 1),
            "last_visit": unix_usec_to_iso(t),
            "source": "Safari",
        })
    return export_path, records


def merge(all_records):
    merged = {}
    for r in all_records:
        try:
            url = normalize_url(r["url"])
        except ValueError:
            continue
        m = merged.get(url)
        if m is None:
            m = {"url": url, "title": "", "sources": set(), "last_visit": None, "visit_count": 0}
            merged[url] = m
        m["visit_count"] += r["visit_count"]
        if r["last_visit"] and (m["last_visit"] is None or r["last_visit"] > m["last_visit"]):
            m["last_visit"] = r["last_visit"]
        m["sources"].add(r["source"])
        if len(r["title"]) > len(m["title"]):
            m["title"] = r["title"]
    out = []
    for m in merged.values():
        out.append({
            "url": m["url"],
            "title": m["title"],
            "sources": sorted(m["sources"]),
            "last_visit": m["last_visit"],
            "visit_count": m["visit_count"],
        })
    # Newest first; undated entries last.
    out.sort(key=lambda x: (x["last_visit"] is not None, x["last_visit"] or ""), reverse=True)
    return out


def host_of(url):
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def write_outputs(rows, source_counts, safari_path, safari_found, total_raw):
    os.makedirs(OUT_DIR, exist_ok=True)

    with open(os.path.join(OUT_DIR, "urls.jsonl"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    host_map = defaultdict(lambda: {"count": 0, "sources": defaultdict(int)})
    for r in rows:
        h = host_of(r["url"])
        host_map[h]["count"] += 1
        for s in r["sources"]:
            host_map[h]["sources"][s] += 1
    with open(os.path.join(OUT_DIR, "hosts.tsv"), "w", encoding="utf-8") as f:
        f.write("host\turl_count\tsources\n")
        for h, v in sorted(host_map.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
            srcs = sorted(v["sources"].items(), key=lambda kv: (-kv[1], kv[0]))
            f.write("%s\t%d\t%s\n" % (h, v["count"], ", ".join("%s(%d)" % s for s in srcs)))

    dates = [r["last_visit"] for r in rows if r["last_visit"]]
    date_range = ("%s to %s" % (min(dates), max(dates))) if dates else "n/a"
    lines = [
        "# History extract summary",
        "",
        "Generated: %s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "",
        "## Counts per source (raw rows)",
        "",
        "| Source | Rows |",
        "|---|---|",
    ]
    for s, c in sorted(source_counts.items(), key=lambda kv: -kv[1]):
        lines.append("| %s | %d |" % (s, c))
    if not source_counts:
        lines.append("| (none) | 0 |")
    lines += [
        "",
        "- Total raw rows: %d" % total_raw,
        "- Unique URLs (after fragment strip + merge): %d" % len(rows),
        "- Unique hosts: %d" % len(host_map),
        "- Last-visit date range: %s" % date_range,
        "- Safari found: %s%s" % ("yes" if safari_found else "no",
                                 " (%s)" % safari_path if safari_path else ""),
        "",
    ]
    with open(os.path.join(OUT_DIR, "extract_summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return len(host_map), date_range


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--safari-export", metavar="PATH", help="Safari export zip or folder (default: newest in ~/Downloads)")
    ap.add_argument("--include-cft", action="store_true", help="include Google Chrome for Testing profiles")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="hist-extract-")
    try:
        all_records = []
        source_counts = defaultdict(int)

        for path in find_chromium_histories(args.include_cft):
            recs = read_chromium(path, tmp)
            print("read %6d rows  %s" % (len(recs), path))
            for r in recs:
                source_counts[r["source"]] += 1
            all_records.extend(recs)

        export = find_safari_export(args.safari_export)
        safari_path, safari_recs = read_safari(export, tmp)
        safari_found = bool(safari_recs)
        if safari_recs:
            print("read %6d rows  Safari (%s)" % (len(safari_recs), safari_path))
            source_counts["Safari"] = len(safari_recs)
        else:
            print("Safari: not found (no export zip/folder with History.json)")
        all_records.extend(safari_recs)

        rows = merge(all_records)
        hosts, date_range = write_outputs(rows, source_counts, safari_path, safari_found, len(all_records))
        print("total raw %d | unique URLs %d | unique hosts %d | range %s"
              % (len(all_records), len(rows), hosts, date_range))
        print("wrote %s" % OUT_DIR)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
