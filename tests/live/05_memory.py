#!/usr/bin/env python3
"""Check 5, memory: eight fixed local pages are indexed after a dwell and found
by a paraphrase and with a time filter; a private window, a denylisted host
and a login-path page leave nothing in the store.

From train 4 also the graph model: CAME_FROM (link in the same tab, link in a
new tab), none for typed and back/forward, NEXT in the tab's order, a short
visit stored as Visit + Page without chunks (contracts/memory_store.md §3).

Plan: Phase 7 "Verify"; acceptance item 3 (in small).

From train 6 (unified plan) relate runs inside the browser, as a C library
(librelate_ffi.dylib in the framework's Libraries). So the check also proves:
no `relate` process runs below the browser and no listening port is added
when memory starts; the store opens (State ready) and searches; an outside
reader (`~/.local/bin/relate ... --read-only=live`, caracol/helpers/memory-lab/
AGENTS.md; no relate binary is bundled any more) sees pages that arrive while the
browser holds the store; after memory is turned off the browser has released
the writer lease (an outside writable open works).
Environment: RELATE (default ~/.local/bin/relate).

Needs Ollama with nomic-embed-text for the paraphrase search; without it the
paraphrase check is SKIP and a keyword search is tested.
Environment: OLLAMA, EMBED_MODEL as in 04_intelligence.py.
"""
import json
import os
import re
import subprocess
import time
import urllib.request

from cdp import (Browser, CdpError, Report, Settings, helpers_dir, serve_pages,
                 wait_for)

OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
DWELL = 8      # kMinDwell, seconds of visible time.

FILL = (" This paragraph only makes the page long enough for the indexer, which"
        " skips the text of pages under two hundred bytes. It says nothing new.")
PAGES = {
    "/whales.html": ("Humpback whale songs",
        "Humpback whales sing long, structured songs. All the males of one population "
        "sing nearly the same song, and a new song can pass from one population to "
        "the next across a whole ocean basin within a few seasons."),
    "/homeoffice.html": ("Home office deduction for the self-employed",
        "If you work for yourself and use one room of your home regularly and only "
        "for business, the tax rules let you deduct a share of rent, utilities and "
        "insurance, by the simplified method or by actual expenses."),
    "/sourdough.html": ("Keeping a sourdough starter",
        "Feed the starter with equal weights of flour and water once a day at room "
        "temperature. A ripe starter doubles in four to six hours, smells sour and "
        "fruity, and floats when a spoonful is dropped in water."),
    "/lifetimes.html": ("Rust lifetimes",
        "A lifetime names the region of code in which a reference is valid. The "
        "borrow checker compares lifetimes and rejects a program in which a "
        "reference could be used after the value it points to was dropped."),
    "/bees.html": ("The waggle dance of honeybees",
        "A forager that found nectar runs a figure of eight on the comb. The angle of "
        "the straight run against gravity gives the direction relative to the sun, "
        "and its duration gives the distance to the flowers."),
    "/kyoto.html": ("Three days in Kyoto",
        "Start early at Fushimi Inari before the crowds, walk the Philosopher's Path "
        "to Ginkaku-ji, and keep an afternoon for the moss garden of Saiho-ji, which "
        "needs a reservation by post."),
    "/bicycle.html": ("Adjusting a rear derailleur",
        "Set the high limit screw so the chain sits on the smallest sprocket without "
        "noise, then take up cable slack with the barrel adjuster until each click of "
        "the shifter moves the chain exactly one sprocket."),
    "/volcano.html": ("Why some volcanoes explode",
        "Magma rich in silica is viscous and holds its dissolved gas. When it rises "
        "the gas cannot escape gently, the pressure breaks the magma into ash, and "
        "the eruption is explosive rather than a quiet lava flow."),
}
# Pages that must leave nothing. Each has a word found nowhere else.
EXCLUDED = {
    "/private.html": ("Private window page", "The marker of this page is zorblatt"
                      "private. It was opened in an off-the-record window only."),
    "/denied.html": ("Denylisted host page", "The marker of this page is zorblatt"
                     "denied. It is served on a host that is on the denylist."),
    "/login/account.html": ("Sign in to your account", "The marker of this page is "
                            "zorblattlogin. Its path has the segment login."),
}
MARKERS = ["zorblattprivate", "zorblattdenied", "zorblattlogin"]


