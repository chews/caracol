#!/usr/bin/env python3
"""Check 8b, the owner's extended real-site run (owner: memory): for every story on the first
four pages of Hacker News and of Lobsters, visit the landing page and the comments page in the
same tab as the list page (list -> landing -> comments -> back to list), so that the memory
graph gets real visits; then report per story what the store holds.

  08_crawl.py crawl     the crawl (about 440 loads, about 70 minutes); log in <profile>/08_crawl.json
  08_crawl.py report    reads the store from outside, writes tests/live/real_sites_report.md

Manners: ONE window (after a hard reset of the Mac during a two-window run, lead 17:52):
Hacker News lists first, then Lobsters; one request at a time, at least 10 s apart per list
site; page-load timeout 30 s, then "timeout" and on; HN's "not able to serve your requests
this quickly" is detected, waited out once (60 s), retried once. Resumable: stories whose pages
are already stored, or were already tried, are not loaded again. If the browser dies, it is
started once more; no loop.
Environment as cdp.py; CARACOL_PROFILE as 08_real_sites.py.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

from cdp import Browser, CdpError, Report, Settings, helpers_dir, wait_for

PROFILE = os.path.expanduser(os.environ.get("CARACOL_PROFILE", "~/caracol-live-profile"))
LOG = os.path.join(PROFILE, "08_crawl.json")
REPORT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_sites_report.md")
DWELL = 10.5          # kMinDwell 8 s + time for the text extraction
LOAD_TIMEOUT = 30
SITE_GAP = 10         # seconds between two requests to one list site
POLITE = {"news.ycombinator.com", "lobste.rs"}
SITES = {
    "hn": ["https://news.ycombinator.com/"] +
          [f"https://news.ycombinator.com/news?p={n}" for n in (2, 3, 4)],
    "lobsters": ["https://lobste.rs/"] + [f"https://lobste.rs/page/{n}" for n in (2, 3, 4)],
}
STORIES_JS = """(() => {
  if (location.host.includes('lobste.rs')) {
    return [...document.querySelectorAll('li.story')].map(li => {
      const a = li.querySelector('a.u-url'); const c = li.querySelector('.comments_label a');
      return a && {title: a.textContent.trim(), link: a.href,
                   comments: c ? c.href : a.href};
    }).filter(Boolean);
  }
  return [...document.querySelectorAll('tr.athing')].map(tr => {
    const a = tr.querySelector('.titleline > a');
    return a && {title: a.textContent.trim(), link: a.href,
                 comments: location.origin + '/item?id=' + tr.id};
  }).filter(Boolean);
})()"""
INFO_JS = """(() => { const n = performance.getEntriesByType('navigation')[0];
  const text = document.body ? document.body.innerText : '';
  return {href: location.href, title: document.title, type: document.contentType,
          status: n ? n.responseStatus : 0, chars: text.length,
          slow: text.includes("not able to serve your requests this quickly")}; })()"""


def fresh_port_file():
    """A persistent profile keeps the last run's DevToolsActivePort; cdp.Browser would read
    that stale port before the new browser writes its own."""
    try:
        os.remove(os.path.join(PROFILE, "DevToolsActivePort"))
    except FileNotFoundError:
        pass


def host(url):
    return urllib.parse.urlsplit(url).hostname or ""


class Crawl:
    def __init__(self, browser, log):
        self.browser = browser
        self.log = log
        self.on_host = {}      # host -> worker name
        self.stored, self.tried, self.lists_done, self.run = set(), set(), set(), 0
        self.last = {}         # polite host -> time of the last request

    def save(self):
        with open(LOG, "w") as f:
            json.dump(self.log, f, indent=1)

    def polite(self, name, url):
        """Yields wake-up times until `name` may request `url`."""
        h = host(url)
        while True:
            busy = self.on_host.get(h) not in (None, name)
            gap = self.last.get(h, 0) + SITE_GAP - time.time() if h in POLITE else 0
            if not busy and gap <= 0:
                break
            yield time.time() + max(gap, 1)
        for k in [k for k, v in self.on_host.items() if v == name]:
            del self.on_host[k]
        self.on_host[h] = name
        if h in POLITE:
            self.last[h] = time.time()

    def load(self, page, url, transition, referrer=""):
        """Navigates and waits for the load; returns the page facts or an error."""
        params = {"url": url, "transitionType": transition}
        if referrer:
            params["referrer"] = referrer
        started = time.time()
        try:
            nav = self.browser.send("Page.navigate", params, page.session, timeout=LOAD_TIMEOUT)
        except CdpError as error:
            return {"error": str(error), "seconds": round(time.time() - started, 1)}
        if nav.get("errorText"):
            return {"error": nav["errorText"], "seconds": round(time.time() - started, 1)}
        while time.time() - started < LOAD_TIMEOUT:
            try:
                if page.evaluate("document.readyState", timeout=10) == "complete":
                    break
            except CdpError:
                pass
            time.sleep(0.3)
        else:
            try:
                self.browser.send("Page.stopLoading", session=page.session, timeout=5)
            except CdpError:
                pass
            return {"error": "timeout", "seconds": LOAD_TIMEOUT}
        try:
            info = page.evaluate(INFO_JS, timeout=10)
        except CdpError as error:
            info = {"error": f"no page facts: {error}"}
        info["seconds"] = round(time.time() - started, 1)
        self.browser.send("Page.bringToFront", session=page.session)
        return info

    def visit(self, name, page, url, transition, referrer=""):
        """polite() + load() + dwell; yields wake-up times; returns the record."""
        yield from self.polite(name, url)
        info = self.load(page, url, transition, referrer)
        if info.get("slow"):
            yield time.time() + 60          # HN asked us to slow down: once.
            yield from self.polite(name, url)
            info = self.load(page, url, transition, referrer)
            info["retried_after_slow_down"] = True
        info["url"] = url
        info["at"] = time.time()
        if "error" not in info:
            yield time.time() + DWELL
            try:
                info["visible"] = page.evaluate("document.visibilityState") == "visible"
            except CdpError:
                info["visible"] = False
        return info

    def worker(self, name, lists):
        page = self.browser.new_page("about:blank", new_window=True)
        for list_url in lists:
            if list_url in self.lists_done:
                continue
            listing = yield from self.visit(name, page, list_url, "typed")
            stories = [] if "error" in listing else (page.evaluate(STORIES_JS) or [])
            entry = self.browser.send("Page.getNavigationHistory", session=page.session)
            list_entry = entry["entries"][entry["currentIndex"]]["id"]
            record = {"site": list_site(list_url), "list": list_url, "load": listing,
                      "run": self.run, "stories": []}
            self.log["lists"].append(record)
            for story in stories:
                item = dict(story)
                need_landing = story["link"] != story["comments"] and self.needed(story["link"])
                need_comments = self.needed(story["comments"])
                if not need_landing and not need_comments:
                    item["skipped"] = "already stored or tried"
                    record["stories"].append(item)
                    continue
                if need_landing:
                    self.tried.add(story["link"])
                    item["landing"] = yield from self.visit(name, page, story["link"],
                                                            "link", list_url)
                if need_comments:
                    self.tried.add(story["comments"])
                    item["comments_load"] = yield from self.visit(
                        name, page, story["comments"], "link", list_url)
                record["stories"].append(item)
                self.save()
                # Back to the list page (history, as the Back button).
                try:
                    self.browser.send("Page.navigateToHistoryEntry", {"entryId": list_entry},
                                      page.session, timeout=LOAD_TIMEOUT)
                    time.sleep(1)
                except CdpError:
                    pass
            self.lists_done.add(list_url)
        self.save()

    def needed(self, url):
        return url not in self.tried and page_key(url) not in self.stored


def list_site(url):
    return "hn" if "ycombinator" in url else "lobsters"


def run_workers(crawl, report):
    workers = {"one window": crawl.worker("one window", SITES["hn"] + SITES["lobsters"])}
    wake = {name: 0.0 for name in workers}
    next_tick = time.time() + 120
    while workers:
        name = min(wake, key=wake.get)
        delay = wake[name] - time.time()
        if delay > 0:
            time.sleep(min(delay, 1.0))
            continue
        try:
            wake[name] = next(workers[name])
        except StopIteration:
            del workers[name], wake[name]
        if time.time() >= next_tick:
            next_tick = time.time() + 300
            progress(crawl, report)


def progress(crawl, report):
    loads = done = failed = 0
    for lst in crawl.log["lists"]:
        for s in lst["stories"]:
            for key in ("landing", "comments_load"):
                if key in s:
                    loads += 1
                    failed += "error" in s[key]
    counts = store_counts(crawl.relate, crawl.store)
    crawl.log.setdefault("progress", []).append({"at": time.time(), "loads": loads,
                                                 "failed": failed, "store": counts})
    report.info(f"PROGRESS {time.strftime('%H:%M')}: {loads} story loads, {failed} failed, "
                f"{len(crawl.log['lists'])} list pages; store {json.dumps(counts)}")


def crawl(report):
    relate, store = relate_bin(), store_path()
    log = {"lists": [], "runs": []}
    if os.path.exists(LOG):
        with open(LOG) as f:
            log = json.load(f)
        log.setdefault("runs", [{"started": log.get("started"), "app": log.get("app"),
                                 "windows": 2, "ended": "hard reset of the Mac 17:27:09"}])
        for lst in log["lists"]:
            lst.setdefault("run", 0)
    stale = {"pid_file": read(os.path.join(os.path.dirname(store), "relate.pid")),
             "lock_files": sorted(f for f in os.listdir(store) if f.startswith(".relate"))
             if os.path.isdir(store) else []}
    stored = {r["url"] for r in rows(relate, store, "MATCH (p:Page) RETURN p.url AS url")}
    tried = {s[k]["url"] for lst in log["lists"] for s in lst["stories"]
             for k in ("landing", "comments_load") if s.get(k)}
    report.info(f"before start: {len(stored)} pages stored, {len(tried)} story pages tried; "
                f"stale writer files {json.dumps(stale)}")
    for attempt in (1, 2):
        fresh_port_file()
        try:
            with Browser(user_data_dir=PROFILE) as browser:
                settings = Settings(browser)
                ready = wait_for(lambda: settings.section("memory").get("State") == "ready",
                                 90, 1)
                report.check(f"memory is ready (start {attempt})", ready,
                             json.dumps(settings.section("memory")))
                if not ready:
                    return
                run = {"started": time.time(), "app": browser.app, "windows": 1,
                       "attempt": attempt, "stale_writer_before": stale,
                       "pid_file_after_start": read(os.path.join(os.path.dirname(store),
                                                                 "relate.pid")),
                       "relate_children": browser.children("relate"),
                       "status_at_start": settings.section("memory"),
                       "store_at_start": store_counts(relate, store)}
                log["runs"].append(run)
                report.info("run: " + json.dumps(run))
                c = Crawl(browser, log)
                c.relate, c.store, c.run = relate, store, len(log["runs"]) - 1
                c.stored, c.tried = stored, tried
                c.lists_done = {l["list"] for l in log["lists"]
                                if l.get("run") == c.run and l.get("complete")}
                run_workers(c, report)
                progress(c, report)
                wait_for(lambda: settings.section("memory").get("Queued pages") == 0, 120, 3)
                time.sleep(10)
                run["finished"] = log["finished"] = time.time()
                log["status_at_end"] = settings.section("memory")
                log["store_at_end"] = store_counts(relate, store)
                c.save()
                report.info("store at end: " + json.dumps(log["store_at_end"]))
            report.check("the browser exits cleanly", browser.process.returncode == 0,
                         f"exit code {browser.process.returncode}")
            return
        except (CdpError, ConnectionError, OSError) as error:
            report.info(f"browser or relate died ({error}); attempt {attempt}")
            log["runs"][-1]["ended"] = f"error: {error}" if log["runs"] else None
            with open(LOG, "w") as f:
                json.dump(log, f, indent=1)
            from cdp import close_all
            close_all()
            stored = {r["url"] for r in rows(relate, store,
                                              "MATCH (p:Page) RETURN p.url AS url")}
    report.check("the crawl finished within one restart", False)


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


# ----------------------------------------------------------------- store ---

def relate_bin():
    from cdp import find_app
    return os.path.join(helpers_dir(find_app()), "relate")


def store_path():
    return os.path.join(PROFILE, "Default", "Caracol", "memory", "graph")


def rows(relate, store, statement):
    result = subprocess.run([relate, "query", "--database", store, "--read-only=live",
                             "--mode", "jsonl", "--max-rows", "0", "--no-agent-mode",
                             statement], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise CdpError(f"relate: {result.stderr[:300]}")
    return [json.loads(l) for l in result.stdout.splitlines()
            if l.startswith("{") and "rowCap" not in l]


def store_counts(relate, store):
    try:
        meta = rows(relate, store, "MATCH (m:Meta) RETURN m.embedModel AS model, "
                                   "m.embedDim AS dim")
        chunks = rows(relate, store, "MATCH (c:Chunk) RETURN count(c) AS chunks, "
                                     "count(c.embedding) AS vectors")
        pages = rows(relate, store, "MATCH (p:Page) RETURN count(p) AS pages")
        return {"meta": meta, **chunks[0], **pages[0]}
    except (CdpError, OSError, subprocess.TimeoutExpired) as error:
        return {"error": str(error)}


# ---------------------------------------------------------------- report ---

TRACKING = {"_ga", "_gl", "_hsenc", "_hsmi", "dclid", "fbclid", "gbraid", "gclid", "gclsrc",
            "igshid", "mc_cid", "mc_eid", "mkt_tok", "msclkid", "oly_anon_id", "oly_enc_id",
            "wbraid", "yclid"}
SECRET_WORDS = {"access", "apikey", "auth", "code", "credential", "id_token", "jwt", "key",
                "magic", "otp", "password", "pwd", "secret", "session", "sid", "sig",
                "signature", "ticket", "token"}
SECRET_PARTS = ["credential", "passwd", "password", "secret", "session", "signature", "token"]
SKIPPED_SEGMENTS = {"activate", "auth", "authorize", "callback", "confirm", "invite", "login",
                    "logon", "magic", "oauth", "oauth2", "reset", "reset-password", "saml",
                    "sign-in", "sign_in", "signin", "sso", "unsubscribe", "verify"}


def page_key(url, train=2):
    """Port of NormalizePageUrl. Train 1 had the first secret rule only (no SECRET_PARTS)."""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.hostname or ""
    if parts.port:
        netloc += f":{parts.port}"
    kept = []
    for param in [p for p in parts.query.split("&") if p]:
        name = param.split("=", 1)[0].lower()
        words = [w for w in re.split(r"[_-]", name) if w]
        secret = name in SECRET_WORDS or any(w in SECRET_WORDS for w in words) or \
            any(p in name for p in SECRET_PARTS)
        if name.startswith("utm_") or name in TRACKING or secret:
            continue
        kept.append(param)
    path = parts.path or "/"
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, "&".join(kept), ""))


def reason(load, stored_urls):
    """Why a load left no Page, by the product's own rules or the network."""
    if not load:
        return "not visited"
    if "error" in load:
        return "timeout (30 s)" if load["error"] == "timeout" else f"load failed: {load['error']}"
    if load.get("status", 0) >= 400:
        return f"HTTP {load['status']}"
    if not urllib.parse.urlsplit(load.get("href", "")).scheme.startswith("http"):
        return f"not http(s) after load: {load.get('href')}"
    if "html" not in (load.get("type") or ""):
        return f"not HTML ({load.get('type')})"
    segments = {s.lower() for s in urllib.parse.urlsplit(load["href"]).path.split("/") if s}
    if segments & SKIPPED_SEGMENTS:
        return f"login/one-time-link path rule ({', '.join(sorted(segments & SKIPPED_SEGMENTS))})"
    if not load.get("visible"):
        return "tab not visible for the dwell"
    return "unknown (not in the store)"


