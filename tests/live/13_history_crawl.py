#!/usr/bin/env python3
"""Check 13, history crawl (owner: memory): make Caracol visit every URL of
~/caracol-history/crawl.jsonl (one JSON object per line, key "url") in a profile of its own,
so that the memory graph indexes them; then report what the store holds.

  13_history_crawl.py crawl [--dry-run] [--input FILE] [--limit N] [--workers N] [--show N]
                                    visit the URLs; log in <profile>/13_crawl.jsonl; resumable
  13_history_crawl.py report [--no-browser] [--out FILE]
                                    writes tests/live/history_report.md (the browser
                                    starts for the 5 searches by meaning; not while a crawl runs)
  13_history_crawl.py verify [--samples N]
                                    browser up, same profile: every ok page of the log is in the
                                    store with an embedding on every chunk, and a search by
                                    meaning for the title of N pages finds the page in the top 5
  13_history_crawl.py selftest      asserts on the planner and the page rules (no browser)

--dry-run prints the planned order (hosts interleaved) and the estimated time; no browser.

Manners: --workers N (default 1) windows, each with ONE tab, tiled on the screen without
overlap (3 columns; the settings tab keeps the first window, in the last grid cell). Memory
counts only VISIBLE time, so every worker has a window of its own. No thread: each worker is a
state machine, stepped by one loop over the one DevTools connection. One Planner: at least 10 s
between two requests to one host and at most one request in flight per host, over all workers.
GET only (Page.navigate), no clicks, no forms, downloads denied (every window), load timeout
30 s, dwell 10 s of VISIBLE time (kMinDwell is 8 s; visibilityState is checked before and after
the dwell, a hidden window is tiled again once), CARACOL_HEADED=1 is forced. No new URL starts
while the indexing queue holds 40 pages or more (the embedder is slower than the crawl).
Skipped at run time: HTTP >= 400, not HTML, a redirect to another host that is a login page,
a page with under 200 characters of text (kMinTextChars). The product's own rules (denylist,
secret query parameters, one-time-link paths) still apply on top.
Stops 500 before the caps (CARACOL_PAGE_CAP / CARACOL_CHUNK_CAP, default 15000).
A dead browser is started again once per 500 URLs; 3 deaths in a row end the run.

Environment: CARACOL_APP, CARACOL_PROFILE (default ~/caracol-history-profile),
CARACOL_MOCK_KEYCHAIN (see cdp.py), RELATE (default ~/.local/bin/relate, as 05_memory.py),
CARACOL_LLM_MODELS (the sha256-* model files; default ~/Library/Application
Support/Caracol/Caracol/models).
Setup before the first URL (as 04): the model files are linked into <profile>/Caracol/models,
intelligence is on, the embedder is "local-embed" and its test must give 768 numbers; then memory
is on. Guard: after the first 10 stored pages, vectors must appear in the store within 5 min.
TabFS is not touched (off).
"""
import argparse
import collections
import email.utils
import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.parse

from cdp import SEND, Browser, CdpError, Report, Settings, close_all, wait_for

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.expanduser(os.environ.get("CARACOL_PROFILE", "~/caracol-history-profile"))
INPUT = os.path.expanduser("~/caracol-history/crawl.jsonl")
LOG = os.path.join(PROFILE, "13_crawl.jsonl")
REPORT = os.path.join(HERE, "history_report.md")
RELATE = os.environ.get("RELATE", os.path.expanduser("~/.local/bin/relate"))
DWELL = 10            # seconds of visible time after the load (kMinDwell is 8)
LOAD_TIMEOUT = 30
HOST_GAP = 10         # seconds between two requests to one host (default)
HOST_GAPS = {"news.ycombinator.com": 30}   # its robots.txt Crawl-delay
COOLDOWN = 120        # a host that answers 429/503 rests this long (or its Retry-After) ...
GAP_CAP = 120         # ... and its gap doubles up to this
GOOD_RUN = 20         # ok responses in a row that halve the extra gap again
MIN_CHARS = 200       # kMinTextChars
# Stop 500 before the store's caps, so retention never deletes crawled pages. The app's
# caps: pages 15000; chunks 15000 up to the Caracol rename build, 50000 after it.
PAGE_CAP = int(os.environ.get("CARACOL_PAGE_CAP", "15000")) - 500
CHUNK_CAP = int(os.environ.get("CARACOL_CHUNK_CAP", "15000")) - 500
MODELS = os.path.expanduser(os.environ.get(
    "CARACOL_LLM_MODELS", "~/Library/Application Support/Caracol/Caracol/models"))
EMBED_DIM = 768
GUARD_PAGES = 10      # after this many stored pages ...
GUARD_WAIT = 300      # ... vectors must show within this many seconds
QUEUE_HIGH = 40       # at this many queued pages no new URL starts (the queue holds 64)
QUEUE_OK = 16         # wait at a checkpoint until at most this many pages wait for indexing
RESTART_EVERY = 500   # after a death: one restart per this many URLs
RESTART_URLS = 300    # a planned restart (a browser that runs for hours gets slow) per this many
DEATHS_IN_A_ROW = 3
HEALTH_WINDOW = 50    # the last URLs looked at ...
HEALTH_BAD = 0.30     # ... restart early when more than this share timed out or failed to load
LOGIN_PATH = re.compile(r"login|signin|accounts", re.I)
INFO_JS = """(() => { const n = performance.getEntriesByType('navigation')[0];
  const text = document.body ? document.body.innerText : '';
  return {href: location.href, title: document.title, type: document.contentType,
          status: n ? n.responseStatus : 0,
          chars: text.replace(/\\s+/g, ' ').trim().length,
          password: !!document.querySelector('input[type=password]')}; })()"""


def host_of(url):
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def bare(host):
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------- planning ---

def read_input(path):
    """The http(s) URLs of the file, first occurrence only, in file order."""
    seen, urls, bad = set(), [], 0
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                url = json.loads(line)["url"]
            except (ValueError, KeyError, TypeError):
                bad += 1
                continue
            if isinstance(url, str) and url.startswith(("http://", "https://")) and \
                    url not in seen and host_of(url):
                seen.add(url)
                urls.append(url)
            else:
                bad += 1
    return urls, bad


def base_gap(host):
    return HOST_GAPS.get(host, HOST_GAP)


def retry_after_seconds(value, now=None):
    """Seconds of a Retry-After header: a number, or an HTTP date; 0 when absent or bad."""
    try:
        return max(int(float(str(value).strip())), 0)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(str(value)).timestamp()
        return max(int(when - (time.time() if now is None else now)), 0)
    except (TypeError, ValueError):
        return 0