def graph_page(title, links=""):
    return ("<!doctype html><html><head><meta charset=utf-8><title>%s</title></head>"
            "<body><h1>%s</h1><p>%s</p><p>This page belongs to the graph test of the "
            "memory check.%s</p></body></html>" % (title, title, links, FILL))


# Pages for the graph model (train 4): who came from whom, and the tab's order.
GRAPH = {
    "/g/a.html": graph_page("Graph A", '<a id="to-b" href="/g/b.html">to B</a>'),
    "/g/b.html": graph_page(
        "Graph B", '<a id="to-c" href="/g/c.html" target="_blank">to C, new tab</a>'),
    "/g/c.html": graph_page("Graph C"),
    "/g/typed.html": graph_page("Graph typed"),
    "/g/short.html": graph_page("Graph short"),
}
SHORT = 3     # seconds of a short visit (kMinDwell is 8)
# The graph-model section needs train 4 or later: CARACOL_05_GRAPH=0 leaves it out.
GRAPH_CHECKS = os.environ.get("CARACOL_05_GRAPH", "1") == "1"
PARAPHRASES = [  # (question with no key word of the page, expected path)
    ("ocean mammals whose melodies spread between groups", "/whales.html"),
    ("can I write off part of my apartment if I freelance", "/homeoffice.html"),
]
KEYWORDS = [("derailleur", "/bicycle.html"), ("sourdough starter", "/sourdough.html")]


