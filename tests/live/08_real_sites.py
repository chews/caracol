#!/usr/bin/env python3
"""Check 8, real sites (owner's run): commit the first four pages of Hacker News and of
Lobsters to memory in a PERSISTENT profile, prove it from outside with the bundled relate,
and search through chrome://caracol as a user would. Owner: memory.

Two phases, each starts and quits the browser cleanly (the second also proves that the
store survives a restart):

  08_real_sites.py visit                       settings + 8 page loads + store listing
  08_real_sites.py search LABEL=QUERY[@DAYS] …  searches through the settings page

Polite: one page at a time, no story links, no retries. Profile: CARACOL_PROFILE
(default ~/caracol-live-profile); it is kept. Data of the run: <profile>/08_real_sites.json.
Environment as cdp.py (CARACOL_APP, CARACOL_HEADED, CARACOL_MOCK_KEYCHAIN) and
OLLAMA, EMBED_MODEL as 05_memory.py.
"""
import json
import os
import re
import subprocess
import sys
import time

from cdp import Browser, CdpError, Report, Settings, helpers_dir, wait_for

PROFILE = os.path.expanduser(os.environ.get("CARACOL_PROFILE", "~/caracol-live-profile"))
OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
DWELL = 8           # kMinDwell
CAPTURE = 7         # time for text extraction and the write after the dwell
PAGES = [
    "https://news.ycombinator.com/",
    "https://news.ycombinator.com/news?p=2",
    "https://news.ycombinator.com/news?p=3",
    "https://news.ycombinator.com/news?p=4",
    "https://lobste.rs/",
    "https://lobste.rs/page/2",
    "https://lobste.rs/page/3",
    "https://lobste.rs/page/4",
]
# Story titles on the page, for the "how many are findable" count.
TITLES_JS = """(() => {
  const q = location.host.includes('lobste.rs') ? 'a.u-url' : '.titleline > a';
  return [...document.querySelectorAll(q)].map(a => a.textContent.trim());
})()"""
DATA = os.path.join(PROFILE, "08_real_sites.json")


def fresh_port_file():
    """A persistent profile keeps the last run's DevToolsActivePort; cdp.Browser would read
    that stale port before the new browser writes its own."""
    try:
        os.remove(os.path.join(PROFILE, "DevToolsActivePort"))
    except FileNotFoundError:
        pass