class Planner:
    """Picks the next URL from a host that is not cooling down and not in flight: of the hosts
    that may be asked now, the one asked longest ago (first seen wins a tie), so the hosts
    take turns. `busy` = hosts with a request in flight (at most one per host)."""

    def __init__(self, urls):
        self.queues = collections.OrderedDict()
        for url in urls:
            self.queues.setdefault(host_of(url), collections.deque()).append(url)
        self.ready = {}              # host -> time from which it may be asked again
        self.gaps = {}               # host -> gap after a back-off (else the table's)
        self.cool = {}               # host -> end of its 429/503 cooldown
        self.streak = collections.Counter()   # ok responses in a row, per backed-off host
        self.left = len(urls)

    def gap(self, host):
        return self.gaps.get(host, base_gap(host))

    def back_off(self, host, now, retry_after=0):
        """429/503 from `host`: rest max(COOLDOWN, Retry-After) s and double its gap."""
        self.gaps[host] = min(self.gap(host) * 2, GAP_CAP)
        self.cool[host] = self.ready[host] = now + max(COOLDOWN, retry_after)
        self.streak[host] = 0

    def good(self, host):
        """An ok response: after GOOD_RUN in a row the extra gap halves toward the table's."""
        if host not in self.gaps:
            return
        self.streak[host] += 1
        if self.streak[host] >= GOOD_RUN:
            self.streak[host] = 0
            base = base_gap(host)
            self.gaps[host] = base + (self.gaps[host] - base) / 2
            if self.gaps[host] - base < 1:
                del self.gaps[host]

    def cooling(self, now):
        """[(host, seconds left, gap)] of the hosts in a 429/503 cooldown with URLs left."""
        return [(h, t - now, self.gap(h)) for h, t in self.cool.items()
                if t > now and self.queues.get(h)]

    def next(self, now, busy=()):
        """(url, 0), or (None, seconds to wait), or (None, 0) when nothing is left."""
        waiting = [h for h, q in self.queues.items() if q]
        if not waiting:
            return None, 0
        free = [h for h in waiting if h not in busy]
        open_hosts = [h for h in free if self.ready.get(h, 0) <= now]
        if not open_hosts:
            return None, max(min((self.ready[h] for h in free if h in self.ready),
                                 default=now + 0.5) - now, 0.1)
        host = min(open_hosts, key=lambda h: self.ready.get(h, 0))
        self.ready[host] = now + self.gap(host)
        self.left -= 1
        return self.queues[host].popleft(), 0


def simulate(urls, per_page=DWELL + 2, workers=1):
    """The order, times and workers Planner gives when every page takes `per_page` seconds."""
    planner, now, plan = Planner(urls), 0.0, []
    free, flight = [0.0] * workers, []          # flight: (end time, host)
    while planner.left:
        who = min(range(workers), key=lambda k: free[k])
        now = max(now, free[who])
        url, wait = planner.next(now, {h for end, h in flight if end > now})
        if url is None:
            now += max(wait, 0.5)
            continue
        plan.append((now, url, who))
        free[who] = now + per_page
        flight.append((now + per_page, host_of(url)))
    last = {}
    for at, url, _ in plan:     # The rules, checked on the result.
        start, end = last.get(host_of(url), (-1e9, -1e9))
        assert at - start >= base_gap(host_of(url)) and at >= end, (at, url)
        last[host_of(url)] = (at, at + per_page)
    return plan, max(free)


def dry_run(urls, bad, show, workers=1, restart_every=0):
    plan, total = simulate(urls, workers=workers)
    for number, (at, url, who) in enumerate(plan[:show], 1):
        print(f"{number:6d}  +{at:8.0f}s  w{who}  {host_of(url):30.30s}  {url[:90]}")
    if len(plan) > show:
        print(f"        ... {len(plan) - show} more (--show N)")
    hosts = collections.Counter(host_of(u) for u in urls)
    print(f"{len(urls)} URLs ({bad} lines ignored), {len(hosts)} hosts, biggest "
          f"{hosts.most_common(3)}; {workers} worker(s): about {total / 3600:.1f} h at "
          f"{DWELL + 2} s a page; gap and one-in-flight-per-host checks OK; "
          f"{len(urls) // restart_every if restart_every else 0} planned browser restarts "
          f"(every {restart_every or 'never'} URLs)")


