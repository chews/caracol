#!/usr/bin/env python3
"""Check 14, chrome://caracol/ask: a question about visited pages is answered by
the chat model from memory extracts, streamed, with links to the source pages.

Fresh profile; three local pages with distinct facts are visited (dwell) and
indexed; chat profile = a custom Ollama profile (phi4-mini, as 04); embedder =
Ollama nomic-embed-text (as 05), else local-embed with CARACOL_LLM_MODELS (as 13).
Then on chrome://caracol/ask (the page's own controls): one question whose answer
is on one page (text events arrive, the answer has the fact, the sources link that
page); Stop ends a long answer within 2 s; bad input is refused; with memory off
and with intelligence off the page says so. Previous questions: the answered
question is listed after a reload and after a browser restart; stopped and failed
asks are not; Clear history empties the list and the pref; forget site (the pages'
host) and forget range each empty it again (there is no page message for
MemoryService::ForgetAll; it clears the history in code). After exit, with the
history cleared, the questions are in no file of the user data dir.

Optional blocks:
  CARACOL_ASK_LOCAL=1  the same question with chat profile "local" (gemma4:e2b,
                       needs CARACOL_LLM_MODELS with its file; up to 6 minutes).
  ANTHROPIC_KEY=...    the same question with the built-in "anthropic" profile. The key
                       is only ever a message argument: never printed, never in a
                       file; removed at the end, then every file of the profile is
                       scanned for it. Costs one short API call.
Environment: OLLAMA, CHAT_MODEL, EMBED_MODEL as in 04_intelligence.py.
"""
import json
import os
import re
import time
import urllib.request

from cdp import Browser, Report, Settings, serve_pages, tree_files, wait_for

OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "phi4-mini")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
MODELS = os.path.expanduser(os.environ.get("CARACOL_LLM_MODELS", ""))
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_KEY", "")
DWELL = 8 + 1.5

FILL = (" This paragraph only makes the page long enough for the indexer, which"
        " skips the text of pages under two hundred bytes. It says nothing new.")
PAGES = {
    "/ferry.html": ("Port Velloran ferry timetable",
        "The first ferry from Port Velloran to the island of Skarn leaves at 6:40 "
        "every morning. The crossing takes fifty-five minutes, and bicycles travel "
        "free on the lower deck." + FILL),
    "/orchid.html": ("Caring for the Mirelle orchid",
        "The Mirelle orchid wants bright shade and water once every nine days. Its "
        "roots rot in standing water, so the pot needs holes and loose bark." + FILL),
    "/glacier.html": ("The Tarnholm glacier",
        "Since 1990 the Tarnholm glacier has retreated 312 metres. Its tongue now "
        "ends above the old moraine lake, which drained in a single night." + FILL),
}
QUESTION = "What time does the first ferry to Skarn leave in the morning?"
FACT = re.compile(r"6[:.]40")
LONG_QUESTION = ("Write a very long and detailed essay, at least 600 words, about "
                 "everything in the extracts: the ferry, the orchid and the glacier.")

RECORD = """(async () => {
  const {addWebUiListener} = await import('chrome://resources/js/cr.js');
  window.__deltas = [];
  addWebUiListener('caracol-ask-delta', d => __deltas.push(d));
})()"""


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
    if not os.path.isdir(MODELS):
        return []
    links = []
    for name in os.listdir(MODELS):
        link = os.path.join(folder, name)
        if name.startswith("sha256-") and not os.path.lexists(link):
            os.symlink(os.path.join(MODELS, name), link)
            links.append(link)
    return links