def store_rows(relate, store, statement):
    result = subprocess.run(
        [relate, "query", "--database", store, "--read-only=live", "--mode", "jsonl",
         "--max-rows", "500", "--no-agent-mode", statement],
        capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise CdpError(f"relate query failed ({result.returncode}): {result.stderr[:300]}")
    return [json.loads(l) for l in result.stdout.splitlines()
            if l.startswith("{") and "rowCap" not in l]


def squash(text):
    return re.sub(r"\s+", " ", text).strip().lower()


# --------------------------------------------------------------- UI steps ---

def click(page, text):
    """Clicks the first button whose text is `text`."""
    ok = page.evaluate("""(() => {
      const b = [...document.querySelectorAll('button')]
          .find(b => b.textContent.trim() === %s);
      if (!b) return false; b.click(); return true; })()""" % json.dumps(text))
    if not ok:
        raise CdpError(f"no button {text!r}")
    time.sleep(1.5)       # act() re-renders the page.


def set_value(page, selector, value, event="input"):
    page.evaluate("""(() => { const e = document.querySelector(%s);
      e.value = %s; e.dispatchEvent(new Event(%s, {bubbles: true})); })()"""
                  % (json.dumps(selector), json.dumps(value), json.dumps(event)))


def select_in_label(page, label_text, value):
    """Picks `value` in the select of the label that contains `label_text`."""
    ok = page.evaluate("""(() => {
      const l = [...document.querySelectorAll('label')]
          .find(l => l.textContent.includes(%s));
      const s = l && l.querySelector('select');
      if (!s) return false;
      s.value = %s; s.dispatchEvent(new Event('change', {bubbles: true}));
      return s.value === %s; })()""" % (json.dumps(label_text), json.dumps(value),
                                         json.dumps(value)))
    if not ok:
        raise CdpError(f"cannot select {value!r} in {label_text!r}")
    time.sleep(1.5)


def check_box(page, label_text):
    """Ticks the checkbox of the label that contains `label_text` (a user's click)."""
    ok = page.evaluate("""(() => {
      const l = [...document.querySelectorAll('label')]
          .find(l => l.textContent.includes(%s));
      const c = l && l.querySelector('input[type=checkbox]');
      if (!c) return false; if (!c.checked) c.click(); return true; })()"""
                       % json.dumps(label_text))
    if not ok:
        raise CdpError(f"no checkbox {label_text!r}")
    time.sleep(1.5)


def ui_search(page, text, range_days):
    """Types the query, picks the range, presses Search, returns the shown results."""
    set_value(page, "#memory input[placeholder^='What was that page']", text)
    set_value(page, "#memory select", str(range_days), "change")
    click(page, "Search")
    answer = wait_for(lambda: page.evaluate(
        """(() => { const r = document.querySelector('#memory .form > div:last-child');
          if (!r || r.textContent.includes('Searching')) return null;
          const error = r.querySelector('.error');
          return {error: error ? error.textContent : null,
                  items: [...r.querySelectorAll('.result')].map(d => ({
                    title: d.querySelector('a, span').textContent,
                    url: d.querySelector('.url').textContent,
                    seen: d.querySelector('.note').textContent,
                    snippet: (d.children[3] || {}).textContent || ''}))}; })()"""),
        90, 1)
    if not answer:
        return [{"error": "no answer in 90 s"}]
    return [{"error": answer["error"]}] if answer["error"] else answer["items"]


# ----------------------------------------------------------------- phases ---

def visit(report):
    os.makedirs(PROFILE, exist_ok=True)
    fresh_port_file()
    with Browser(user_data_dir=PROFILE) as browser:
        relate = os.path.join(helpers_dir(browser.app), "relate")
        store = os.path.join(browser.profile_dir, "Caracol", "memory", "graph")
        settings = Settings(browser)
        ui = settings.page
        report.check("chrome://caracol loads", settings.title() == "Caracol")

        # Settings, as a user: preset, model, save; embedding profile; switches.
        click(ui, "Preset: Ollama on this Mac")
        set_value(ui, "#intelligence input[placeholder='model id']", EMBED_MODEL)
        click(ui, "Save")
        state = settings.state()["intelligence"]
        ollama = next((p for p in state["profiles"] if p["name"] == "Ollama on this Mac"),
                      None)
        report.check("the Ollama preset was saved as a profile", ollama is not None,
                     json.dumps(state["profiles"])[:300])
        select_in_label(ui, "Embedding profile", ollama["id"])
        check_box(ui, "Enable intelligence")
        check_box(ui, "Remember the pages I visit")
        state = settings.state()["intelligence"]
        report.check("embedding profile = Ollama on this Mac / " + EMBED_MODEL,
                     state["embed_profile"] == ollama["id"], state["embed_profile"])
        report.check("intelligence enabled", state["enabled"])
        ready = wait_for(lambda: settings.section("memory").get("State") == "ready", 60, 1)
        report.check("memory state is ready", ready, json.dumps(settings.section("memory")))
        if not ready:
            return

        # The eight pages, one after another, each the front tab for its dwell.
        visits = []
        for url in PAGES:
            started = time.time()
            tab = browser.new_page(url)
            title = tab.evaluate("document.title")
            titles = tab.evaluate(TITLES_JS) or []
            text_len = tab.evaluate("document.body.innerText.length")
            visible = tab.dwell(DWELL + 2)
            time.sleep(CAPTURE)
            visits.append({"url": url, "title": title, "titles": titles,
                           "inner_text_chars": text_len, "visible": visible,
                           "opened": started})
            report.info(f"{url}: {len(titles)} stories, {text_len} chars, "
                        f"visible={visible}")
        report.check("each page was visible for its dwell",
                     all(v["visible"] for v in visits))

        wanted = set(PAGES)
        got = wait_for(lambda: wanted <= {r["url"] for r in store_rows(
            relate, store, "MATCH (p:Page) RETURN p.url AS url")}, 60, 3)
        report.check("the eight pages are in the store (relate --read-only=live)", got)
        rows = store_rows(relate, store, """
            MATCH (p:Page) OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk)
            WITH p, count(c) AS chunks, count(c.embedding) AS vectors,
                 collect(c.text) AS texts
            RETURN p.url AS url, p.title AS title, p.lastSeen AS lastSeen,
                   p.textLen AS textLen, chunks, vectors, texts ORDER BY url""")
        by_url = {r["url"]: r for r in rows}
        for v in visits:
            r = by_url.get(v["url"], {})
            stored = squash(" ".join(t or "" for t in r.get("texts", [])))
            v["stored"] = {k: r.get(k) for k in ("title", "lastSeen", "textLen", "chunks",
                                                 "vectors")}
            v["findable"] = [t for t in v["titles"] if squash(t) in stored]
        report.check("every chunk has a vector",
                     all(r["chunks"] and r["chunks"] == r["vectors"] for r in rows),
                     json.dumps([(r["url"], r["chunks"], r["vectors"]) for r in rows]))
        report.info("status: " + json.dumps(settings.section("memory")))
        with open(DATA, "w") as f:
            json.dump({"visits": visits, "start": visits[0]["opened"]}, f, indent=1)
    report.check("the browser exits cleanly", browser.process.returncode == 0,
                 f"exit code {browser.process.returncode}")


def search(report, queries):
    with open(DATA) as f:
        data = json.load(f)
    fresh_port_file()
    with Browser(user_data_dir=PROFILE) as browser:
        settings = Settings(browser)
        ready = wait_for(lambda: settings.section("memory").get("State") == "ready", 60, 1)
        report.check("memory is ready again after a restart", ready)
        out = {}
        for name, text, days in queries:
            results = ui_search(settings.page, text, days)
            out[name] = {"query": text, "range_days": days, "results": results[:5]}
            report.check(f"search {name} {text!r} shows results",
                         bool(results) and not results[0].get("error"),
                         json.dumps(results[:1])[:300])
            for n, r in enumerate(results[:5], 1):
                report.info(f"  {n}. {r.get('title')} — {r.get('url')}")
        data["searches"] = out
        data["status_after_restart"] = settings.section("memory")
        with open(DATA, "w") as f:
            json.dump(data, f, indent=1)
    report.check("the browser exits cleanly", browser.process.returncode == 0,
                 f"exit code {browser.process.returncode}")
    left = subprocess.run(["pgrep", "-f", PROFILE], capture_output=True,
                          text=True).stdout.split()
    report.check("no process of this profile is left (browser, relate)", not left, str(left))


if __name__ == "__main__":
    report = Report("08 real sites")
    if sys.argv[1:2] == ["visit"]:
        visit(report)
    elif sys.argv[1:2] == ["search"] and len(sys.argv) > 2:
        queries = []
        for arg in sys.argv[2:]:
            label, _, rest = arg.partition("=")
            text, _, days = rest.rpartition("@") if "@" in rest else (rest, "", "0")
            queries.append((label, text, int(days or 0)))
        search(report, queries)
    else:
        sys.exit(__doc__)
    report.finish()
