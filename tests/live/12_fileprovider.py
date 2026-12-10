#!/usr/bin/env python3
"""Check 12, TabFS on Apple File Provider over XPC (docs/contracts/tabfs_protocol.md §9): backend fileprovider, mode read_only -> the
CloudStorage folder from the status appears and lists live tabs; title.txt
follows a title change within 5 s; read_only blocks a write to url.txt;
read_write navigates through `echo URL > url.txt` within 5 s; with scripts on an
eval file gives a .result within 5 s; a private tab is never listed; no socket
file and no relate / caracol_llm helper exists while the browser runs; a killed
extension comes back and the folder follows the browser again; /sbin/mount never
shows a FUSE or NFS mount.

Life cycle of the domain (tabfs_protocol.md 9.1): mode off and a browser quit
remove the folder within 2 s (no folder while the browser does not run); a
restart with the same profile and other tabs lists exactly the current tabs and
reads title.txt of a new tab within 2 s of the path appearing; after a SIGKILL of
the browser the extension removes its own domain (folder gone or empty within
5 s) and the next start lists the current tabs again within 2 s.

Nothing is mounted. Run it alone, with nothing else running, only in a window
that `lead` opened. Every step has a time limit (SIGALRM) and fsync'd journal
lines before and after it (results/12_fileprovider.journal). Every file
operation runs in a child process with a 10 s limit (tabfs_live.run); a child
that passes it is left alone and the check stops.

A write is judged by its effect in the browser (read through DevTools), never by
the exit code: File Provider uploads after the writer has closed the file.

Environment (besides cdp.py's):
  CARACOL_FP_GROUP        app group (default <TEAM_ID>.<BUNDLE_ID> from
                          caracol.conf)
  CARACOL_FP_ALLOW_OTHER  1 = run although another Caracol process runs
                          (another app copy registers the same extension ID;
                          macOS may run that copy's extension for our domain)
"""
import contextlib
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time

from cdp import (REPO, Browser, CdpError, Report, Settings, helpers_dir, journal,
                 mount_lines, serve_pages, wait_for)
import tabfs_live as fs

# Every read in CloudStorage runs under materialize (a process without it gets
# EDEADLK from a dataless File Provider file), still in a child with a time limit.
HERE = os.path.dirname(os.path.abspath(__file__))
MATERIALIZE = os.path.join(HERE, "materialize")
if not os.access(MATERIALIZE, os.X_OK):
    subprocess.run(["cc", "-O2", "-o", MATERIALIZE, MATERIALIZE + ".c"], check=True,
                   timeout=60)
_plain_run = fs.run
fs.run = lambda args, limit=fs.LIMIT: _plain_run([MATERIALIZE, *args], limit)

FRESH = 5  # seconds: the plan's limit for a change to show
LIFE = 2   # seconds: folder gone after mode off / quit; tabs listed after a start
CRASH = 5  # seconds: folder gone or empty after a SIGKILL of the browser
FILL = " More words, so that the page has a body text of some length."
PAGES = {
    "/alpha.html": ("Caracol fp alpha", "The text of page alpha." + FILL),
    "/beta.html": ("Caracol fp beta", "The text of page beta." + FILL),
    "/gamma.html": ("Caracol fp gamma", "The text of the private page." + FILL),
    "/delta.html": ("Caracol fp delta", "The text of page delta." + FILL),
    "/epsilon.html": ("Caracol fp epsilon", "The text of page epsilon." + FILL),
    "/zeta.html": ("Caracol fp zeta", "The text of page zeta." + FILL),
    "/eta.html": ("Caracol fp eta", "The text of page eta." + FILL),
}
CLOUD = os.path.realpath(os.path.expanduser("~/Library/CloudStorage"))


class StepTimeout(Exception):
    pass


@contextlib.contextmanager
def step(name, limit=60):
    """Journal line (fsync) before and after; StepTimeout after `limit` s."""
    journal(f"-> step {name} (limit {limit} s)")

    def fire(signum, frame):
        raise StepTimeout(f"step '{name}' passed its limit of {limit} s")

    old = signal.signal(signal.SIGALRM, fire)
    signal.alarm(limit)
    start = time.monotonic()
    outcome = "error"
    try:
        yield
        outcome = "done"
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
        journal(f"<- step {name} {outcome} after {time.monotonic() - start:.1f} s")


# ------------------------------------------------------------------ setup ---