class AskPage:
    """The chrome://caracol/ask tab, driven through its own controls."""

    def __init__(self, browser):
        self.page = browser.new_page("chrome://caracol/ask")
        self.reload()

    def reload(self):
        self.page.navigate("chrome://caracol/ask")
        self.page.evaluate(RECORD)
        wait_for(lambda: self.text("status"), 10, 0.3)

    def text(self, element_id):
        return self.page.evaluate(
            f"document.getElementById({json.dumps(element_id)}).textContent")

    def js(self, expression):
        return self.page.evaluate(expression)

    def deltas(self):
        return self.js("__deltas.length")

    def ask(self, question):
        self.js(f"document.getElementById('question').value = {json.dumps(question)};"
                "document.getElementById('ask').click()")

    def done(self):
        return re.match(r"(Answered by|Done in|Failed after|Stopped after)",
                        self.text("progress"))

    def wait_done(self, timeout):
        return wait_for(self.done, timeout, 0.5)

    def sources(self):
        return self.js("[...document.querySelectorAll('#sources a')].map(a => a.href)")

    def history(self):
        """[(summary, answer)] of the Previous questions list, newest first."""
        wait_for(lambda: self.text("history"), 10, 0.3)
        return [tuple(x) for x in self.js(
            "[...document.querySelectorAll('#history details')].map(d => "
            "[d.querySelector('summary').textContent, "
            "d.querySelector('.old-answer').textContent])")]

    def stored(self):
        return self.js("(async () => { const {sendWithPromise} = await import("
                       "'chrome://resources/js/cr.js'); return await sendWithPromise("
                       "'caracolAskHistory'); })()")


def ask_and_check(report, ask, name, base, timeout):
    """The question whose answer is on the ferry page."""
    ask.ask(QUESTION)
    started = time.monotonic()
    finished = ask.wait_done(timeout)
    report.info(f"{name}: {int(time.monotonic() - started)} s, {ask.deltas()} text events; "
                f"answer: {ask.text('answer')[:200]!r}")
    report.check(f"{name}: the answer ends without error",
                 finished and ask.text("progress").startswith("Answered by"),
                 f"{ask.text('progress')} {ask.text('error')}")
    report.check(f"{name}: text arrived as events", ask.deltas() > 0, ask.deltas())
    report.check(f"{name}: the answer has the fact (6:40)", FACT.search(ask.text("answer")),
                 ask.text("answer")[:300])
    report.check(f"{name}: the sources link the ferry page",
                 base + "/ferry.html" in ask.sources(), ask.sources())


report = Report("14 ask")
models = ollama_models()
if not has(models, CHAT_MODEL):
    report.skip("every check", f"no {CHAT_MODEL} at {OLLAMA}")
    report.finish()
base, server = serve_pages(PAGES)

