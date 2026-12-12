#!/usr/bin/env python3
"""Check 15, the graph explorer of chrome://caracol/ask (contracts/graph_explorer.md).

Fresh profile; embedder = Ollama nomic-embed-text (as 05), else local-embed with
CARACOL_LLM_MODELS (as 13), else full text only (the related check is skipped).
Four local pages are visited with dwell: ferry -> orchid -> glacier in ONE tab by
link clicks (a visit chain: NEXT), and fares (same topic as ferry) in a tab of its
own. Then on chrome://caracol/ask, through the page's own controls and its test
hook window.__graph: the overview shows the site 127.0.0.1 with its 4 pages; opening
the site lists them; opening the ferry page adds the orchid page (visited next) with a
nav edge and, with embeddings, the fares page as the closest related page. With
phi4-mini on Ollama: an answer from the ferry page highlights that node and brings it
into view. The graph messages reject bad input; with memory off the explorer shows the
error with Retry. "Clear view" changes nothing in the profile (the memory store's files,
the Caracol prefs, the overview) and sends no graph message that writes. The ask page
loads nothing but chrome:// URLs.
Bad input of every graph message (15 + 14 cases) is in 03_settings.py.
Environment: OLLAMA, CHAT_MODEL, EMBED_MODEL as in 04_intelligence.py.
"""
import json
import os
import re
import time
import urllib.request

from cdp import SEND, Browser, Report, Settings, serve_pages, tree_files, wait_for

OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "phi4-mini")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
MODELS = os.path.expanduser(os.environ.get("CARACOL_LLM_MODELS", ""))
DWELL = 8 + 1.5
HOST = "127.0.0.1"   # Site.host: the URL host, no port.

FILL = (" This paragraph only makes the page long enough for the indexer, which"
        " skips the text of pages under two hundred bytes. It says nothing new.")
TEXT = {
    "ferry": ("Port Velloran ferry timetable",
              "The first ferry from Port Velloran to the island of Skarn leaves at 6:40 every "
              "morning. The crossing takes fifty-five minutes, and bicycles travel free on the "
              "lower deck."),
    "orchid": ("Caring for the Mirelle orchid",
               "The Mirelle orchid wants bright shade and water once every nine days. Its roots "
               "rot in standing water, so the pot needs holes and loose bark."),
    "glacier": ("The Tarnholm glacier",
                "Since 1990 the Tarnholm glacier has retreated 312 metres. Its tongue now ends "
                "above the old moraine lake, which drained in a single night."),
    "fares": ("Skarn ferry fares and tickets",
              "A return ticket on the Port Velloran to Skarn ferry costs eleven crowns; the ferry "
              "crossing to the island is cheaper with a ten-trip card bought at the harbour."),
}
NEXT = {"ferry": "orchid", "orchid": "glacier"}
QUESTION = "What time does the first ferry to Skarn leave in the morning?"


def html(name):
    title, text = TEXT[name]
    link = (f'<p><a id="next" href="/{NEXT[name]}.html">{TEXT[NEXT[name]][0]}</a></p>'
            if name in NEXT else "")
    return (f"<!doctype html><html><head><meta charset=utf-8><title>{title}</title></head>"
            f"<body><h1>{title}</h1><p>{text}{FILL}</p>{link}</body></html>")


PAGES = {f"/{name}.html": html(name) for name in TEXT}


def ollama_models():
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
            return [m["name"] for m in json.load(r)["models"]]
    except OSError:
        return None


def has(models, name):
    return any(m == name or m.startswith(name + ":") for m in models or [])


def link_models(profile_dir):
    """As 13_history_crawl.py: the sha256-* files of CARACOL_LLM_MODELS, linked."""
    folder = os.path.join(profile_dir, "Caracol", "models")
    os.makedirs(folder, exist_ok=True)
    links = []
    for name in os.listdir(MODELS) if os.path.isdir(MODELS) else []:
        link = os.path.join(folder, name)
        if name.startswith("sha256-") and not os.path.lexists(link):
            os.symlink(os.path.join(MODELS, name), link)
            links.append(link)
    return links


