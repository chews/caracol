#!/usr/bin/env python3
"""Check 10, helper life cycle under the supervisor. Three steps; run each
alone, in this order, with nothing else running:

  ./10_helper_lifecycle.py relate   OBSOLETE from train 6 (unified plan): relate
                                    runs inside the browser, there is no
                                    `relate serve` to kill. Kept for train <= 5.
  ./10_helper_lifecycle.py helper   SIGTERM to the TabFS helper while mounted:
                                    restarted, mount works again, one process,
                                    no dead mount
  ./10_helper_lifecycle.py stuck    mode off while a shell has its working
                                    directory in the mount: status "stuck";
                                    it clears when the shell leaves

No default: name the step. Every step is written to results/10_*.journal with
fsync before it starts. Mount rules: tabfs_live.py. The `stuck` step breaks
rule 3 (a child with its cwd in the mount) on purpose; that child ends by
itself after 55 s and is never killed.
"""
import json
import os
import signal
import subprocess
import sys
import time

from cdp import (Browser, CdpError, Report, Settings, helpers_dir, journal,
                 serve_pages, wait_for)
import tabfs_live as fs

STEPS = sys.argv[1:]
if not STEPS or not set(STEPS) <= {"relate", "helper", "stuck"}:
    sys.exit(__doc__)

FILL = (" This paragraph only makes the page long enough for the indexer, which"
        " skips the text of pages under two hundred bytes. It says nothing new.")
PAGES = {
    "/one.html": ("Lifecycle page one", "The first page has the word quagmireone." + FILL),
    "/two.html": ("Lifecycle page two", "The second page has the word quagmiretwo." + FILL),
    "/three.html": ("Lifecycle page three",
                    "The third page has the word quagmirethree." + FILL),
}
DWELL = 9.5   # kMinDwell is 8 s of visible time.


def helper_row(settings, prefix):
    """The status row of the helper whose name starts with `prefix`, or {}."""
    for row in settings.state().get("helpers", []):
        if row.get("name", "").startswith(prefix):
            return row
    return {}