def read_conf(path, key):
    try:
        with open(path) as f:
            for line in f:
                m = re.match(rf"\s*{key}=(\S+)", line)
                if m:
                    return m.group(1).strip("\"'")
    except OSError:
        pass
    return None


def app_group():
    group = os.environ.get("CARACOL_FP_GROUP")
    if group:
        return group
    team = read_conf(os.path.join(REPO, "caracol.conf"), "TEAM_ID")
    bundle = read_conf(os.path.join(REPO, "caracol.conf"), "BUNDLE_ID")
    return f"{team}.{bundle}" if team and bundle else None


def fuse_or_nfs():
    """Mount lines of a FUSE or NFS file system (FUSE-T, macFUSE, any NFS).
    Not "fskit": macOS mounts plain exFAT disks through FSKit too."""
    return [line for line in mount_lines()
            if re.search(r"fuse|nfs", line, re.IGNORECASE)]


def other_caracols(app):
    """Pids of Caracol browser processes that are not ours (main binary only)."""
    out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                         text=True, timeout=10).stdout
    binary = os.path.basename(app).removesuffix(".app")
    found = []
    for line in out.splitlines():
        pid, _, comm = line.strip().partition(" ")
        if comm.strip().endswith(f".app/Contents/MacOS/{binary}"):
            found.append(int(pid))
    return found


def exists(path):
    code, _, _ = fs.run(["/bin/test", "-e", path])
    return code == 0


def writable(path):
    code, _, _ = fs.run(["/bin/test", "-w", path])
    return code == 0


def shell_echo(text, path):
    """`echo TEXT > PATH` in /bin/sh, the data as arguments (never as script
    text). 'ok' or the shell's error text."""
    code, _, err = fs.run(["/bin/sh", "-c", 'echo "$1" > "$2"', "sh", text, path])
    return "ok" if code == 0 else (err.strip()[-100:] or f"exit {code}")


def folder_gone(path, empty_ok=False):
    """True when `path` does not exist (or, with empty_ok, has no entry)."""
    if not exists(path):
        return True
    names, _ = fs.ls(path)
    return empty_ok and names is not None and not names


def wait_gone(path, limit, empty_ok=False):
    """Milliseconds until the folder is gone, or None after `limit` s."""
    started = time.monotonic()
    while not folder_gone(path, empty_ok):
        if time.monotonic() - started > limit:
            return None
        time.sleep(0.05)
    return round((time.monotonic() - started) * 1000)


def list_tabs(path):
    """{tab id: url} of tabs/by-id, or None when the folder does not list."""
    ids, _ = fs.ls(os.path.join(path, "tabs", "by-id"))
    if ids is None:
        return None
    urls = {}
    for tab_id in ids:
        text, _ = fs.cat(os.path.join(path, "tabs", "by-id", tab_id, "url.txt"))
        urls[tab_id] = (text or "").strip()
    return urls


def user_path(settings):
    """The CloudStorage path from the TabFS status ("Path" row), or ''."""
    path = settings.section("tabfs").get("Path") or ""
    if not path:
        tabfs = settings.state().get("tabfs") or {}
        path = tabfs.get("path") or "" if isinstance(tabfs, dict) else ""
    return path


def sockets_under(path):
    """Socket files below `path` (find in a child process: a macOS privacy prompt
    for another app's container must not hang the check). (list, error)."""
    code, out, err = fs.run(["/usr/bin/find", path, "-type", "s"], limit=15)
    if code != 0:
        return None, err.strip()[-150:] or f"exit {code}"
    return [line for line in out.splitlines()
            if os.path.basename(line) != "SingletonSocket"], ""