class GraphPage:
    """The chrome://caracol/ask tab: its explorer through window.__graph."""

    def __init__(self, browser):
        self.page = browser.new_page("chrome://caracol/ask")
        browser.send("Network.enable", session=self.page.session)
        self.reload()

    def js(self, expression):
        return self.page.evaluate(expression)

    def reload(self):
        self.page.navigate("chrome://caracol/ask")
        wait_for(lambda: self.js("!!(window.__graph && __graph.model.nodes.length) || "
                                 "!document.getElementById('gx-message').hidden"), 20, 0.3)
        self.still()

    def still(self, timeout=10):
        wait_for(lambda: self.js("!window.__graph || !__graph.view.running"), timeout, 0.2)

    def text(self, element_id):
        return self.js(f"document.getElementById({json.dumps(element_id)}).textContent")

    def node(self, node_id):
        return self.js(f"(n => n && {{id: n.id, kind: n.kind, size: n.size}})"
                       f"(__graph.model.get({json.dumps(node_id)}))")

    def ids(self, kind):
        return self.js(f"__graph.model.nodes.filter(n => n.kind === {json.dumps(kind)})"
                       ".map(n => n.id)")

    def edges(self, kind):
        return self.js(f"__graph.model.edges.filter(e => e.kind === {json.dumps(kind)})"
                       ".map(e => [e.source.id || e.source, e.target.id || e.target, e.weight])")

    def open(self, node_id, status, timeout=30):
        """Double-click on the node's item in the node list; waits for `status`."""
        self.js(f"""[...document.querySelectorAll('#gx-list [role=option]')]
            .find(o => o.dataset.id === {json.dumps(node_id)})
            .dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))""")
        ok = wait_for(lambda: re.search(status, self.text("gx-status")), timeout, 0.3)
        self.still()
        return ok

    def send(self, message, *args):
        """{'ok': True, 'value': ...} or {'ok': False, 'error': text}."""
        return self.js(SEND % (json.dumps(message), json.dumps(list(args))))

    def must(self, message, *args):
        answer = self.send(message, *args)
        if not answer["ok"]:
            raise RuntimeError(f"{message}: {answer['error']}")
        return answer["value"]


def store_files(profile_dir):
    root = os.path.join(profile_dir, "Caracol", "memory")
    out = {}
    for path in tree_files(root):
        try:
            st = os.stat(path)
        except OSError:
            continue
        out[os.path.relpath(path, root)] = (st.st_size, st.st_mtime_ns)
    return out


def caracol_prefs(profile_dir):
    try:
        with open(os.path.join(profile_dir, "Preferences")) as f:
            return json.load(f).get("caracol")
    except (OSError, ValueError):
        return None


report = Report("15 graph")
models = ollama_models()
base, server = serve_pages(PAGES)
url = {name: f"{base}/{name}.html" for name in TEXT}