def listeners(browser):
    """{(pid, address, port)} of TCP listeners of the browser and its children,
    without the DevTools port the test itself opened."""
    found = set()
    for pid in [browser.pid] + browser.children():
        out = subprocess.run(["/usr/sbin/lsof", "-b", "-w", "-nP", "-a", "-p", str(pid),
                              "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True,
                             timeout=15).stdout
        for line in out.splitlines()[1:]:
            match = re.search(r"TCP (\S+):(\d+) \(LISTEN\)", line)
            if match and int(match.group(2)) != browser.port:
                found.add((pid, match.group(1), int(match.group(2))))
    return found


def embedder_available():
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
            names = [m["name"] for m in json.load(r)["models"]]
        return any(n == EMBED_MODEL or n.startswith(EMBED_MODEL + ":") for n in names)
    except OSError:
        return False


class Store:
    """Reads the profile's graph beside the running browser."""

    def __init__(self, relate, path):
        self.relate = relate
        self.path = path

    def rows(self, statement):
        result = subprocess.run(
            [self.relate, "query", "--database", self.path, "--read-only=live",
             "--mode", "jsonl", "--max-rows", "500", "--no-agent-mode", statement],
            capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise CdpError(f"relate query failed ({result.returncode}): "
                           f"{result.stderr.strip()[:300]}")
        rows = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("{"):
                row = json.loads(line)
                if "rowCap" not in row:
                    rows.append(row)
        return rows

    def urls(self):
        try:
            return sorted(r["url"] for r in self.rows(
                "MATCH (p:Page) RETURN p.url AS url"))
        except (CdpError, OSError, subprocess.TimeoutExpired):
            return []     # The store does not exist yet.


report = Report("05 memory")
pages = {path: (title, text + FILL) for path, (title, text) in PAGES.items()}
pages.update({path: (title, text + FILL) for path, (title, text) in EXCLUDED.items()})
pages.update(GRAPH)
pages["/late.html"] = ("Late page", "Staggering mongoose navigation. This page arrives "
                       "after the first reads, to show that the outside reader sees "
                       "new commits." + FILL)
base, server = serve_pages(pages)
port = base.rsplit(":", 1)[1]
denied_base = f"http://localhost:{port}"      # Same server, another host name.
with_embedder = embedder_available()

with Browser() as browser:
    relate = os.environ.get("RELATE", os.path.expanduser("~/.local/bin/relate"))
    if not report.check("the outside reader exists (relate on the PATH of the tester)",
                        os.path.exists(relate), relate):
        report.finish()
    report.check("no relate program is bundled in the app's Helpers",
                 not os.path.exists(os.path.join(helpers_dir(browser.app), "relate")),
                 helpers_dir(browser.app))
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        report.finish()
    store = Store(relate, os.path.join(browser.profile_dir, "Caracol", "memory", "graph"))

    if with_embedder:
        settings.must("caracolSetIntelligenceEnabled", True)
        saved = settings.must("caracolSaveProvider", {
            "name": "Ollama embeddings", "base_url": OLLAMA + "/v1",
            "wire_format": "openai", "model": EMBED_MODEL})
        embed_id = saved["id"] if isinstance(saved, dict) else saved
        settings.must("caracolSetEmbedProvider", embed_id)
    else:
        report.skip("vectors", f"no {EMBED_MODEL} at {OLLAMA}: full-text search only")

    settings.must("caracolSetDenylist", ["localhost"])
    listeners_before = listeners(browser)
    start_ms = int(time.time() * 1000)
    settings.must("caracolSetMemoryEnabled", True)
    state = wait_for(lambda: settings.section("memory").get("State") == "ready", 60, 1)
    if not report.check("memory becomes ready (the store opened in the browser)", state,
                        json.dumps(settings.section("memory"))[:300]):
        report.info("helpers: " + json.dumps(settings.state().get("helpers")))
        report.finish()
    report.check("no relate process runs below the browser",
                 not browser.children("relate"), str(browser.children("relate")))
    report.check("no listening port is added when memory starts",
                 listeners(browser) <= listeners_before,
                 f"before {sorted(listeners_before)}, now {sorted(listeners(browser))}")
    report.check("the store folder has a relate store and no relate.pid",
                 os.path.exists(os.path.join(store.path, ".relate.lock")) and
                 not os.path.exists(os.path.join(os.path.dirname(store.path), "relate.pid")),
                 str(os.listdir(os.path.dirname(store.path))))

    # Each page is the front tab for the dwell: only then is it "visible".
    not_visible = []
    for path in PAGES:
        tab = browser.new_page(base + path)
        if not tab.dwell(DWELL + 1.5):
            not_visible.append(path)
    report.check("each of the eight pages was visible for its dwell", not not_visible,
                 str(not_visible))
    excluded_pages = [
        browser.new_page(base + "/private.html", context=browser.new_private_context()),
        browser.new_page(denied_base + "/denied.html"),
        browser.new_page(base + "/login/account.html"),
    ]
    report.check("the three excluded pages loaded",
                 all("marker" in p.evaluate("document.body.innerText")
                     for p in excluded_pages))
    seen = [p.dwell(DWELL + 1.5) for p in excluded_pages]
    report.check("each excluded page was visible for a full dwell too", all(seen),
                 str(seen))

    wanted = sorted(base + path for path in PAGES)
    got = wait_for(lambda: (lambda u: u if len(u) >= len(wanted) else None)(store.urls()),
                   60, 2) or store.urls()
    report.check("the eight pages are in the store (read with relate --read-only=live)",
                 sorted(u for u in got if u in wanted) == wanted,
                 f"{len(got)} pages: {got}")

    # From train 4 a visit is stored at once, its text after the dwell: wait for
    # the text (one chunk per page here) before anything searches.
    def chunk_count():
        try:
            rows = store.rows("MATCH (c:Chunk) RETURN count(c) AS n")
            return rows[0]["n"] if rows else 0
        except (CdpError, OSError, subprocess.TimeoutExpired):
            return 0

    report.check("the text of the eight pages is in the store (8 chunks or more)",
                 wait_for(lambda: chunk_count() >= len(PAGES), 60, 2),
                 f"{chunk_count()} chunks")
    time.sleep(5)      # Time for a wrong capture of an excluded page to arrive.

    urls = store.urls()
    report.check("no page of the private window is stored",
                 not any("private.html" in u for u in urls), str(urls))
    report.check("no page of the denylisted host is stored",
                 not any("localhost" in u for u in urls), str(urls))
    report.check("no login-path page is stored",
                 not any("/login/" in u for u in urls), str(urls))
    report.check("the store holds nothing else", sorted(urls) == wanted, str(urls))
    def count(statement):
        try:
            rows = store.rows(statement)
            return rows[0]["n"] if rows else 0
        except (CdpError, OSError, subprocess.TimeoutExpired) as error:
            return f"query failed: {error}"

    for marker in MARKERS:
        n = count("MATCH (c:Chunk) WHERE c.text CONTAINS '%s' RETURN count(c) AS n"
                  % marker)
        report.check(f"the text marker {marker} is in no chunk", n == 0, str(n))
    n = count("MATCH (p:Page) WHERE p.title IN ['Private window page', "
              "'Denylisted host page', 'Sign in to your account'] RETURN count(p) AS n")
    report.check("no title of an excluded page is stored", n == 0, str(n))
    visits = count("MATCH (v:Visit)-[:OF]->(p:Page) RETURN count(v) AS n")
    report.check("each stored page has a visit", visits == 8, str(visits))
    chunks = store.rows("MATCH (c:Chunk) RETURN count(c) AS n, "
                        "count(c.embedding) AS vectors")
    report.info(f"chunks and vectors in the store: {chunks}")
    if with_embedder:
        def all_vectors():
            rows = store.rows("MATCH (c:Chunk) RETURN count(c) AS n, "
                              "count(c.embedding) AS vectors")
            return rows and rows[0]["n"] > 0 and rows[0]["n"] == rows[0]["vectors"]
        report.check("every chunk has a vector", wait_for(all_vectors, 30, 2),
                     str(chunks))

    def search(text, since=None, until=None):
        answer = settings.call("caracolSearchMemory", text, since, until, timeout=90)
        if not answer["ok"]:
            raise CdpError(f"search {text!r}: {answer['error']}")
        return [r["url"] for r in answer["value"]]

    for text, path in KEYWORDS:
        found = search(text)
        report.check(f"keyword search {text!r} finds {path} first",
                     found[:1] == [base + path], str(found[:3]))
    if with_embedder:
        for text, path in PARAPHRASES:
            found = search(text)
            report.check(f"paraphrase {text!r} finds {path} in the top 3",
                         base + path in found[:3], str(found[:3]))
    else:
        report.skip("paraphrase search", "no embedder")

    text, path = KEYWORDS[0]
    future = int(time.time() * 1000) + 24 * 3600 * 1000
    report.check("time filter: since the start of the test finds the page",
                 base + path in search(text, start_ms - 60000, None))
    report.check("time filter: since tomorrow finds nothing",
                 search(text, future, None) == [], str(search(text, future, None)))
    report.check("time filter: until before the test finds nothing",
                 search(text, None, start_ms - 60000) == [],
                 str(search(text, None, start_ms - 60000)))

    if GRAPH_CHECKS:
        # ------------------------------------------------ graph model (train 4) ---
        # Tab 1: A (typed) -> click -> B -> typed URL -> back to B -> short visit.
        # Tab 2: C, opened from B by a link with target=_blank.
        g = base + "/g/"
        t1 = browser.new_page("about:blank")
        t1.navigate(g + "a.html", transition="typed")
        report.check("graph: A was visible for its dwell", t1.dwell(DWELL + 1.5))
        t1.click("#to-b")
        report.check("graph: the click on A's link loaded B in the same tab",
                     t1.wait_url("/g/b.html"), str(t1.url_or_none()))
        report.check("graph: B was visible for its dwell", t1.dwell(DWELL + 1.5))
        known = browser.page_ids()
        t1.click("#to-c")
        t2 = browser.wait_new_page(known, "/g/c.html")
        if report.check("graph: the click on B's link opened C in a new tab", t2,
                        str(browser.page_urls())):
            report.check("graph: C was visible for its dwell", t2.dwell(DWELL + 1.5))
        t1.navigate(g + "typed.html", transition="typed")
        t1.dwell(SHORT)
        t1.back()
        report.check("graph: history back shows B again", t1.wait_url("/g/b.html"),
                     str(t1.url_or_none()))
        t1.dwell(SHORT)
        t1.navigate(g + "short.html", transition="typed")
        t1.dwell(SHORT)
        t1.close()       # Ends the short visit.
        # Short visits to excluded pages: they must leave nothing.
        for url, context in ((denied_base + "/denied.html?short=1", None),
                             (base + "/login/account.html?short=1", None),
                             (base + "/private.html?short=1",
                              browser.new_private_context())):
            tab = browser.new_page(url, context=context)
            tab.dwell(SHORT)
            tab.close()

        def graph_rows(statement):
            try:
                return store.rows(statement)
            except (CdpError, OSError, subprocess.TimeoutExpired) as error:
                return [{"error": str(error)}]

        VISITS = ("MATCH (v:Visit)-[:OF]->(p:Page) WHERE p.url CONTAINS '/g/' "
                  "RETURN v.id AS id, p.url AS url, v.transition AS transition, "
                  "v.at AS at, v.dwellMs AS dwell ORDER BY v.at")
        visits = wait_for(lambda: (lambda r: r if len(r) >= 6 else None)(
            graph_rows(VISITS)), 40, 2) or graph_rows(VISITS)
        names = [v.get("url", "?").rsplit("/", 1)[-1] for v in visits]
        wanted_order = ["a.html", "b.html", "c.html", "typed.html", "b.html", "short.html"]
        if report.check("graph: six visits, in time order A, B, C, typed, B, short",
                        names == wanted_order, f"{names} {str(visits)[:300]}"):
            va, vb, vc, vtyped, vback, vshort = visits
            report.check("graph: transitions are typed, link, link, typed, back_forward, "
                         "typed",
                         [v["transition"] for v in visits] ==
                         ["typed", "link", "link", "typed", "back_forward", "typed"],
                         str([v["transition"] for v in visits]))
            came = graph_rows(
                "MATCH (v:Visit)-[:CAME_FROM]->(f:Visit) MATCH (v)-[:OF]->(p:Page) "
                "WHERE p.url CONTAINS '/g/' RETURN v.id AS id, f.id AS from_id")
            came_from = {row.get("id"): row.get("from_id") for row in came}
            report.check("graph: CAME_FROM of B is the visit of A (link, same tab)",
                         came_from.get(vb["id"]) == va["id"], str(came))
            report.check("graph: CAME_FROM of C is the first visit of B (opener tab)",
                         came_from.get(vc["id"]) == vb["id"], str(came))
            none = [name for name, v in (("A", va), ("typed", vtyped), ("back", vback),
                                         ("short", vshort)) if v["id"] in came_from]
            report.check("graph: no CAME_FROM for the typed visits and for back/forward",
                         not none and len(came_from) == 2, f"has one: {none}; {came}")
            nexts = graph_rows(
                "MATCH (a:Visit)-[:NEXT]->(b:Visit) MATCH (a)-[:OF]->(p:Page) "
                "WHERE p.url CONTAINS '/g/' RETURN a.id AS a, b.id AS b")
            got_next = sorted((row.get("a"), row.get("b")) for row in nexts)
            want_next = sorted([(va["id"], vb["id"]), (vb["id"], vtyped["id"]),
                                (vtyped["id"], vback["id"]), (vback["id"], vshort["id"])])
            report.check("graph: NEXT follows tab 1: A, B, typed, B, short; C stands alone",
                         got_next == want_next, f"{len(nexts)} edges: {nexts}")
            report.check("graph: the short visit has under 8 s of dwell",
                         isinstance(vshort.get("dwell"), int) and vshort["dwell"] < 8000,
                         str(vshort))
        short = graph_rows(
            "MATCH (p:Page) WHERE p.url ENDS WITH '/g/short.html' "
            "OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) "
            "RETURN p.title AS title, count(c) AS chunks")
        report.check("graph: the short visit is a Page with its title and no chunks",
                     len(short) == 1 and short[0].get("title") == "Graph short" and
                     short[0].get("chunks") == 0, str(short))
        full = graph_rows(
            "MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE p.url CONTAINS '/g/' "
            "RETURN count(DISTINCT p) AS pages")
        report.check("graph: A, B and C (full dwell) have their text",
                     wait_for(lambda: (graph_rows(
                         "MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE p.url CONTAINS '/g/' "
                         "RETURN count(DISTINCT p) AS pages") or [{}])[0].get("pages") == 3,
                         30, 2), str(full))
        time.sleep(4)
        urls = store.urls()
        report.check("graph: short visits to a denylisted host, a login path and a "
                     "private window left nothing",
                     not any("localhost" in u or "/login/" in u or "private.html" in u
                             or "short=1" in u for u in urls), str(urls))

    # The outside reader sees a page that arrives while the browser holds the store
    # (the browser is the only writer; --read-only=live follows its WAL).
    urls_before = store.urls()
    late_url = base + "/late.html"
    late = browser.new_page(late_url)
    report.check("the late page was visible for a full dwell", late.dwell(DWELL + 1.5))
    report.check("the outside reader sees the new page while the browser holds the store",
                 wait_for(lambda: late_url in store.urls(), 40, 2),
                 f"before {len(urls_before)} pages, now {store.urls()}")
    report.check("the browser still searches after the outside reads",
                 base + "/bicycle.html" in search(KEYWORDS[0][0]))

    # Pause: a page opened now must not arrive.
    settings.must("caracolSetMemoryPaused", True)
    paused = browser.new_page(base + "/volcano.html?paused=1")
    report.check("the page opened while paused was visible for a full dwell",
                 paused.dwell(DWELL + 1.5))
    time.sleep(5)
    report.check("while paused nothing new is stored",
                 not any("paused" in u for u in store.urls()), str(store.urls()))
    settings.must("caracolSetMemoryPaused", False)

    # Forget one site: the eight pages go (their host is 127.0.0.1).
    forgot = settings.call("caracolForgetSite", "127.0.0.1", timeout=60)
    left = wait_for(lambda: not store.urls(), 20, 1)
    report.check("forget site removes its pages from the store",
                 forgot["ok"] and left, f"{forgot} {store.urls()}")

    settings.must("caracolSetMemoryEnabled", False)
    report.check("memory is off in the settings",
                 wait_for(lambda: settings.section("memory").get("State") == "off", 30, 1),
                 json.dumps(settings.section("memory"))[:300])

    def writable_open():
        # A writer open succeeds only when the browser has closed the store (the
        # statement is read-only; relate takes the exclusive lease on open).
        result = subprocess.run([relate, "query", "--database", store.path, "--mode",
                                 "jsonl", "--no-agent-mode", "RETURN 1 AS ok"],
                                capture_output=True, text=True, timeout=60)
        return result.returncode == 0 and '"ok":1' in result.stdout.replace(" ", "")

    report.check("the browser released the store when memory was turned off "
                 "(an outside writable open works)", wait_for(writable_open, 20, 1))
    report.check("still no relate process", not browser.children("relate"),
                 str(browser.children("relate")))

report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")
left_over = subprocess.run(["pgrep", "-f", browser.user_data_dir], capture_output=True,
                           text=True).stdout.split()
report.check("no process of this profile is left", not left_over, str(left_over))
browser.remove_profile()
report.finish()