def extension_pids(appex):
    """Pids of the File Provider extension running from `appex` (this copy)."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True,
                         text=True, timeout=10).stdout
    roots = {appex, os.path.realpath(appex)}
    return [int(line.split(None, 1)[0]) for line in out.splitlines()
            if any(line.split(None, 1)[-1].startswith(r + "/Contents/MacOS/")
                   for r in roots)]


# ------------------------------------------------------------------- main ---

report = Report("12 fileprovider")
app = None
try:
    from cdp import find_app
    app = find_app()
except SystemExit as e:
    report.skip("every File Provider check", str(e))
    report.finish()

with step("preflight", 30):
    early = fuse_or_nfs()
    if early:
        report.skip("every File Provider check",
                    "a FUSE or NFS mount exists before the start; this check proves that "
                    "none appears, and the machine rules forbid work beside one: "
                    + " | ".join(early))
        report.finish()
    others = other_caracols(app)
    if others and os.environ.get("CARACOL_FP_ALLOW_OTHER") != "1":
        report.skip("every File Provider check",
                    f"other Caracol processes run (pids {others}); another app copy "
                    "registers the same extension ID. Quit them, or "
                    "set CARACOL_FP_ALLOW_OTHER=1")
        report.finish()
    group = app_group()
    appex = os.path.join(app, "Contents", "PlugIns", "CaracolFileProvider.appex")
    if not report.check("the app has Contents/PlugIns/CaracolFileProvider.appex",
                        os.path.isdir(appex), appex):
        report.finish()
    with open(os.path.join(appex, "Contents", "Info.plist"), "rb") as f:
        import plistlib
        appex_id = plistlib.load(f).get("CFBundleIdentifier", "")
    plugins = subprocess.run(["/usr/bin/pluginkit", "-m", "-A", "-D", "-v", "-i", appex_id],
                             capture_output=True, text=True, timeout=15).stdout
    report.info("pluginkit: " + (plugins.strip().replace("\n", " | ") or "(nothing)"))
    report.check("pluginkit lists the appex inside the app under test",
                 os.path.realpath(appex) in plugins or appex in plugins,
                 f"{appex_id}: {plugins.strip()[:300]}")
    leftovers = [n for n in (os.listdir(CLOUD) if os.path.isdir(CLOUD) else [])
                 if "TabFS" in n]
    if leftovers:
        report.info(f"CloudStorage already has {leftovers} (another profile, or left "
                    "by a crash)")

base, server = serve_pages(PAGES)
alpha, beta, gamma, delta, epsilon, zeta, eta = (
    base + f"/{n}.html" for n in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta"))
# A fixed profile: the domain id comes from the profile path, and macOS keeps
# the user's "switched on" only for that domain. Switch on Caracol once in
# System Settings > Login Items & Extensions > File Providers.
FP_PROFILE = os.path.expanduser(os.environ.get("CARACOL_FP_PROFILE",
                                               "~/caracol-fp-test-profile"))
os.makedirs(FP_PROFILE, exist_ok=True)
browser = Browser(user_data_dir=FP_PROFILE)
point = None


def mounts_clear(where):
    lines = fuse_or_nfs()
    return report.check(f"no FUSE or NFS mount ({where})", not lines, " | ".join(lines))


def private_absent(where):
    tab = fs.find_tab(point, gamma)
    titles, _ = fs.ls(os.path.join(point, "tabs", "by-title"))
    report.check(f"the private tab is in no listing ({where})",
                 tab is None and not any("gamma" in t for t in titles or []),
                 f"by-id match {tab}; by-title {titles}")


def restart(label, old_urls, new_urls):
    """Starts the browser again on the same profile with two new pages, mode
    read_only; checks the folder lists exactly the current tabs and that title.txt
    of a new tab reads, both within LIFE s of the folder appearing (ms printed)."""
    global browser, settings, point
    # Only our test pages: chrome://caracol and about:blank are in every session.
    old_urls = {u for u in old_urls if u.startswith(base)} - set(new_urls)
    browser = Browser(user_data_dir=FP_PROFILE)
    settings = Settings(browser)
    if not report.check(f"{label}: chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    pages = [browser.new_page(u, new_window=(i == 0)) for i, u in enumerate(new_urls)]
    settings.call("caracolSetTabFsBackend", "fileprovider")
    settings.must("caracolSetTabFsMode", "read_only")
    path = wait_for(lambda: user_path(settings), 30, 1)
    if not report.check(f"{label}: the status shows a path under ~/Library/CloudStorage",
                        path and os.path.realpath(path).startswith(CLOUD + os.sep),
                        repr(path)):
        raise SystemExit
    point = path
    if not report.check(f"{label}: the folder appears",
                        wait_for(lambda: exists(point), 30, 0.05), point):
        raise SystemExit
    appeared = time.monotonic()

    def listed():
        tabs = list_tabs(point) or {}
        urls = set(tabs.values())
        ok = (set(new_urls) <= urls and not urls & old_urls
              and len(tabs) == len(browser.page_urls()))
        return tabs, ok

    tabs, ok = listed()
    while not ok and time.monotonic() < appeared + 10:
        time.sleep(0.05)
        tabs, ok = listed()
    ms = round((time.monotonic() - appeared) * 1000)
    report.check(f"{label}: the folder lists exactly the current tabs within {LIFE} s of "
                 f"the path ({ms} ms)", ok and ms <= LIFE * 1000,
                 f"listed {tabs}; browser pages {browser.page_urls()}; "
                 f"previous session {sorted(old_urls)}")
    report.info(f"{label}: tabs listed {ms} ms after the path appeared")

    tab = next((i for i, u in tabs.items() if u == new_urls[0]), None)
    want = pages[0].evaluate("document.title")
    seen = tab and wait_for(
        lambda: (fs.cat(os.path.join(point, "tabs", "by-id", tab, "title.txt"))[0] or ""
                 ).strip() == want, 10, 0.05)
    ms = round((time.monotonic() - appeared) * 1000)
    report.check(f"{label}: title.txt of a new tab reads within {LIFE} s of the path "
                 f"({ms} ms)", bool(seen) and ms <= LIFE * 1000,
                 f"tab {tab}, wanted {want!r}")
    report.info(f"{label}: title.txt of a new tab readable {ms} ms after the path appeared")
    mounts_clear(label)


try:
    with step("start and settings", 60):
        settings = Settings(browser)
        if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                            settings.title()):
            raise SystemExit
        page = browser.new_page(alpha, new_window=True)
        browser.new_page(gamma, context=browser.new_private_context())
        answer = settings.call("caracolSetTabFsBackend", "fileprovider")
        report.check("caracolSetTabFsBackend accepts fileprovider", answer.get("ok"),
                     str(answer))
        report.check("the status names the File Provider backend",
                     settings.section("tabfs").get("Backend") == "fileprovider",
                     str(settings.section("tabfs")))
        mounts_clear("mode off, at the start")

    # ---------------------------------------------------------- read_only ---
    with step("read_only: the folder appears", 150):
        settings.must("caracolSetTabFsMode", "read_only")
        path = wait_for(lambda: user_path(settings), 30, 1)
        if not report.check("mode read_only: the status shows a path under "
                            "~/Library/CloudStorage", path and
                            os.path.realpath(path).startswith(CLOUD + os.sep),
                            f"path {path!r}; status {settings.section('tabfs')}"):
            report.info("If the path stays empty: System Settings > General > Login Items "
                        "& Extensions > File Providers may need Caracol switched on.")
            raise SystemExit
        point = path
        report.check("the folder exists", wait_for(lambda: exists(point), 20, 1), point)
        took = time.monotonic()
        connected = wait_for(
            lambda: settings.section("tabfs").get("Extension") == "connected", 90, 1)
        report.check("the browser connects to the extension over XPC",
                     connected, f"after {time.monotonic() - took:.0f} s; "
                     f"status {settings.section('tabfs')}")
        report.check("no FUSE helper process runs",
                     not browser.children("caracol_tabfs"),
                     str(browser.children("caracol_tabfs")))
        mounts_clear("read_only, folder up")

    with step("read_only: list and read", 60):
        root, err = fs.ls(point)
        report.check("the root lists tabs and windows",
                     root is not None and {"tabs", "windows"} <= set(root), f"{root} {err}")
        tab = wait_for(lambda: fs.find_tab(point, alpha), 20, 1)
        if not report.check("ls tabs/by-id: the alpha tab is there (url.txt matches)", tab,
                            str(fs.ls(os.path.join(point, "tabs", "by-id")))):
            raise SystemExit
        tab_dir = os.path.join(point, "tabs", "by-id", tab)
        title, err = fs.cat(os.path.join(tab_dir, "title.txt"))
        report.check("cat title.txt equals the tab title",
                     title is not None and title.strip() == page.evaluate("document.title"),
                     f"{title!r} {err}")
        private_absent("read_only")

    with step("read_only: title change", 30):
        renamed = "Caracol fp alpha, renamed for the freshness check"
        page.evaluate("document.title = %s" % json.dumps(renamed))
        started = time.monotonic()
        seen = wait_for(lambda: (fs.cat(os.path.join(tab_dir, "title.txt"))[0] or "")
                        .strip() == renamed, FRESH + 1, 0.5)
        took = time.monotonic() - started
        report.check(f"title.txt shows a title change within {FRESH} s",
                     seen and took <= FRESH,
                     f"after {took:.1f} s: {fs.cat(os.path.join(tab_dir, 'title.txt'))[0]!r}")
        report.info(f"title change visible after {took:.1f} s")

    with step("read_only: write to url.txt", 60):
        pages_before = sorted(browser.page_urls())
        url_file = os.path.join(tab_dir, "url.txt")
        result = shell_echo(beta, url_file)
        report.info(f"read_only echo > url.txt: {result} (information only)")
        time.sleep(FRESH)
        report.check("read_only: a write to url.txt does not navigate the tab",
                     page.url() == alpha and sorted(browser.page_urls()) == pages_before,
                     f"tab at {page.url()}; pages {browser.page_urls()}")
        back = wait_for(lambda: (fs.cat(url_file)[0] or "").strip() == alpha, 10, 1)
        report.check("read_only: url.txt in the folder shows the tab's URL again "
                     "(the refused edit is not kept)", back,
                     repr(fs.cat(url_file)[0]))
        ghost = os.path.join(tab_dir, "ghost.txt")
        result = fs.touch(ghost)
        report.info(f"read_only touch ghost.txt: {result}")
        time.sleep(FRESH)
        names, _ = fs.ls(tab_dir)
        report.check("read_only: a file made in a tab folder does not stay (no ghost)",
                     names is not None and "ghost.txt" not in names, str(names))

    with step("transport: XPC, no socket, no helper programs", 60):
        status = json.dumps(settings.section("tabfs"))
        report.check("the status shows no signing error (XPC connected)",
                     "signed build" not in status, status)
        cont = os.path.join(os.path.expanduser("~/Library/Group Containers"), group or "?")
        for where in (cont, browser.user_data_dir):
            found, err = sockets_under(where)
            if found is None:
                report.skip(f"no socket file in {where}", f"find failed: {err}")
            else:
                report.check(f"no socket file in {where}", not found, str(found[:5]))
        for name in ("relate", "caracol_llm"):
            report.check(f"no {name} process runs", not browser.children(name),
                         str(browser.children(name)))
            program = os.path.join(helpers_dir(app), name)
            report.check(f"the app has no Helpers/{name} program",
                         not os.path.exists(program), program)

    with step("extension killed: comes back, folder follows the browser", 90):
        pids = extension_pids(appex)
        report.info(f"extension pids of this copy: {pids}")
        if not pids:
            report.skip("extension restart", "no extension process of this copy found "
                        "(another registered copy may serve the domain)")
        else:
            for pid in pids:
                os.kill(pid, signal.SIGKILL)
            renamed = "Caracol fp alpha, after the extension restart"
            page.evaluate("document.title = %s" % json.dumps(renamed))
            started = time.monotonic()
            seen = wait_for(lambda: (fs.cat(os.path.join(tab_dir, "title.txt"))[0] or "")
                            .strip() == renamed, 30, 1)
            took = time.monotonic() - started
            report.check("after SIGKILL of the extension, title.txt shows a new title "
                         "within 30 s (relaunch, reconnect, working set signalled)",
                         seen, f"after {took:.1f} s: "
                         f"{fs.cat(os.path.join(tab_dir, 'title.txt'))[0]!r}")
            report.info(f"new title visible {took:.1f} s after the kill; extension pids "
                        f"now {extension_pids(appex)}")
            report.info("status after the restart: " + json.dumps(settings.section("tabfs")))

    # --------------------------------------------------------- read_write ---
    with step("read_write: echo URL > url.txt", 90):
        settings.must("caracolSetTabFsMode", "read_write")
        started = time.monotonic()
        ready = wait_for(lambda: writable(url_file), 20, 0.5)
        report.check("read_write: url.txt becomes writable in the folder", ready,
                     "still not writable 20 s after the mode change (review D1)")
        report.info(f"url.txt writable {time.monotonic() - started:.1f} s after the "
                    "mode change")
        result = shell_echo(beta, url_file)
        started = time.monotonic()
        moved = page.wait_url(beta, FRESH + 1)
        took = time.monotonic() - started
        report.check(f"read_write: echo URL > url.txt navigates the tab within {FRESH} s",
                     moved and took <= FRESH,
                     f"write: {result}; after {took:.1f} s the tab is at {page.url()}")
        report.info(f"navigated after {took:.1f} s (write: {result})")
        private_absent("read_write")
        mounts_clear("read_write")

    with step("scripts on: eval file", 90):
        settings.must("caracolSetTabFsAllowScripts", True)
        tab = wait_for(lambda: fs.find_tab(point, beta), 15, 1) or tab
        tab_dir = os.path.join(point, "tabs", "by-id", tab)
        evals = os.path.join(tab_dir, "evals")
        listed = wait_for(lambda: "evals" in (fs.ls(tab_dir)[0] or []), 15, 1)
        report.check("scripts on: evals is listed in the tab folder", listed,
                     str(fs.ls(tab_dir)))
        result = fs.write_new(os.path.join(evals, "fp.js"), "6 * 7")
        report.info(f"write evals/fp.js: {result}")
        started = time.monotonic()
        value = wait_for(lambda: fs.cat(os.path.join(evals, "fp.js.result"))[0],
                         FRESH + 1, 0.5)
        took = time.monotonic() - started
        report.check(f"an eval file gives <name>.result = 42 within {FRESH} s",
                     value is not None and value.strip() == "42" and took <= FRESH,
                     f"after {took:.1f} s: {value!r}")
        settings.must("caracolSetTabFsAllowScripts", False)
        private_absent("scripts on")

    # --------------------------------------------------------------- off ---
    with step("mode off removes the folder", 60):
        settings.must("caracolSetTabFsMode", "off")
        ms = wait_gone(point, LIFE)
        report.check(f"mode off: the folder is gone within {LIFE} s (no folder while off)",
                     ms is not None, f"still there {LIFE} s after the mode change: {point}")
        report.info(f"folder gone {ms} ms after mode off")
        report.check("mode off: the status shows no path",
                     wait_for(lambda: not user_path(settings), 10, 1),
                     str(settings.section("tabfs")))
        mounts_clear("mode off")

    # ------------------------------------------------- quit with mode on ---
    with step("browser quit with mode on", 120):
        settings.must("caracolSetTabFsMode", "read_only")
        path = wait_for(lambda: user_path(settings), 30, 1)
        report.check("mode read_only again: the folder is back",
                     path and wait_for(lambda: exists(path), 20, 1), repr(path))
        point = path or point
        private_absent("before the quit")
        before = wait_for(lambda: list_tabs(point), 20, 1) or {}
        report.info(f"tabs before the quit: {before}")
        browser.close(wait=40)
        ms = wait_gone(point, LIFE)
        report.check(f"browser quit with mode on: the folder is gone within {LIFE} s "
                     "(removed at quit)", ms is not None, point)
        report.info(f"folder gone {ms} ms after the browser process ended")
        mounts_clear("after the quit")
        # Review X3: the extension's listing cache holds tabs/by-title names. It lives in
        # the app group container (listing-<domain id>.bin) only while the domain exists.
        bundle = appex_id.rsplit(".FileProvider", 1)[0]
        groups = glob.glob(os.path.expanduser(f"~/Library/Group Containers/*.{bundle}"))
        def caches_left():
            return [os.path.join(g, n) for g in groups for n in os.listdir(g)
                    if n.startswith("listing-") and n.endswith(".bin")]
        if groups:
            gone = wait_for(lambda: not caches_left(), 3, 0.2)
            report.check("after the quit no listing cache with page titles is left in the "
                         "app group container", gone, str(caches_left()))
        else:
            report.skip("listing cache after the quit", f"no group container for {bundle}")

    # ------------------------------------------------------------ restart ---
    with step("restart with other tabs", 150):
        restart("restart", before.values(), (delta, epsilon))

    # -------------------------------------------------------------- crash ---
    with step("crash: SIGKILL of the browser", 150):
        before = list_tabs(point) or {}
        report.info(f"tabs before the SIGKILL: {before}")
        os.kill(browser.pid, signal.SIGKILL)
        browser.process.wait(10)
        browser.close(wait=5)
        ms = wait_gone(point, CRASH, empty_ok=True)
        report.check(f"SIGKILL of the browser: the folder is gone (or empty) within "
                     f"{CRASH} s (the extension removes its own domain)", ms is not None,
                     f"{point} still lists {fs.ls(point)} after {CRASH} s")
        report.info(f"folder gone or empty {ms} ms after the SIGKILL")
        mounts_clear("after the SIGKILL")
    with step("restart after the crash", 150):
        restart("restart after the crash", before.values(), (zeta, eta))
except (StepTimeout, fs.MountHung) as stuck:
    report.check("every step ends within its time limit", False, str(stuck))
    report.info("STOPPED. The journal (results/12_fileprovider.journal) names the step.")
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

with step("close", 90):
    browser.close(wait=40)
    browser.remove_profile()
    if point:
        report.check(f"final quit with mode on: the folder is gone within {LIFE} s",
                     wait_gone(point, LIFE) is not None, point)
report.finish()