with Browser() as browser:
    settings = Settings(browser)
    settings.must("caracolSetIntelligenceEnabled", True)
    vectors = True
    local_links = []
    if has(models, EMBED_MODEL):
        saved = settings.must("caracolSaveProvider", {
            "name": "Ollama embeddings", "base_url": OLLAMA + "/v1",
            "wire_format": "openai", "model": EMBED_MODEL})
        settings.must("caracolSetEmbedProvider", saved["id"])
    elif MODELS:
        local_links = link_models(browser.user_data_dir)
        settings.must("caracolSetEmbedProvider", "local-embed")
    else:
        vectors = False
        report.skip("related by meaning", f"no {EMBED_MODEL} and no CARACOL_LLM_MODELS")
    chat = has(models, CHAT_MODEL)
    if chat:
        saved = settings.must("caracolSaveProvider", {
            "name": "Ollama on this Mac", "base_url": OLLAMA + "/v1",
            "wire_format": "openai", "model": CHAT_MODEL})
        settings.must("caracolSetChatProvider", saved["id"])
    settings.must("caracolSetMemoryEnabled", True)
    if not report.check("memory becomes ready",
                        wait_for(lambda: settings.section("memory").get("State") == "ready",
                                 90, 1), json.dumps(settings.section("memory"))[:300]):
        report.finish()

    # One tab: ferry -> orchid -> glacier by link clicks (NEXT); fares on its own.
    tab = browser.new_page(url["ferry"])
    tab.dwell(DWELL)
    for name in ("orchid", "glacier"):
        tab.click("#next")
        tab.wait_url(f"/{name}.html")
        tab.dwell(DWELL)
    tab.close()
    tab = browser.new_page(url["fares"])
    tab.dwell(DWELL)
    tab.close()

    def indexed(word, name):
        answer = settings.call("caracolSearchMemory", word, None, None, timeout=90)
        return answer["ok"] and any(r["url"] == url[name] and r["snippet"]
                                    for r in answer["value"])
    report.check("the four pages are indexed with their text",
                 wait_for(lambda: all(indexed(TEXT[n][0].split()[-1], n) for n in TEXT),
                          120, 3))
    ask = GraphPage(browser)   # The graph messages are the ask page's.
    if vectors:
        def embedded():
            answer = ask.send("caracolGraphRelated", url["ferry"])
            return answer["ok"] and answer["value"]["related"]
        report.check("the pages are embedded (the ferry page has related pages)",
                     wait_for(embedded, 180, 5))
        ask.reload()
    report.check("the explorer loads on chrome://caracol/ask",
                 ask.js("!!window.__graph") and ask.js("document.getElementById('gx-message').hidden"),
                 ask.text("gx-message-text"))
    site = ask.node(f"site:{HOST}")
    report.check(f"overview: the site {HOST} with its 4 pages", site and site["size"] == 4, site)
    overview = ask.must("caracolGraphOverview")
    report.check("overview message: totals and the site",
                 overview["totals"]["pages"] == 4 and
                 [s["pages"] for s in overview["sites"] if s["host"] == HOST] == [4],
                 json.dumps(overview)[:300])

    # Open the site: its pages.
    report.check("opening the site lists its pages",
                 ask.open(f"site:{HOST}", r"pages of 127\.0\.0\.1 added") and
                 sorted(ask.ids("page")) == sorted(f"page:{u}" for u in url.values()),
                 (ask.text("gx-status"), ask.ids("page")))

    # Open the ferry page: the page visited next (nav) and the related one.
    ask.open(f"page:{url['ferry']}", r"related pages added")
    related = ask.must("caracolGraphRelated", url["ferry"])
    report.info(f"related of ferry: {json.dumps(related)[:400]}")
    report.check("the ferry page: the orchid page is linked as visited next",
                 [x["dir"] for x in related["linked"] if x["url"] == url["orchid"]] == ["next"] and
                 [f"page:{url['ferry']}", f"page:{url['orchid']}"] in
                 [e[:2] for e in ask.edges("nav")], (related["linked"], ask.edges("nav")))
    report.check("the ferry page: the glacier page is not linked (two steps away)",
                 url["glacier"] not in [x["url"] for x in related["linked"]], related["linked"])
    if vectors:
        report.check("with embeddings: the fares page is the closest related page, with an edge",
                     related["related"] and related["related"][0]["url"] == url["fares"] and
                     any({e[0], e[1]} == {f"page:{url['ferry']}", f"page:{url['fares']}"}
                         for e in ask.edges("related")),
                     (related["related"], ask.edges("related")))
    page_info = related["page"]
    report.check("the page record: title, host, visits, text length",
                 page_info["title"] == TEXT["ferry"][0] and page_info["host"] == HOST and
                 page_info["visits"] >= 1 and page_info["textLen"] > 200, page_info)

    # An answer highlights its source node.
    if chat:
        ask.js(f"document.getElementById('question').value = {json.dumps(QUESTION)};"
               "document.getElementById('ask').click()")
        wait_for(lambda: re.match(r"(Answered by|Done in|Failed after)", ask.text("progress")),
                 180, 0.5)
        ask.still()
        sources = ask.js("[...document.querySelectorAll('#sources a')].map(a => a.href)")
        lit = ask.js("__graph.view.debugHighlighted")
        seen = ask.js("__graph.view.debugVisible()")
        report.check("an answer highlights its source node and brings it into view",
                     url["ferry"] in sources and f"page:{url['ferry']}" in lit and
                     f"page:{url['ferry']}" in seen and ask.ids("question"),
                     (sources, lit, ask.text("progress"), ask.text("error")))
    else:
        report.skip("an answer highlights its source node", f"no {CHAT_MODEL} at {OLLAMA}")

    # The messages reject bad input (the full list is in 03_settings.py).
    for message, arg, want in [("caracolGraphSite", "a b", "Invalid site."),
                               ("caracolGraphSite", "", "Invalid site."),
                               ("caracolGraphRelated", "javascript:alert(1)", "Invalid page link."),
                               ("caracolGraphRelated", "https://x.test/" + "a" * 2100,
                                "Invalid page link."),
                               ("caracolGraphRelated", f"{base}/never.html", "not in memory")]:
        answer = ask.send(message, arg)
        report.check(f"{message}({json.dumps(arg)[:24]}) rejects: {want}",
                     not answer["ok"] and answer["error"] == want, answer)

    # Clear view changes nothing in the profile.
    time.sleep(2)
    files, prefs = store_files(browser.profile_dir), caracol_prefs(browser.profile_dir)
    history = ask.must("caracolAskHistory")
    ask.js("document.getElementById('gx-clear').click()")
    wait_for(lambda: ask.text("gx-status").endswith(" sites"), 10, 0.3)
    time.sleep(3)
    report.check("Clear view returns to the sites", ask.ids("page") == [] and
                 ask.node(f"site:{HOST}") is not None, ask.ids("page"))
    report.check("Clear view changes nothing in the profile (store files, prefs, overview, "
                 "ask history)",
                 store_files(browser.profile_dir) == files and
                 caracol_prefs(browser.profile_dir) == prefs and
                 ask.must("caracolGraphOverview") == overview and
                 ask.must("caracolAskHistory") == history,
                 {k: v for k, v in store_files(browser.profile_dir).items()
                  if files.get(k) != v})

    # Only chrome:// loads from the ask page.
    remote = [e["params"]["request"]["url"] for e in browser.events
              if e.get("method") == "Network.requestWillBeSent" and
              e.get("sessionId") == ask.page.session and
              not e["params"]["request"]["url"].startswith(("chrome://", "data:", "blob:"))]
    report.check("the ask page loads nothing but chrome:// URLs", not remote, remote[:5])

    # Memory off: the explorer says so, with Retry.
    settings.must("caracolSetMemoryEnabled", False)
    ask.reload()
    report.check("memory off: the explorer shows the error line with Retry",
                 not ask.js("document.getElementById('gx-message').hidden") and
                 re.match(r"(?i)memory is off", ask.text("gx-message-text")) and
                 not ask.js("document.getElementById('gx-retry').hidden"),
                 ask.text("gx-message-text"))
    answer = ask.send("caracolGraphOverview")
    report.check("memory off: caracolGraphOverview rejects",
                 not answer["ok"] and re.match(r"(?i)memory is off", answer["error"]), answer)
    settings.must("caracolSetMemoryEnabled", True)
    for link in local_links:
        os.unlink(link)

server.shutdown()
report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")
report.finish()