def tiles(area, count, columns=3):
    """[(left, top, width, height)] for `count` windows in a grid of `columns`, no overlap."""
    left, top, width, height = area
    rows = -(-count // columns)
    cell_w, cell_h = width // columns, height // rows
    return [(left + (i % columns) * cell_w, top + (i // columns) * cell_h, cell_w, cell_h)
            for i in range(count)]


# ------------------------------------------------------------------- rules ---

def classify(url, info):
    """(outcome, detail) for a loaded page before the dwell; ("ok", "") to go on."""
    if info.get("status", 0) >= 400:
        return "skip:http", str(info["status"])
    kind = (info.get("type") or "").lower()
    if "html" not in kind:
        return "skip:not-html", kind
    final = info.get("href") or url
    final_login = LOGIN_PATH.search(urllib.parse.urlsplit(final).path)
    if (bare(host_of(final)) != bare(host_of(url)) and (final_login or info.get("password"))
            or final_login and not LOGIN_PATH.search(urllib.parse.urlsplit(url).path)):
        return "skip:login", final[:100]      # Sent to a login page; the product skips it too.
    if info.get("chars", 0) < MIN_CHARS:
        return "skip:short", str(info.get("chars", 0))
    return "ok", ""


def selftest():
    a = "https://a.test/x"
    page = {"href": a, "type": "text/html", "status": 200, "chars": 900, "password": False}
    assert classify(a, page) == ("ok", "")
    assert classify(a, {**page, "status": 404})[0] == "skip:http"
    assert classify(a, {**page, "type": "application/pdf"})[0] == "skip:not-html"
    assert classify(a, {**page, "chars": 199})[0] == "skip:short"
    assert classify(a, {**page, "href": "https://sso.test/accounts/x"})[0] == "skip:login"
    assert classify(a, {**page, "href": "https://sso.test/y", "password": True})[0] == "skip:login"
    assert classify(a, {**page, "href": "https://sso.test/y"})[0] == "ok"
    assert classify(a, {**page, "href": "https://a.test/login", "password": True})[0] == "skip:login"
    assert classify("https://a.test/login", {**page, "href": "https://a.test/login"})[0] == "ok"
    assert classify(a, {**page, "href": "https://www.a.test/signin"})[0] == "skip:login"
    assert classify(a, {**page, "href": "https://www.a.test/y"})[0] == "ok"
    urls = [f"https://h{i % 3}.test/{i}" for i in range(30)] + ["https://big.test/%d" % i
                                                                 for i in range(5)]
    plan, _ = simulate(urls, per_page=2)                 # asserts the 10 s gap
    assert [u for _, u, _ in plan[:3]] == [urls[0], urls[1], urls[2]]   # hosts take turns
    assert len(plan) == len(set(u for _, u, _ in plan)) == len(urls)
    plan5, total5 = simulate(urls, per_page=12, workers=5)     # asserts gap + one in flight
    assert len({w for _, _, w in plan5}) == 5 and total5 < simulate(urls, 12)[1]
    same = ["https://one.test/%d" % i for i in range(6)] + ["https://two.test/a"]
    assert simulate(same, per_page=12, workers=5)[0][1][1] == "https://two.test/a"
    planner = Planner(["https://one.test/1", "https://one.test/2", "https://two.test/1"])
    assert planner.next(0)[0] == "https://one.test/1"
    assert planner.next(1, {"one.test"})[0] == "https://two.test/1"   # one in flight per host
    assert planner.next(2, {"one.test"})[0] is None and planner.next(11)[0].endswith("/2")
    for count in range(1, 10):
        boxes = tiles((0, 25, 2560, 1415), count)
        for i, (l1, t1, w1, h1) in enumerate(boxes):
            assert l1 >= 0 and l1 + w1 <= 2560 and t1 + h1 <= 1440
            for l2, t2, w2, h2 in boxes[i + 1:]:
                assert l1 + w1 <= l2 or l2 + w2 <= l1 or t1 + h1 <= t2 or t2 + h2 <= t1
    assert tiles((0, 25, 2560, 1415), 6)[0] == (0, 25, 853, 707)
    # resume: the newest row of a URL wins; --retry-failed visits fail:* again, keeps the rows
    rows_ = [{"url": "u1", "outcome": "ok"}, {"url": "u2", "outcome": "fail:timeout"},
             {"url": "u3", "outcome": "skip:http"}, {"url": "u2", "outcome": "fail:load"},
             {"url": "u4", "outcome": "fail:timeout"}, {"url": "u4", "outcome": "ok"}]
    urls_ = ["u1", "u2", "u3", "u4", "u5"]
    assert plan_resume(urls_, rows_) == (["u5"], collections.Counter(
        {"ok": 2, "skip:http": 1, "fail:load": 1}))
    todo_, counts_ = plan_resume(urls_, rows_, True)
    assert todo_ == ["u2", "u5"] and counts_ == collections.Counter({"ok": 2, "skip:http": 1})
    # per-host gap table, back-off on 429/503, recovery after 20 ok in a row
    assert base_gap("news.ycombinator.com") == 30 and base_gap("x.test") == 10
    q = Planner(["https://h.test/%d" % i for i in range(6)] +
                ["https://news.ycombinator.com/%d" % i for i in range(3)])
    assert q.next(0)[0].startswith("https://h.test/") and q.ready["h.test"] == 10
    assert q.next(1)[0].startswith("https://news.ycombinator.com/")
    assert q.ready["news.ycombinator.com"] == 1 + 30            # the table's gap
    q.back_off("h.test", 5)                                      # 429: gap 20, rest 120 s
    assert q.gap("h.test") == 20 and q.cool["h.test"] == 125
    assert q.next(100)[0].startswith("https://news.ycombinator.com/")   # others go on
    assert q.next(126)[0].startswith("https://h.test/") and q.ready["h.test"] == 146
    q.back_off("h.test", 130, retry_after=300)                   # Retry-After wins over 120
    assert q.gap("h.test") == 40 and q.cool["h.test"] == 430
    assert [c[0] for c in q.cooling(200)] == ["h.test"] and q.cooling(431) == []
    for _ in range(5):
        q.back_off("h.test", 0)
    assert q.gap("h.test") == GAP_CAP                            # capped
    q.gaps["h.test"] = 40
    for _ in range(GOOD_RUN - 1):
        q.good("h.test")
    assert q.gap("h.test") == 40
    q.good("h.test")
    assert q.gap("h.test") == 25                                 # 10 + 30 / 2
    q.back_off("h.test", 0)
    q.good("h.test")
    assert q.streak["h.test"] == 1                               # a back-off resets the run
    for _ in range(8 * GOOD_RUN):          # extra 40 s halves to under 1 s in 6 runs
        q.good("h.test")
    assert "h.test" not in q.gaps                                # back to the table's gap
    assert retry_after_seconds("120") == 120 and retry_after_seconds("") == 0
    assert retry_after_seconds("soon") == 0
    assert retry_after_seconds("Thu, 01 Jan 1970 00:10:00 GMT", now=0) == 600
    # health: more than 30 % of a full window of 50
    assert not unhealthy(["fail:timeout"] * 49)                       # window not full
    assert not unhealthy(["fail:timeout"] * 15 + ["ok"] * 35)         # exactly 30 %
    assert unhealthy(["fail:timeout"] * 8 + ["fail:load"] * 8 + ["ok"] * 34)
    assert not unhealthy(["skip:http", "fail:error"] * 25)            # not load failures
    print("selftest OK")


# ------------------------------------------------------------------- store ---

def rows(statement, params=None):
    path = os.path.join(PROFILE, "Default", "Caracol", "memory", "graph")
    args = [RELATE, "query", "--database", path, "--read-only=live", "--mode", "jsonl",
            "--max-rows", "0", "--no-agent-mode"]
    for name, value in (params or {}).items():
        args += ["--param", f"{name}={json.dumps(value)}"]
    result = subprocess.run(args + [statement], capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise CdpError(f"relate: {result.stderr.strip()[:300]}")
    return [json.loads(l) for l in result.stdout.splitlines()
            if l.startswith("{") and "rowCap" not in l]


def store_counts():
    """{"pages", "chunks", "vectors"} or None when the store cannot be read."""
    try:
        chunks = rows("MATCH (c:Chunk) RETURN count(c) AS chunks, count(c.embedding) AS vectors")
        pages = rows("MATCH (p:Page) RETURN count(p) AS pages")
        return {**chunks[0], **pages[0]}
    except (CdpError, OSError, subprocess.TimeoutExpired, IndexError):
        return None


def read_log():
    if not os.path.exists(LOG):
        return []
    with open(LOG) as f:
        return [json.loads(l) for l in f if l.strip().startswith("{")]


def latest_log():
    """The newest row of each URL (the log is append-only; a retry adds a row)."""
    return list({r["url"]: r for r in read_log()}.values())


def plan_resume(urls, rows, retry_failed=False):
    """(todo urls, counts of outcomes of the rows that stay done). A URL is done when it has a
    row; with retry_failed a newest row of "fail:*" does not count."""
    newest = {r["url"]: r for r in rows}
    todo = [u for u in urls if u not in newest or
            (retry_failed and newest[u]["outcome"].startswith("fail:"))]
    again = set(todo)
    return todo, collections.Counter(r["outcome"] for u, r in newest.items() if u not in again)


def unhealthy(recent):
    """True when more than HEALTH_BAD of a full window of outcomes are load failures."""
    bad = sum(o in ("fail:timeout", "fail:load") for o in recent)
    return len(recent) >= HEALTH_WINDOW and bad > HEALTH_BAD * len(recent)


def link_models(source, profile):
    """As 04_intelligence.py: links the sha256-* files of `source` into the profile's
    models folder; returns how many links exist."""
    folder = os.path.join(profile, "Caracol", "models")
    os.makedirs(folder, exist_ok=True)
    if not os.path.isdir(source):
        return 0
    for name in os.listdir(source):
        link = os.path.join(folder, name)
        if name.startswith("sha256-") and not os.path.lexists(link):
            os.symlink(os.path.join(source, name), link)
    return len([n for n in os.listdir(folder) if n.startswith("sha256-")])


def setup_memory(browser, settings, test=True):
    """Models, intelligence, the local embedder, then memory. Raises Stop (fatal) when the
    embedder does not give 768 numbers: a crawl without vectors is worth nothing. With
    test=False (a restart of a browser that passed it) only the status is looked at."""
    if not link_models(MODELS, browser.user_data_dir):
        raise Stop(f"no model files (sha256-*) in {MODELS}: set CARACOL_LLM_MODELS", True)
    settings.must("caracolSetIntelligenceEnabled", True)
    settings.must("caracolSetEmbedProvider", "local-embed")
    if test:
        test = settings.call("caracolTestConnection", "local-embed", timeout=300)
        value = test.get("value") or {}
        if not (test["ok"] and value.get("ok") is True and
                value.get("embed_dimension") == EMBED_DIM):
            raise Stop(f"local-embed does not give {EMBED_DIM} numbers: "
                       f"{json.dumps(test)[:300]}", True)
    settings.must("caracolSetMemoryEnabled", True)
    if not wait_for(lambda: settings.section("memory").get("State") == "ready", 90, 1):
        raise BrowserDied(f"memory not ready: {json.dumps(settings.section('memory'))}")
    embedder = str(settings.section("memory").get("Embedder"))
    if embedder.startswith(("none", "unavailable")):
        raise Stop(f"the embedder is not available: {embedder}", True)


# ------------------------------------------------------------------- crawl ---

class BrowserDied(Exception):
    pass


class Stop(Exception):
    def __init__(self, message, fatal=False):
        super().__init__(message)
        self.fatal = fatal      # a failure of the run, not a planned stop


class Bus:
    """Many commands in flight on the browser's one DevTools connection. cdp.Browser.send
    waits for ONE answer and drops the others, so while workers run only this class sends."""

    def __init__(self, browser):
        self.browser = browser
        self.results = {}
        self.abandoned = set()
        self.retry_after = {}       # session -> Retry-After seconds of its last document

    def send(self, method, params=None, session=None):
        b = self.browser
        message = {"id": b.next_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        b.next_id += 1
        b.ws.send(json.dumps(message))
        return message["id"]

    def pump(self, timeout=0.01):
        """Reads what has arrived; waits up to `timeout` for the first message."""
        if self.browser.process.poll() is not None:
            raise ConnectionError("the browser process ended")
        while True:
            text = self.browser.ws.recv(timeout)
            if text is None:
                return
            timeout = 0.01
            answer = json.loads(text)
            if "id" in answer and answer["id"] not in self.abandoned:
                self.results[answer["id"]] = answer
            self.abandoned.discard(answer.get("id"))
            if answer.get("method") == "Network.responseReceived" and \
                    answer["params"].get("type") == "Document":
                headers = {k.lower(): v for k, v in
                           answer["params"]["response"].get("headers", {}).items()}
                self.retry_after[answer.get("sessionId")] = \
                    retry_after_seconds(headers.get("retry-after", ""))

    def abandon(self, number):
        if self.results.pop(number, None) is None:
            self.abandoned.add(number)

    def ask(self, method, params=None, session=None, timeout=30):
        """Sends and waits for this answer only; the others stay in `results`."""
        number = self.send(method, params, session)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(0.2)
            answer = self.results.pop(number, None)
            if answer:
                if "error" in answer:
                    raise CdpError(f"{method}: {answer['error'].get('message')}")
                return answer.get("result", {})
        self.abandon(number)
        raise CdpError(f"{method}: no answer in {timeout} s")

    def evaluate(self, session, expression, timeout=30):
        result = self.ask("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                               "returnByValue": True}, session, timeout)
        if "exceptionDetails" in result:
            raise CdpError("JS exception")
        return result["result"].get("value")


def value_of(answer):
    """The value of a Runtime.evaluate answer; None for an error or an exception."""
    if not answer or "error" in answer or "exceptionDetails" in answer.get("result", {}):
        return None
    return answer.get("result", {}).get("result", {}).get("value")


EVAL = "Runtime.evaluate"


class Worker:
    """One window with one tab, and the state of the page it loads. States: idle, nav (waits
    for Page.navigate), wait (before the next readyState poll), ready (waits for readyState),
    info (page facts), vis0 (visible before the dwell?), dwell, vis1 (visible after it?)."""

    def __init__(self, number, page, window):
        self.number, self.page, self.window = number, page, window
        self.bounds = None
        self.state, self.url, self.pending = "idle", None, None
        self.started = self.sent = self.at = 0.0
        self.info, self.retiled = None, False


class Crawl:
    def __init__(self, report, urls, workers=1, restart_every=RESTART_URLS, retry_failed=False):
        self.report = report
        todo, self.counts = plan_resume(urls, latest_log(), retry_failed)
        done = len(urls) - len(todo)
        self.total = len(urls)
        self.planner = Planner(todo)
        self.restart_every = restart_every
        self.recent = collections.deque(maxlen=HEALTH_WINDOW)   # outcomes since the browser start
        self.since_restart = 0
        self.last_note = 0.0
        self.restarting = None  # why the browser is to be started again, once the URLs in flight end
        self.tested = False     # the embedder test has passed in this run
        self.stored = None
        self.guarded = False    # the vectors guard has passed
        self.processed = 0      # URLs of this run
        self.started = self.last_record = time.time()
        self.deaths = 0         # in a row
        self.restarts = 0
        self.workers_n = workers
        self.busy = set()       # hosts with a request in flight
        self.per_worker = collections.Counter()
        self.worker_seconds = collections.Counter()
        self.hold = False       # the indexing queue is full: no new URL
        self.file = open(LOG, "a")
        report.info(f"{done} URLs already logged{' (failed ones will be retried)' if retry_failed else ''}"
                    f", {len(todo)} to visit, {self.total} in all; {workers} worker(s); "
                    f"browser restart every {restart_every or 'never'} URLs; profile {PROFILE}")

    def done(self):
        return sum(self.counts.values())

    def record(self, url, outcome, detail="", info=None, started=None, worker=0):
        info = info or {}
        rec = {"url": url, "final_url": info.get("href", url), "status": info.get("status", 0),
               "title": (info.get("title") or "")[:200], "chars": info.get("chars", 0),
               "outcome": outcome, "seconds": round(time.time() - (started or time.time()), 1),
               "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "worker": worker}
        if detail:
            rec["detail"] = detail[:200]
        self.file.write(json.dumps(rec) + "\n")
        self.file.flush()
        os.fsync(self.file.fileno())
        self.counts[outcome] += 1
        self.processed += 1
        self.since_restart += 1
        self.recent.append(outcome)
        self.last_record = time.time()
        self.per_worker[worker] += 1
        self.worker_seconds[worker] += rec["seconds"]
        return rec

    # ---- the workers: no thread, one state machine each, stepped by the main loop

    def finish(self, w, outcome, detail="", visible_retile=False):
        if visible_retile:
            self.retile(w)
        self.record(w.url, outcome, detail, w.info, w.started, w.number)
        host = host_of(w.url)
        if outcome.startswith("fail:http-"):
            self.planner.back_off(host, time.time(), self.bus.retry_after.get(w.page.session, 0))
            self.report.info(f"{host} answered {outcome[10:]}: cooldown "
                             f"{max(self.planner.cool[host] - time.time(), 0):.0f} s, gap now "
                             f"{self.planner.gap(host):.0f} s")
        elif outcome == "ok":
            self.planner.good(host)
        self.busy.discard(host)
        w.state, w.url, w.pending = "idle", None, None
        if outcome != "fail:browser-died":
            self.deaths = 0

    def retile(self, w):
        try:
            self.bus.ask("Browser.setWindowBounds", {"windowId": w.window, "bounds": {
                "windowState": "normal", **dict(zip(("left", "top", "width", "height"),
                                                    w.bounds))}})
            self.bus.send("Page.bringToFront", session=w.page.session)
        except CdpError:
            pass

    def call(self, w, method, params, state):
        w.pending, w.sent, w.state = self.bus.send(method, params, w.page.session), \
            time.time(), state

    def unstick(self, w):
        for method, params in (("Page.stopLoading", {}),
                               ("Page.handleJavaScriptDialog", {"accept": True})):
            self.bus.abandon(self.bus.send(method, params, w.page.session))

    def step(self, w, now):
        if w.state == "idle":
            if self.hold or not self.go:
                return
            url, _ = self.planner.next(now, self.busy)
            if url is None:
                return
            w.url, w.started, w.retiled, w.info = url, now, False, None
            self.busy.add(host_of(url))
            self.bus.retry_after.pop(w.page.session, None)
            self.call(w, "Page.navigate", {"url": url}, "nav")
            return
        answer = None
        if w.pending is not None:
            answer = self.bus.results.pop(w.pending, None)
            limit = LOAD_TIMEOUT if w.state == "nav" else 10
            if answer is None:
                if now - w.sent <= limit:
                    return
                self.bus.abandon(w.pending)
                answer = {"error": {"message": f"no answer in {limit} s"}}
            w.pending = None
        if w.state in ("nav", "wait", "ready", "info") and now - w.started > LOAD_TIMEOUT:
            self.unstick(w)
            return self.finish(w, "fail:timeout", f"not loaded in {LOAD_TIMEOUT} s")
        state = w.state
        if state == "nav":
            result = (answer or {}).get("result", {})
            if "error" in answer:
                return self.finish(w, "fail:load", answer["error"].get("message", ""))
            if result.get("errorText"):
                return self.finish(w, "fail:load", result["errorText"])
            if "loaderId" not in result:
                return self.finish(w, "fail:no-navigation", "download denied or same document")
            w.state, w.at = "wait", now
        elif state == "wait":
            if now >= w.at:
                self.call(w, EVAL, {"expression": "document.readyState",
                                    "returnByValue": True}, "ready")
        elif state == "ready":
            if value_of(answer) == "complete":
                self.call(w, EVAL, {"expression": INFO_JS, "returnByValue": True}, "info")
            else:
                w.state, w.at = "wait", now + 0.5       # also while the old document goes
        elif state == "info":
            w.info = value_of(answer)
            if not w.info:
                return self.finish(w, "fail:error", "no page facts")
            if w.info.get("status") in (429, 503):
                return self.finish(w, f"fail:http-{w.info['status']}", "asked to slow down")
            outcome, detail = classify(w.url, w.info)
            if outcome != "ok":
                return self.finish(w, outcome, detail)
            self.call(w, EVAL, {"expression": "document.visibilityState",
                                "returnByValue": True}, "vis0")
        elif state == "vis0":
            if value_of(answer) == "visible":
                w.state, w.at = "dwell", now + DWELL
            elif not w.retiled:
                w.retiled = True        # Covered or hidden: tile this window again, ask again.
                self.retile(w)
                self.call(w, EVAL, {"expression": "document.visibilityState",
                                    "returnByValue": True}, "vis0")
            else:
                self.finish(w, "fail:not-visible", "the window was hidden before the dwell")
        elif state == "dwell":
            if now >= w.at:
                self.call(w, EVAL, {"expression": "document.visibilityState",
                                    "returnByValue": True}, "vis1")
        elif state == "vis1":
            if value_of(answer) == "visible":
                self.finish(w, "ok")
            else:
                self.finish(w, "fail:not-visible", "the window was hidden in the dwell", True)

    # ---- the main loop's other duties

    def memory(self):
        state = self.bus.evaluate(self.settings_session, SEND % ('"caracolGetState"', "[]"))
        return ((state.get("value") or {}).get("sections", {}).get("memory", {})
                .get("rows", {}))

    def housekeeping(self, now):
        """Every 5 s: memory still ready; the indexing queue (64 pages at most) not full, or no
        new URL until it is (a slow embedder would drop pages); no stray tab or popup."""
        self.next_housekeeping = now + 5
        memory = self.memory()
        if memory.get("State") != "ready":
            raise Stop(f"memory is not ready: {json.dumps(memory)[:300]}")
        queued = memory.get("Queued pages", 0)
        if queued >= QUEUE_HIGH and not self.hold:
            self.hold = True
            self.held_since = now
        elif queued <= QUEUE_OK and self.hold:
            self.hold = False
            self.report.info(f"indexing queue down to {queued}; going on")
        elif self.hold and now - self.held_since > 60:
            self.held_since = now
            self.report.info(f"indexing queue {queued}: waiting for the embedder")
        mine = {w.page.target for w in self.workers} | {self.settings_target}
        for target in self.bus.ask("Target.getTargets")["targetInfos"]:
            if target["type"] == "page" and target["targetId"] not in mine:
                self.bus.abandon(self.bus.send("Target.closeTarget",
                                               {"targetId": target["targetId"]}))

    def cooldowns(self):
        cool = self.planner.cooling(time.time())
        return ("; cooldowns " + ", ".join(f"{h} {left:.0f} s (gap {gap:.0f} s)"
                                           for h, left, gap in cool)) if cool else ""

    def rates(self, final=False):
        """Pages per minute from the first URL; at the end up to the last one (not the wait
        for the vectors)."""
        minutes = max(((self.last_record if final else time.time()) - self.started) / 60, 1e-9)
        per = " ".join(f"w{w.number} {self.per_worker[w.number] / minutes:.1f}"
                       for w in self.workers)
        return f"{self.processed / minutes:.1f} pages/min (per worker: {per})"

    def progress(self):
        counts = store_counts()
        if counts:
            self.stored = counts
        skipped = {k: v for k, v in sorted(self.counts.items()) if k != "ok"}
        eta = self.planner.left * (time.time() - self.started) / max(self.processed, 1)
        self.report.info(
            f"PROGRESS {time.strftime('%H:%M')}: {self.done()}/{self.total} done, stored "
            f"{json.dumps(self.stored) if self.stored else 'unknown'} (pages/chunks/vectors), ok "
            f"{self.counts['ok']}, other {json.dumps(skipped)}, {self.rates()}, ETA "
            f"{eta / 3600:.1f} h{self.cooldowns()}")
        if counts and (counts["pages"] >= PAGE_CAP or counts["chunks"] >= CHUNK_CAP):
            raise Stop(f"the store reached the stop point (pages {counts['pages']}/{PAGE_CAP}, "
                       f"chunks {counts['chunks']}/{CHUNK_CAP}). Stopped on purpose, before "
                       "retention deletes pages. Resume with an app with larger caps and "
                       "CARACOL_PAGE_CAP / CARACOL_CHUNK_CAP set to them.")

    def guard(self):
        """After GUARD_PAGES stored pages: vectors must appear (the embedder works)."""
        counts = store_counts()
        if counts and counts["vectors"] > 0:
            self.guarded = True
            return
        if self.counts["ok"] < GUARD_PAGES:
            return
        if not wait_for(lambda: (store_counts() or {}).get("pages", 0) >= GUARD_PAGES, 120, 5):
            return                  # not stored yet; ask again later
        self.report.info(f"guard: {GUARD_PAGES} pages stored; waiting up to {GUARD_WAIT} s "
                         "for the first vectors")
        if not wait_for(lambda: (store_counts() or {}).get("vectors", 0) > 0, GUARD_WAIT, 5):
            raise Stop(f"guard: {GUARD_PAGES} pages are stored but after {GUARD_WAIT} s the "
                       f"store has no vector: {json.dumps(store_counts())}. The embedder does "
                       "not work; stopped.", True)
        self.guarded = True
        self.report.info(f"guard passed: {json.dumps(store_counts())}")

    # ---- one browser

    def open_windows(self, browser, settings):
        """The settings tab keeps the first window (last grid cell); each worker gets a new
        window with one tab; all tiled on the screen without overlap."""
        for target in browser.targets():          # The first tab (about:blank) goes.
            if target["type"] == "page" and target["targetId"] != settings.page.target:
                browser.send("Target.closeTarget", {"targetId": target["targetId"]})
        area = settings.page.evaluate("[screen.availLeft, screen.availTop, screen.availWidth, "
                                      "screen.availHeight]")
        boxes = tiles(area, self.workers_n + 1)
        self.workers = []
        for number in range(self.workers_n):
            page = browser.new_page("about:blank", new_window=True)
            browser.send("Network.enable", session=page.session)   # for Retry-After
            window = browser.send("Browser.getWindowForTarget",
                                  {"targetId": page.target})["windowId"]
            self.workers.append(Worker(number, page, window))
            self.workers[-1].bounds = boxes[number]
        last = browser.send("Browser.getWindowForTarget",
                            {"targetId": settings.page.target})["windowId"]
        for window, box in [(w.window, w.bounds) for w in self.workers] + [(last, boxes[-1])]:
            browser.send("Browser.setWindowBounds", {"windowId": window, "bounds": {
                "windowState": "normal", **dict(zip(("left", "top", "width", "height"), box))}})
        for w in self.workers:
            browser.send("Page.bringToFront", session=w.page.session)
        time.sleep(1)
        for w in self.workers:
            state = w.page.evaluate("document.visibilityState")
            now = browser.send("Browser.getWindowBounds", {"windowId": w.window})["bounds"]
            self.report.info(f"window of worker {w.number}: wanted {w.bounds}, got "
                             f"{now['left']},{now['top']} {now['width']}x{now['height']} "
                             f"{now['windowState']}; visibility {state}")

    def session(self):
        try:
            os.remove(os.path.join(PROFILE, "DevToolsActivePort"))   # A stale port.
        except FileNotFoundError:
            pass
        with Browser(user_data_dir=PROFILE) as browser:
            settings = Settings(browser)
            setup_memory(browser, settings, test=not self.tested)
            self.tested = True
            browser.send("Browser.setDownloadBehavior", {"behavior": "deny"})  # Every window.
            self.open_windows(browser, settings)
            self.busy.clear()
            self.recent.clear()
            self.since_restart, self.restarting = 0, None
            self.settings_session, self.settings_target = (settings.page.session,
                                                           settings.page.target)
            self.bus, self.go, self.hold = Bus(browser), True, False
            self.next_housekeeping = self.next_progress = 0
            self.next_progress = (self.processed // 100 + 1) * 100
            self.progress()
            self.guard()
            self.started = time.time()
            try:
                reason = self.loop()
            except (ConnectionError, OSError, CdpError) as error:
                for w in self.workers:            # The pages that were in flight are lost.
                    if w.state != "idle":
                        self.finish(w, "fail:browser-died", str(error))
                raise BrowserDied(str(error))
            if reason:      # A planned restart: the pages in the queue must reach the store.
                self.report.info(f"RESTART the browser ({reason}); {self.done()}/{self.total} "
                                 f"done, {self.rates()}")
                wait_for(lambda: self.memory().get("Queued pages", 0) == 0, 300, 5)
                time.sleep(2)
                return "restart"
            # Closing the browser now would lose the pages that wait for their vectors.
            wait_for(lambda: self.memory().get("Queued pages", 0) == 0 and
                     (lambda c: c and c["vectors"] == c["chunks"])(store_counts()), 900, 5)
            time.sleep(5)
            return "done"

    def loop(self):
        while True:
            self.bus.pump(0.5)
            now = time.time()
            for w in self.workers:
                self.step(w, now)
            idle = all(w.state == "idle" for w in self.workers)
            if now >= self.next_housekeeping:
                self.housekeeping(now)
            if self.processed >= self.next_progress:
                self.next_progress = (self.processed // 100 + 1) * 100
                self.progress()
            # From GUARD_PAGES ok pages on: no new URL until the vectors are seen.
            self.go = (self.guarded or self.counts["ok"] < GUARD_PAGES) and not self.restarting
            if not self.go and idle and not self.restarting:
                self.guard()
                self.go = self.guarded
            if idle and not self.planner.left:
                return None
            if idle and now - self.last_note > 60 and self.planner.cooling(now):
                self.last_note = now      # Only cooling hosts are left: the workers wait.
                self.report.info(f"waiting{self.cooldowns()}")
            if not self.restarting:
                if self.restart_every and self.since_restart >= self.restart_every:
                    self.restarting = f"planned, {self.since_restart} URLs since the start"
                elif unhealthy(self.recent):
                    bad = sum(o in ("fail:timeout", "fail:load") for o in self.recent)
                    self.restarting = (f"health: {bad} of the last {len(self.recent)} URLs "
                                       "were timeouts or load failures")
            if self.restarting and idle:
                return self.restarting      # The URLs in flight have ended.

    def run(self):
        while self.planner.left:
            try:
                if self.session() == "done":
                    break
            except Stop as stop:
                self.report.info(f"STOP: {stop}")
                if stop.fatal:
                    self.report.check("the crawl could run (setup and vector guard)", False,
                                      str(stop))
                break
            except (BrowserDied, CdpError, ConnectionError, OSError) as error:
                self.deaths += 1
                close_all()
                self.report.info(f"the browser died ({error}); deaths in a row {self.deaths}")
                if self.deaths >= DEATHS_IN_A_ROW:
                    self.report.check(f"the browser stays up ({DEATHS_IN_A_ROW} deaths in a "
                                      "row: stopped; look at <profile>/browser-stderr.log)",
                                      False)
                    return
                if self.restarts >= 1 + self.processed // RESTART_EVERY:
                    self.report.check("the browser stays up (a restart is allowed once per "
                                      f"{RESTART_EVERY} URLs; stopped)", False)
                    return
                self.restarts += 1
        self.progress_final()

    def progress_final(self):
        counts = store_counts()
        self.report.info(f"END: {self.done()}/{self.total} done, {self.planner.left} left, "
                         f"store {json.dumps(counts)}, outcomes {json.dumps(dict(self.counts))}")
        self.report.info(f"END: {self.rates(True)}; seconds per page per worker: " + ", ".join(
            f"w{n} {self.worker_seconds[n] / max(self.per_worker[n], 1):.1f}"
            for n in sorted(self.per_worker)))


def crawl(report, args):
    os.environ["CARACOL_HEADED"] = "1"     # Dwell counts only visible time.
    urls, bad = read_input(args.input)
    urls = urls[:args.limit] if args.limit else urls
    os.makedirs(PROFILE, exist_ok=True)
    report.info(f"{len(urls)} URLs in {args.input} ({bad} lines ignored)")
    try:
        Crawl(report, urls, args.workers, args.restart_every, args.retry_failed).run()
    except KeyboardInterrupt:
        report.info("interrupted; run the same command again to go on")
        close_all()


# ------------------------------------------------------------------ report ---

STOP_WORDS = set("""about after again also and are because been before being best both but can
com could does done each from give good have here how into its just like make more most much
new not now off one only other our out over page pages per see site some such than that the
their them then there these they this those too two use using very was way were what when
where which while who why will with without would you your www http https home index
official welcome online free news get all any top hacker lobsters youtube reddit""".split())


def title_words(titles, n=10):
    words = collections.Counter()
    for title in titles:
        words.update(set(w for w in re.findall(r"[a-z]{4,}", (title or "").lower())
                         if w not in STOP_WORDS))
    return [w for w, _ in words.most_common(n)]


def full_text(word):
    return rows("MATCH (c:Chunk) SEARCH c IN (FULLTEXT INDEX chunk_text FOR $q LIMIT 60) "
                "SCORE AS s MATCH (p:Page)-[:HAS_CHUNK]->(c) WITH p, max(s) AS s "
                "RETURN p.url AS url, p.title AS title, s ORDER BY s DESC, url LIMIT 3",
                {"q": word})


def cell(text, n=90):
    return (text or "").replace("|", "\\|").replace("\n", " ")[:n]


def report_md(report, args):
    log = latest_log()
    counts = store_counts()
    pages = rows("MATCH (p:Page) RETURN p.url AS url, p.title AS title") if counts else []
    outcomes = collections.Counter(r["outcome"] for r in log)
    visited = collections.Counter(host_of(r["url"]) for r in log)
    stored = collections.Counter(host_of(p["url"]) for p in pages)
    seconds = [r["seconds"] for r in log]
    ok_seconds = [r["seconds"] for r in log if r["outcome"] == "ok"]
    words = title_words(p["title"] for p in pages)
    out = ["# History crawl: what Caracol's memory holds\n",
           f"Profile `{PROFILE}`, log `{LOG}`, written {time.strftime('%Y-%m-%d %H:%M')}. "
           "Store read with `relate --read-only=live`.\n",
           "## Totals\n", "| | count |", "|---|---|",
           f"| URLs visited (logged) | {len(log)} |",
           f"| pages in the store | {counts['pages'] if counts else 'unreadable'} |",
           f"| chunks / with vector | {counts['chunks'] if counts else '?'} / "
           f"{counts['vectors'] if counts else '?'} |",
           f"| visited and dwelled (outcome ok) | {outcomes['ok']} |"]
    for outcome, n in sorted(outcomes.items()):
        if outcome != "ok":
            kind = "skipped" if outcome.startswith("skip") else "failed"
            details = collections.Counter(r.get("detail", "") for r in log
                                          if r["outcome"] == outcome)
            top = ", ".join(f"{cell(d, 40)} ×{c}" for d, c in details.most_common(3) if d)
            out.append(f"| {kind}: {outcome.split(':', 1)[1]} | {n}"
                       f"{f' (e.g. {top})' if top else ''} |")
    out += ["\nOK pages do not all reach the store: the product skips denylisted hosts, "
            "secret-looking URLs and login paths on its own, and a page whose text is "
            "extracted differently can be shorter than 200 characters.\n",
            "## Time per page\n", "| | seconds |", "|---|---|"]
    if seconds:
        ordered = sorted(seconds)
        out += [f"| average, all URLs | {statistics.mean(seconds):.1f} |",
                f"| average, ok pages | {statistics.mean(ok_seconds) if ok_seconds else 0:.1f} |",
                f"| median / 90th percentile / max | {statistics.median(seconds):.1f} / "
                f"{ordered[int(len(ordered) * 0.9) - 1]:.1f} / {max(seconds):.1f} |",
                f"| total | {sum(seconds):.0f} ({sum(seconds) / 3600:.1f} h) |"]
    out += ["\n## Top 30 hosts (by visits)\n", "| host | visited | stored |", "|---|---|---|"]
    for h, n in visited.most_common(30):
        out.append(f"| {h} | {n} | {stored[h]} |")
    out += ["\n## Sample searches\n",
            f"Topics: the most frequent title words of stored pages: {', '.join(words)}.\n",
            "### Full text (chunk_text index, top 3 pages)\n"]
    for word in words[:5]:
        try:
            found = full_text(word)
        except (CdpError, OSError, subprocess.TimeoutExpired) as error:
            found = []
            out.append(f"- `{word}`: query failed: {error}")
            continue
        out.append(f"- `{word}`: " + ("; ".join(
            f"[{cell(r['title'])}]({r['url']}) ({r['s']:.2f})" for r in found) or "no hits"))
    out.append("\n### By meaning (settings page search `caracolSearchMemory`, vector + text, "
               "top 3)\n")
    if args.no_browser or not words[5:10]:
        out.append("not run (--no-browser, or too few title words).")
    else:
        try:
            with Browser(user_data_dir=PROFILE) as browser:
                settings = Settings(browser)
                setup_memory(browser, settings)
                out.append(f"Embedder: {settings.section('memory').get('Embedder')}\n")
                for word in words[5:10]:
                    answer = settings.call("caracolSearchMemory", word, None, None, timeout=90)
                    found = answer["value"][:3] if answer["ok"] else []
                    out.append(f"- `{word}`: " + ("; ".join(
                        f"[{cell(r['title'])}]({r['url']})" for r in found)
                        or ("no hits" if answer["ok"] else f"failed: {answer['error']}")))
        except (CdpError, ConnectionError, OSError, SystemExit, Stop, BrowserDied) as error:
            out.append(f"not run: the browser did not start or answer ({error}); is a crawl "
                       "running in this profile?")
    with open(args.out, "w") as f:
        f.write("\n".join(out) + "\n")
    report.info(f"wrote {args.out}")


def verify(report, args):
    """Every ok page of the log is stored with a vector on each chunk; a search by meaning
    for the title of a few of them finds the page in the top 5."""
    ok = {}
    for r in latest_log():
        if r["outcome"] == "ok":
            ok[r["url"]] = r
    if not report.check("the log has ok pages", ok, LOG):
        return
    stored = {r["url"]: r for r in rows(
        "MATCH (p:Page) OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) RETURN p.url AS url, "
        "p.title AS title, count(c) AS chunks, count(c.embedding) AS vectors")}
    found = {}
    for url, r in ok.items():
        keys = [k for k in (url.split("#")[0], r["final_url"].split("#")[0]) if k in stored]
        found[url] = stored[keys[0]] if keys else None
    quiet = len(ok) > 50        # a line per page up to 50 pages, then the failures only
    bad = 0
    for url, row in found.items():
        good = bool(row) and row["chunks"] > 0 and row["vectors"] == row["chunks"]
        bad += not good
        if good and quiet:
            continue
        report.check(f"stored with a vector on every chunk: {url[:80]}", good,
                     "not in the store" if not row else f"{row['chunks']} chunks, "
                     f"{row['vectors']} vectors")
    if quiet:
        report.check(f"all {len(ok)} ok pages are stored with all vectors", not bad,
                     f"{bad} not")
    counts = store_counts()
    report.info(f"store: {json.dumps(counts)}; log: {len(ok)} ok pages")
    # Titles that are distinct in the store and long enough to mean something.
    titles = collections.Counter(r["title"] for r in stored.values())
    picks = [u for u, row in found.items() if row and row["chunks"] and
             len(row["title"] or "") >= 15 and titles[row["title"]] == 1]
    k = min(args.samples, len(picks))
    picks = [picks[i * (len(picks) - 1) // max(k - 1, 1)] for i in range(k)]
    report.check("there are pages with a distinct title to search for", picks)
    if not picks:
        return
    with Browser(user_data_dir=PROFILE) as browser:
        settings = Settings(browser)
        setup_memory(browser, settings)
        report.info("embedder: " + str(settings.section("memory").get("Embedder")))
        for url in picks:
            title = found[url]["title"]
            answer = settings.call("caracolSearchMemory", title, None, None, timeout=120)
            top = [r["url"] for r in answer["value"][:5]] if answer["ok"] else []
            report.check(f"search by meaning for {title[:60]!r} finds the page in the top 5",
                         found_in(top, url, found[url]), f"{answer.get('error', '')} {top}")


def found_in(top, url, row):
    return any(u in (url.split("#")[0], row and row["url"]) for u in top) if row else False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("crawl")
    c.add_argument("--dry-run", action="store_true")
    c.add_argument("--input", default=INPUT)
    c.add_argument("--show", type=int, default=200)
    c.add_argument("--limit", type=int, default=0, help="visit only the first N URLs")
    c.add_argument("--workers", type=int, default=1, help="windows with one tab each")
    c.add_argument("--restart-every", type=int, default=RESTART_URLS,
                   help="start the browser again after this many URLs (0 = never)")
    c.add_argument("--retry-failed", action="store_true",
                   help="visit again the URLs whose newest log row is fail:*")
    r = sub.add_parser("report")
    r.add_argument("--no-browser", action="store_true")
    r.add_argument("--out", default=REPORT)
    v = sub.add_parser("verify")
    v.add_argument("--samples", type=int, default=3)
    sub.add_parser("selftest")
    args = parser.parse_args()
    if args.command == "selftest":
        selftest()
    elif args.command == "crawl" and args.dry_run:
        urls, bad = read_input(args.input)
        dry_run(urls[:args.limit] if args.limit else urls, bad, args.show, args.workers,
                args.restart_every)
    else:
        report = Report("13 history crawl")
        {"crawl": crawl, "report": report_md, "verify": verify}[args.command](report, args)
        report.finish()