def report_md(report):
    with open(LOG) as f:
        log = json.load(f)
    relate, store = relate_bin(), store_path()
    pages = {r["url"]: r for r in rows(relate, store, """
        MATCH (p:Page) OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk)
        RETURN p.url AS url, p.title AS title, p.textLen AS textLen,
               count(c) AS chunks, count(c.embedding) AS vectors""")}

    def look(load):
        if not load or "error" in load:
            return None, None
        for candidate in (load.get("href", ""), load["url"]):
            key = page_key(candidate)
            if key in pages:
                return key, pages[key]
        # The page's own script may change the URL after the commit (YouTube drops
        # "&feature=youtu.be" with history.replaceState): the stored URL is the
        # committed one, which extends the final one by query parameters.
        key = page_key(load.get("href", ""))
        for url in pages:
            if key and url.startswith(key) and url[len(key):len(key) + 1] in ("&", "?"):
                return url, pages[url]
        return None, None

    # One row per story (by comments URL) across runs: the latest load of each page.
    stories = {}
    for lst in log["lists"]:
        for st in lst["stories"]:
            merged = stories.setdefault(st["comments"], {"list": lst["list"], **st})
            for key in ("landing", "comments_load"):
                if st.get(key):
                    merged[key] = st[key]

    lines, totals = [], {"stories": 0, "landing": 0, "landing_ok": 0, "comments": 0,
                         "comments_ok": 0, "redirects": 0}
    reasons = {}
    for s in stories.values():
        lst = {"list": s["list"]}
        if True:
            totals["stories"] += 1
            cells = []
            for key, kind in (("landing", "landing"), ("comments_load", "comments")):
                load = s.get(key)
                if key == "landing" and s["link"] == s["comments"]:
                    cells.append("(same as comments)")
                    continue
                totals[kind] += 1
                url = s["link"] if key == "landing" else s["comments"]
                found_key, row = look(load)
                if not row and page_key(url) in pages:
                    found_key, row = page_key(url), pages[page_key(url)]
                if row:
                    totals[kind + "_ok"] += 1
                    note = ""
                    if found_key != page_key(url):
                        totals["redirects"] += 1
                        note = f" → stored as {found_key}"
                    cells.append(f"yes, {row['chunks']} chunks, "
                                 f"{'vector' if row['vectors'] == row['chunks'] and row['chunks'] else 'NO vector' if row['chunks'] else 'no text'}{note}")
                else:
                    why = reason(load, pages)
                    reasons[why.split(":")[0].split(" (")[0]] = \
                        reasons.get(why.split(":")[0].split(" (")[0], 0) + 1
                    cells.append(f"**no**: {why}")
            title = s["title"].replace("|", "\\|")
            lines.append(f"| {lst['list'].replace('https://', '')} | {title} | "
                         f"{cells[0]} | {cells[1]} |")

    # Graph model counts.
    labels = rows(relate, store, "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n "
                                 "ORDER BY label")
    rels = rows(relate, store, "MATCH (a)-[r]->(b) RETURN labels(a)[0] AS from, type(r) AS "
                               "rel, labels(b)[0] AS to, count(*) AS n ORDER BY rel, from")
    transitions = rows(relate, store, "MATCH (v:Visit) RETURN v.transition AS t, count(*) AS n "
                                      "ORDER BY n DESC, t")
    sessions = rows(relate, store, "MATCH (s:Session)<-[:IN_SESSION]-(v:Visit) RETURN s.id AS "
                                   "id, count(v) AS visits ORDER BY visits DESC, id")
    chain = rows(relate, store, """
        MATCH (l:Page)<-[:OF]-(lv:Visit)<-[:CAME_FROM]-(xv:Visit)-[:OF]->(x:Page)
        WHERE l.url STARTS WITH 'https://news.ycombinator.com/news' OR l.url = 'https://news.ycombinator.com/'
        RETURN l.url AS list, x.url AS opened, xv.transition AS t ORDER BY list, opened LIMIT 5""")
    # Comments coverage by the 6-chunk limit.
    cover = []
    for s in stories.values():
        load = s.get("comments_load") or {}
        key, row = look(load)
        if row and load.get("chars"):
            cover.append((load["chars"], row.get("textLen") or 0))
    long_pages = [c for c in cover if c[0] > 7200]
    with open(REPORT, "w") as f:
        f.write("# Real-site memory run: Hacker News + Lobsters, 4 list pages each\n\n")
        f.write(f"App: `{log['app']}`. Profile: `{PROFILE}`. Crawl "
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(log['started']))}–"
                f"{time.strftime('%H:%M', time.localtime(log.get('finished', time.time())))}. "
                "Store read afterwards with the bundled `relate --read-only=live`.\n\n")
        f.write("## Totals\n\n| | count |\n|---|---|\n")
        f.write(f"| stories | {totals['stories']} |\n")
        f.write(f"| landing pages visited / stored | {totals['landing']} / {totals['landing_ok']} |\n")
        f.write(f"| comments pages visited / stored | {totals['comments']} / {totals['comments_ok']} |\n")
        f.write(f"| stored under a redirected URL | {totals['redirects']} |\n")
        for why, n in sorted(reasons.items(), key=lambda x: -x[1]):
            f.write(f"| not stored: {why} | {n} |\n")
        f.write(f"\nStore at start: `{json.dumps(log.get('store_at_start'))}`  \n"
                f"Store at end: `{json.dumps(log.get('store_at_end'))}`  \n"
                f"Status at end: `{json.dumps(log.get('status_at_end'))}`\n\n")
        f.write("## Graph model (what the store holds now)\n\n| label | nodes |\n|---|---|\n")
        for r in labels:
            f.write(f"| {r['label']} | {r['n']} |\n")
        f.write("\n| relationship | count |\n|---|---|\n")
        for r in rels:
            f.write(f"| ({r['from']})-[:{r['rel']}]->({r['to']}) | {r['n']} |\n")
        f.write("\n| Visit.transition | visits |\n|---|---|\n")
        for r in transitions:
            f.write(f"| {r['t']} | {r['n']} |\n")
        f.write(f"\nSessions: {len(sessions)} ({', '.join(str(s['visits']) for s in sessions)} "
                "visits).\n\nExample CAME_FROM edges from a Hacker News list page:\n\n")
        for r in chain:
            f.write(f"- {r['list']} ← {r['opened']} ({r['t']})\n")
        f.write("\n## Comments pages and the 6-chunk limit\n\n")
        if cover:
            f.write(f"{len(cover)} stored comments pages; {len(long_pages)} have more text than "
                    "the 7,200 bytes kept (6 chunks × 1,200). For those, the store holds the "
                    "first 7,200 bytes of: median "
                    f"{sorted(c[0] for c in long_pages)[len(long_pages) // 2] if long_pages else 0} "
                    f"characters, largest {max((c[0] for c in long_pages), default=0)}.\n\n")
        f.write("## Per story\n\n| list page | title | landing page | comments page |\n"
                "|---|---|---|---|\n")
        f.write("\n".join(lines) + "\n")
    report.info(f"wrote {REPORT}")
    report.info(json.dumps(totals) + " " + json.dumps(reasons))


if __name__ == "__main__":
    report = Report("08 crawl")
    if sys.argv[1:2] == ["crawl"]:
        crawl(report)
    elif sys.argv[1:2] == ["report"]:
        report_md(report)
    else:
        sys.exit(__doc__)
    report.finish()