def store_urls(relate, path):
    """Page URLs in the store, read beside the browser; [] if it cannot be read."""
    try:
        result = subprocess.run(
            [relate, "query", "--database", path, "--read-only=live", "--mode", "jsonl",
             "--max-rows", "100", "--no-agent-mode", "MATCH (p:Page) RETURN p.url AS url"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = [json.loads(l) for l in result.stdout.splitlines() if l.startswith("{")]
    return sorted(r["url"] for r in rows if "url" in r)


def store_chunks(relate, path):
    """Number of text chunks in the store (a page's text arrives after its
    dwell; the page and its visit are stored at once from train 4)."""
    try:
        result = subprocess.run(
            [relate, "query", "--database", path, "--read-only=live", "--mode", "jsonl",
             "--max-rows", "5", "--no-agent-mode", "MATCH (c:Chunk) RETURN count(c) AS n"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    rows = [json.loads(l) for l in result.stdout.splitlines() if l.startswith("{")]
    return rows[0].get("n", 0) if rows else 0


# ------------------------------------------------------------------ relate ---

def step_relate(report, browser, settings, base):
    journal("== step relate")
    relate = os.path.join(helpers_dir(browser.app), "relate")
    graph = os.path.join(browser.profile_dir, "Caracol", "memory", "graph")
    settings.must("caracolSetMemoryEnabled", True)
    ready = wait_for(lambda: settings.section("memory").get("State") == "ready", 60, 1)
    if not report.check("memory becomes ready", ready,
                        json.dumps(settings.section("memory"))[:200]):
        return
    for path in ("/one.html", "/two.html"):
        tab = browser.new_page(base + path)
        report.check(f"{path} was visible for its dwell", tab.dwell(DWELL))
    before = wait_for(lambda: (lambda u: u if len(u) >= 2 else None)(
        store_urls(relate, graph)), 40, 2) or store_urls(relate, graph)
    text = wait_for(lambda: store_chunks(relate, graph) >= 2, 40, 2)
    if not report.check("two pages and their text are committed in the store",
                        len(before) == 2 and text,
                        f"{before}; chunks {store_chunks(relate, graph)}"):
        return
    chunks_before = store_chunks(relate, graph)
    pids = browser.children("relate")
    if not report.check("one relate process", len(pids) == 1, str(pids)):
        return
    old = pids[0]
    restarts = helper_row(settings, "relate:").get("restarts", 0)

    journal(f"-> SIGKILL relate pid {old}")
    os.kill(old, signal.SIGKILL)
    new = wait_for(lambda: [p for p in browser.children("relate") if p != old], 40, 1)
    report.check("the supervisor starts a new relate after the SIGKILL",
                 new and len(new) == 1, f"children: {browser.children('relate')}; "
                 f"row: {helper_row(settings, 'relate:')}")
    ready = wait_for(lambda: settings.section("memory").get("State") == "ready", 60, 1)
    report.check("memory is ready again", ready,
                 json.dumps(settings.section("memory"))[:200])
    row = helper_row(settings, "relate:")
    report.check("the status page counts the restart",
                 row.get("restarts", 0) > restarts and row.get("state") == "running",
                 str(row))
    after = store_urls(relate, graph)
    report.check("the store lost nothing committed (pages and text)",
                 after == before and store_chunks(relate, graph) == chunks_before,
                 f"before {before} / {chunks_before} chunks, after {after} / "
                 f"{store_chunks(relate, graph)} chunks")
    found = settings.call("caracolSearchMemory", "quagmireone", None, None, timeout=90)
    report.check("a search through the new relate finds an old page",
                 found["ok"] and any(r["url"].endswith("/one.html")
                                     for r in found["value"]), str(found)[:200])
    tab = browser.new_page(base + "/three.html")
    report.check("/three.html was visible for its dwell", tab.dwell(DWELL))
    third = wait_for(lambda: len(store_urls(relate, graph)) == 3 and
                     store_chunks(relate, graph) > chunks_before, 40, 2)
    report.check("a page seen after the restart is stored with its text", third,
                 f"{store_urls(relate, graph)}; chunks {store_chunks(relate, graph)}")
    report.check("still exactly one relate process",
                 len(browser.children("relate")) == 1, str(browser.children("relate")))

    settings.must("caracolSetMemoryEnabled", False)
    report.check("relate stops when memory is turned off",
                 wait_for(lambda: not browser.children("relate"), 30, 1),
                 str(browser.children("relate")))


# ------------------------------------------------------------------ helper ---

def step_helper(report, browser, settings, base):
    journal("== step helper")
    url = base + "/one.html"
    browser.new_page(url, new_window=True)
    point = fs.turn_on(report, settings, browser, "read_only")
    if not point:
        return
    report.check("the tab is listed before the signal", fs.find_tab(point, url))
    pids = browser.children("caracol_tabfs")
    if not report.check("one helper process", len(pids) == 1, str(pids)):
        return
    old = pids[0]
    restarts = helper_row(settings, "tabfs:").get("restarts", 0)

    journal(f"-> SIGTERM caracol_tabfs pid {old}")
    os.kill(old, signal.SIGTERM)
    gone = wait_for(lambda: old not in browser.children("caracol_tabfs"), 40, 1)
    report.check("the old helper exits after SIGTERM", gone)
    if not gone:
        raise fs.MountHung("the helper did not exit after SIGTERM")
    # The mount point is not touched until the mount table shows a mount again
    # that belongs to a NEW helper.
    back = wait_for(lambda: fs.is_mounted(point) and
                    [p for p in browser.children("caracol_tabfs") if p != old], 60, 1)
    report.check("the supervisor starts a new helper and the mount is back", back,
                 f"mounted: {fs.is_mounted(point)}; helpers: "
                 f"{browser.children('caracol_tabfs')}; "
                 f"row: {helper_row(settings, 'tabfs:')}")
    if not back:
        if fs.is_mounted(point):
            raise fs.MountHung("a mount is in the table but no new helper runs: "
                               "possible dead mount at " + point)
        return
    time.sleep(2)
    root, err = fs.ls(point)
    report.check("the new mount answers (root listing)",
                 root is not None and "tabs" in root, f"{root} {err}")
    report.check("the tab is listed again", fs.find_tab(point, url))
    report.check("exactly one helper and one NFS server",
                 len(browser.children("caracol_tabfs")) == 1 and
                 len(browser.children("go-nfsv4")) == 1,
                 f"{browser.children('caracol_tabfs')} {browser.children('go-nfsv4')}")
    row = helper_row(settings, "tabfs:")
    report.check("the status page counts the restart and says running",
                 row.get("restarts", 0) > restarts and row.get("state") == "running",
                 str(row))
    fs.turn_off(report, settings, browser)


# ------------------------------------------------------------------- stuck ---

def step_stuck(report, browser, settings, base):
    journal("== step stuck")
    browser.new_page(base + "/one.html", new_window=True)
    point = fs.turn_on(report, settings, browser, "read_only")
    if not point:
        return
    stay = 55   # Longer than the helper's stop_grace (30 s).
    journal(f"-> shell with cwd in the mount for {stay} s")
    shell = subprocess.Popen(["/bin/sh", "-c", 'cd "$0" && sleep "$1"', point, str(stay)],
                             cwd="/")
    time.sleep(2)
    if not report.check("the shell is inside the mount", shell.poll() is None,
                        f"exit {shell.returncode}"):
        fs.turn_off(report, settings, browser)
        return
    started = time.monotonic()
    settings.must("caracolSetTabFsMode", "off")
    time.sleep(8)
    report.check("8 s after mode off the mount is still there (busy)",
                 fs.is_mounted(point))
    report.check("the helper is still alive (it never exits while mounted)",
                 len(browser.children("caracol_tabfs")) == 1,
                 str(browser.children("caracol_tabfs")))
    row = helper_row(settings, "tabfs:")
    report.check("the status page says stopping", row.get("state") == "stopping",
                 str(row))
    stuck = wait_for(lambda: helper_row(settings, "tabfs:").get("state") == "stuck",
                     stay - 12, 1)
    report.check("after the grace the status page says stuck (and nothing is killed)",
                 stuck and len(browser.children("caracol_tabfs")) == 1 and
                 fs.is_mounted(point),
                 f"row {helper_row(settings, 'tabfs:')}, after "
                 f"{time.monotonic() - started:.0f} s")
    again = settings.call("caracolSetTabFsMode", "read_only", timeout=10)
    time.sleep(3)
    report.check("mode on again while stuck starts no second helper",
                 len(browser.children("caracol_tabfs")) == 1,
                 f"{again}; {browser.children('caracol_tabfs')}")
    settings.must("caracolSetTabFsMode", "off")

    journal("-> wait for the shell to leave the mount")
    try:
        shell.wait(stay + 30)
    except subprocess.TimeoutExpired:
        raise fs.MountHung(f"the shell (pid {shell.pid}) did not leave the mount")
    gone = wait_for(lambda: not fs.is_mounted(point), 30, 1)
    report.check("when the shell leaves, the mount goes away", gone)
    if not gone:
        raise fs.MountHung("the mount stayed after the shell left: " + point)
    report.check("the helper exits",
                 wait_for(lambda: not browser.children("caracol_tabfs"), 15, 1),
                 str(browser.children("caracol_tabfs")))
    cleared = wait_for(lambda: helper_row(settings, "tabfs:").get("state")
                       in (None, "stopped"), 15, 1)
    report.check("the stuck state clears on the status page", cleared,
                 str(helper_row(settings, "tabfs:")))
    # It must work again afterwards.
    point = fs.turn_on(report, settings, browser, "read_only")
    if point:
        root, err = fs.ls(point)
        report.check("a new mount works after the stuck one cleared",
                     root is not None and "tabs" in root, f"{root} {err}")
        fs.turn_off(report, settings, browser)


# -------------------------------------------------------------------- main ---

report = Report("10 helper lifecycle " + "+".join(STEPS))
if set(STEPS) & {"helper", "stuck"} and not fs.preflight(report):
    report.finish()
base, server = serve_pages(PAGES)
browser = Browser()
try:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    for step in STEPS:
        {"relate": step_relate, "helper": step_helper,
         "stuck": step_stuck}[step](report, browser, settings, base)
except fs.MountHung as hung:
    browser.leave_running = True
    report.check("the mount and its helper behave within the time limits", False,
                 str(hung))
    report.info("STOPPED. The browser is left running (pid %d). Do not kill it; look "
                "at chrome://caracol and at /sbin/mount." % browser.pid)
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

if not browser.leave_running:
    browser.close(wait=60)
    report.check("the browser exits cleanly", browser.process.returncode == 0,
                 f"exit code {browser.process.returncode}")
    report.check("after the browser exits no mount is left in the profile",
                 not fs.is_mounted(fs.mount_point(browser)),
                 "DEAD MOUNT? " + fs.mount_point(browser))
    left = subprocess.run(["/usr/bin/pgrep", "-f", browser.user_data_dir],
                          capture_output=True, text=True).stdout.split()
    report.check("no process of this profile is left", not left, str(left))
    browser.remove_profile()
report.finish()