with Browser() as browser:
    settings = Settings(browser)
    settings.must("caracolSetIntelligenceEnabled", True)
    saved = settings.must("caracolSaveProvider", {
        "name": "Ollama on this Mac", "base_url": OLLAMA + "/v1",
        "wire_format": "openai", "model": CHAT_MODEL})
    chat_id = saved["id"]
    settings.must("caracolSetChatProvider", chat_id)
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
        report.skip("vectors", f"no {EMBED_MODEL} and no CARACOL_LLM_MODELS: full text only")
    settings.must("caracolSetMemoryEnabled", True)
    if not report.check("memory becomes ready",
                        wait_for(lambda: settings.section("memory").get("State") == "ready",
                                 90, 1), json.dumps(settings.section("memory"))[:300]):
        report.finish()

    for path in PAGES:
        tab = browser.new_page(base + path)
        tab.dwell(DWELL)
        tab.close()

    def indexed(word, path):
        answer = settings.call("caracolSearchMemory", word, None, None, timeout=90)
        return answer["ok"] and any(r["url"] == base + path and r["snippet"]
                                    for r in answer["value"])
    report.check("the three pages are indexed with their text",
                 wait_for(lambda: indexed("Skarn ferry", "/ferry.html") and
                          indexed("Mirelle orchid", "/orchid.html") and
                          indexed("Tarnholm glacier", "/glacier.html"), 120, 3))

    ask = AskPage(browser)
    report.check("chrome://caracol/ask loads", ask.js("document.title") == "Ask · Caracol",
                 ask.js("document.title"))
    report.check("the status names the chat profile",
                 "Ollama on this Mac" in ask.text("status"), ask.text("status"))
    report.check("a loopback profile shows no off-this-Mac line",
                 ask.js("document.getElementById('privacy').hidden"))
    report.check("the settings page links the ask page",
                 settings.page.evaluate("!!document.querySelector('a[href=\"ask\"]')"))

    ask_and_check(report, ask, CHAT_MODEL, base, 180)
    ask.reload()
    listed = ask.history()
    report.check("history: after a reload the question is listed with its answer",
                 listed and QUESTION in listed[0][0] and FACT.search(listed[0][1]),
                 str(listed)[:300])
    kept = len(listed)

    # Stop: a long answer ends within 2 s of the click.
    ask.ask(LONG_QUESTION)
    wait_for(lambda: ask.deltas() > 0 or ask.done(), 120, 0.3)
    if ask.done():
        report.skip("Stop ends a long answer", "the answer ended before the first text event")
    else:
        t0 = time.monotonic()
        ask.js("document.getElementById('stop').click()")
        stopped = wait_for(lambda: ask.text("progress").startswith("Stopped after"), 2, 0.1)
        took = time.monotonic() - t0
        report.check("Stop ends a long answer within 2 s", stopped and took <= 2.0,
                     f"{took:.1f} s, {ask.text('progress')}")
        count = ask.deltas()
        time.sleep(2)
        report.check("no text arrives after Stop", ask.deltas() == count,
                     f"{count} -> {ask.deltas()}")
        report.check("history: a stopped ask is not kept", len(ask.stored()) == kept,
                     len(ask.stored()))

    # The browser's own validation (not the page's).
    for bad in ["", "   ", "a\u0001b", "q" * 2001]:
        answer = ask.js("(async () => { const {sendWithPromise} = await import("
                        "'chrome://resources/js/cr.js'); try { await sendWithPromise("
                        f"'caracolAsk', {json.dumps(bad)}); return 'accepted'; }} "
                        "catch (e) { return String(e); } })()")
        report.check(f"caracolAsk refuses {json.dumps(bad)[:20]}",
                     answer.startswith("Enter a question"), answer)

    # ---- Optional: the local model.
    if os.environ.get("CARACOL_ASK_LOCAL") == "1":
        local_links += link_models(browser.user_data_dir)
        settings.must("caracolSetChatProvider", "local")
        ask.reload()
        report.check("local: the status warns that the first words take a while",
                     "a minute or more" in ask.text("status"), ask.text("status"))
        ask_and_check(report, ask, "local", base, 360)
        settings.must("caracolSetChatProvider", chat_id)
    else:
        report.skip("the local model answers", "set CARACOL_ASK_LOCAL=1 (up to 6 min)")

    # ---- Optional: Anthropic with the owner's key (only ever a message argument).
    if ANTHROPIC_KEY:
        stored = settings.call("caracolSetApiKey", "anthropic", ANTHROPIC_KEY, timeout=45)
        if report.check("anthropic: the key is stored", stored["ok"],
                        stored.get("error", "")[:200]):
            profile = next(p for p in settings.state()["intelligence"]["profiles"]
                           if p["id"] == "anthropic")
            if not profile["model"]:
                listed = settings.call("caracolListModels", "anthropic", timeout=90)
                ids = listed.get("value") or []
                small = sorted((m for m in ids if "haiku" in m), reverse=True)
                model = (small or ids or [""])[0]
                report.info(f"anthropic: model {model} of {len(ids)}")
                settings.call("caracolSaveProvider", {
                    "id": "anthropic", "name": profile["name"],
                    "base_url": profile["base_url"], "wire_format": "anthropic",
                    "model": model})
            settings.must("caracolSetChatProvider", "anthropic")
            ask.reload()
            report.check("anthropic: the page says that page text goes to the provider",
                         not ask.js("document.getElementById('privacy').hidden") and
                         "off this Mac" in ask.text("privacy"), ask.text("privacy"))
            ask_and_check(report, ask, "anthropic", base, 120)
        removed = settings.call("caracolRemoveApiKey", "anthropic", timeout=45)
        report.check("anthropic: the key is removed", removed["ok"],
                     removed.get("error", "")[:200])
        settings.must("caracolSetChatProvider", chat_id)
    else:
        report.skip("the Anthropic profile answers", "ANTHROPIC_KEY is not set")

    # Memory off, then intelligence off: the page says so; no model is called.
    settings.must("caracolSetMemoryEnabled", False)
    ask.reload()
    report.check("memory off: the status says so", "Memory is off" in ask.text("status"),
                 ask.text("status"))
    ask.ask(QUESTION)
    ask.wait_done(30)
    report.check("memory off: asking says so, with no answer",
                 ask.text("error") == "Memory is off. Turn it on in Settings." and
                 ask.deltas() == 0, f"{ask.text('error')} / {ask.deltas()} events")
    settings.must("caracolSetMemoryEnabled", True)
    settings.must("caracolSetIntelligenceEnabled", False)
    ask.reload()
    ask.ask(QUESTION)
    ask.wait_done(30)
    report.check("intelligence off: asking says so, with no answer",
                 ask.text("error") == "Intelligence is off. Turn it on in Settings." and
                 ask.deltas() == 0, f"{ask.text('error')} / {ask.deltas()} events")
    report.check("history: failed asks are not kept",
                 [e["question"] for e in ask.stored()].count(QUESTION) ==
                 1 + (os.environ.get("CARACOL_ASK_LOCAL") == "1") + bool(ANTHROPIC_KEY),
                 [e["question"] for e in ask.stored()])
    settings.must("caracolSetIntelligenceEnabled", True)

report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")

# Restart on the same profile: the history is still there; then clear and forget.
with Browser(user_data_dir=browser.user_data_dir) as again:
    settings = Settings(again)
    wait_for(lambda: settings.section("memory").get("State") == "ready", 90, 1)
    ask = AskPage(again)
    listed = ask.history()
    report.check("history: after a browser restart the question is still listed",
                 listed and QUESTION in listed[0][0], str(listed)[:300])
    ask.js("window.confirm = () => true; document.getElementById('clear-history').click()")
    report.check("history: Clear history empties the list and the pref",
                 wait_for(lambda: ask.history() == [] and ask.stored() == [], 10, 0.5),
                 str(ask.stored())[:300])

    ask.ask(QUESTION)
    ask.wait_done(180)
    report.check("history: a new answer is kept", len(ask.stored()) == 1,
                 str(ask.stored())[:300])
    forgot = settings.call("caracolForgetSite", "127.0.0.1", timeout=60)
    report.check("history: forget site removes the answers citing that site",
                 forgot["ok"] and ask.stored() == [], f"{forgot} {str(ask.stored())[:200]}")
    ask.reload()
    ask.ask(QUESTION)      # The pages are forgotten: "nothing found" is kept too.
    ask.wait_done(60)
    report.check("history: a 'nothing found' answer is kept",
                 len(ask.stored()) == 1 and not ask.stored()[0]["sources"],
                 str(ask.stored())[:300])
    now = time.time() * 1000
    forgot = settings.call("caracolForgetRange", now - 86400000, now + 60000, timeout=60)
    report.check("history: forget range removes every answer",
                 forgot["ok"] and ask.stored() == [], f"{forgot} {str(ask.stored())[:200]}")
    for link in local_links:
        os.unlink(link)  # The scan below reads every file of the profile.

server.shutdown()
report.check("the browser exits cleanly after the restart", again.process.returncode == 0,
             f"exit code {again.process.returncode}")
with open(os.path.join(browser.profile_dir, "Preferences")) as f:
    history = json.load(f).get("caracol", {}).get("ask", {}).get("history", [])
report.check("history: the pref is empty on disk", history == [], str(history)[:200])
needles = [QUESTION.encode(), LONG_QUESTION.encode()]
leaks = []
for path in tree_files(browser.user_data_dir):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        continue
    if any(n in data for n in needles):
        leaks.append(os.path.relpath(path, browser.user_data_dir))
report.check("with the history cleared, no file of the user data dir contains a question",
             not leaks, str(leaks))
if ANTHROPIC_KEY:
    needle = ANTHROPIC_KEY.encode()
    found = []
    for path in tree_files(browser.user_data_dir):
        try:
            with open(path, "rb") as f:
                if needle in f.read():
                    found.append(os.path.relpath(path, browser.user_data_dir))
        except OSError:
            pass
    report.check("no file of the user data dir contains the Anthropic key", not found,
                 str(found))
browser.remove_profile()
report.finish()
