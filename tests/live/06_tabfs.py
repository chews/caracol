#!/usr/bin/env python3
"""Check 6, TabFS: the mount lists live tabs; read_only blocks every write;
read_write navigates through url.txt and refuses file: and javascript: URLs;
private tabs never appear.

Plan: Phase 2 and Phase 3 "Verify"; acceptance item 2.
SKIPs while any FUSE-T mount exists before the start (see tabfs_live.py).
A write is judged by its EFFECT in the browser (read through DevTools); the
error code is printed as information, because the NFS client can report it
late or not at all.
"""
import os
import time

from cdp import Browser, CdpError, Report, Settings, serve_pages, wait_for
import tabfs_live as fs

FILL = " More words, so that the page has a body text of some length."
PAGES = {
    "/alpha.html": ("Caracol live alpha", "The text of page alpha is quince-alpha." + FILL),
    "/beta.html": ("Caracol live beta", "The text of page beta is quince-beta." + FILL),
    "/gamma.html": ("Caracol live gamma", "The text of the private page." + FILL),
    "/delta.html": ("Caracol live delta", "The text of page delta." + FILL),
}

report = Report("06 tabfs")
if not fs.preflight(report):
    report.finish()
base, server = serve_pages(PAGES)
alpha, beta = base + "/alpha.html", base + "/beta.html"

browser = Browser()
keep_running = False
try:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    page = browser.new_page(alpha, new_window=True)
    private = browser.new_page(base + "/gamma.html",
                               context=browser.new_private_context())

    # ---------------------------------------------------------- read_only ---
    point = fs.turn_on(report, settings, browser, "read_only")
    if not point:
        raise SystemExit
    root, err = fs.ls(point)
    report.check("the root lists tabs, windows, runtime, extensions, claude",
                 root is not None and {"tabs", "windows", "runtime", "extensions",
                                       "claude"} <= set(root), f"{root} {err}")
    report.check("no memory folder while memory is off",
                 root is not None and "memory" not in root, str(root))
    tab = fs.find_tab(point, alpha)
    if not report.check("the alpha tab is under tabs/by-id (url.txt matches)", tab,
                        str(fs.ls(os.path.join(point, "tabs", "by-id")))):
        raise SystemExit
    tab_dir = os.path.join(point, "tabs", "by-id", tab)
    title, err = fs.cat(os.path.join(tab_dir, "title.txt"))
    report.check("title.txt is the page title",
                 title is not None and title.strip() == "Caracol live alpha",
                 f"{title!r} {err}")
    text, err = fs.cat(os.path.join(tab_dir, "text.txt"))
    report.check("text.txt is the page text", text is not None and "quince-alpha" in text,
                 f"{(text or '')[:80]!r} {err}")
    html, err = fs.cat(os.path.join(tab_dir, "body.html"))
    report.check("body.html is the page HTML", html is not None and "<h1>" in html,
                 f"{(html or '')[:80]!r} {err}")
    listing, _ = fs.ls(tab_dir)
    report.check("script folders are not listed (evals, watches)",
                 listing is not None and not {"evals", "watches"} & set(listing),
                 str(listing))
    by_title, _ = fs.ls(os.path.join(point, "tabs", "by-title"))
    entry = next((e for e in by_title or [] if e.endswith("." + tab)), None)
    report.check("tabs/by-title has the tab as <title>.<id>",
                 entry is not None and entry.startswith("Caracol_live_alpha"),
                 str(by_title))
    report.check("the private tab is in no listing",
                 fs.find_tab(point, base + "/gamma.html") is None and
                 not any("gamma" in e for e in by_title or []), str(by_title))
    routes, _ = fs.cat(os.path.join(point, "runtime", "routes.html"))
    report.check("runtime/routes.html documents the routes",
                 routes is not None and "tabs/by-id" in routes)

    # st_size must follow the content within a few seconds (the helper asks
    # for a 1 s attribute cache; the train 1 helper could be 60 s stale).
    renamed = "Caracol live alpha with a much longer title than before"
    page.evaluate("document.title = %r" % renamed)
    started = time.monotonic()
    time.sleep(2.5)
    reported = fs.size(os.path.join(tab_dir, "title.txt"))
    title, _ = fs.cat(os.path.join(tab_dir, "title.txt"))
    took = time.monotonic() - started
    report.check("title.txt: st_size and content are fresh within 5 s of a change",
                 took < 5 and title is not None and title.strip() == renamed and
                 reported == len((renamed + "\n").encode()),
                 f"after {took:.1f} s: st_size {reported}, content {title!r}")
    page.evaluate("document.title = 'Caracol live alpha'")

    pages_before = sorted(browser.page_urls())

    def unchanged(what):
        time.sleep(2)
        same = page.url() == alpha and sorted(browser.page_urls()) == pages_before
        report.check(f"read_only: {what}: nothing changed in the browser", same,
                     f"tab at {page.url()}; pages {browser.page_urls()}")

    for what, action in [
        ("write url.txt", lambda: fs.write(os.path.join(tab_dir, "url.txt"), beta)),
        ("write tabs/create", lambda: fs.write(os.path.join(point, "tabs", "create"),
                                               beta)),
        ("write control remove", lambda: fs.write(os.path.join(tab_dir, "control"),
                                                  "remove")),
        ("rm tabs/by-title/<tab>", lambda: fs.remove(
            os.path.join(point, "tabs", "by-title", entry or "x.0"))),
        ("create evals/x.js", lambda: fs.touch(os.path.join(tab_dir, "evals", "x.js"))),
        ("mkdir at the root", lambda: fs.mkdir(os.path.join(point, "newdir"))),
    ]:
        result = action()
        report.check(f"read_only: {what} returns an error", result != "ok", result)
        report.info(f"{what}: {result}")
        unchanged(what)

    # --------------------------------------------------------- read_write ---
    settings.must("caracolSetTabFsMode", "read_write")
    time.sleep(1)
    took, result = fs.write_until(os.path.join(tab_dir, "url.txt"), beta + "\n",
                                  lambda: page.url() == beta)
    report.check("read_write: writing url.txt navigates the tab", took is not None,
                 f"write: {result}; tab at {page.url()}")
    if took is not None:
        report.info(f"navigated {took:.0f} s after the mode change (over 5 s = the NFS "
                    "client still had the read-only mode bits cached)")

    for what, bad in [("file:", "file:///etc/passwd"),
                      ("javascript:", "javascript:document.title='pwned'"),
                      ("chrome:", "chrome://settings/"),
                      ("view-source:", "view-source:" + alpha)]:
        result = fs.write(os.path.join(tab_dir, "url.txt"), bad)
        time.sleep(2)
        ok = page.url() == beta and page.evaluate("document.title") == "Caracol live beta"
        report.check(f"read_write: a {what} URL in url.txt is refused", ok,
                     f"write: {result}; tab at {page.url()}, title "
                     f"{page.evaluate('document.title')!r}")
        report.info(f"{what} write: {result}")
    count = len(browser.page_urls())
    result = fs.write(os.path.join(point, "tabs", "create"), "file:///etc/passwd")
    time.sleep(2)
    report.check("read_write: tabs/create refuses a file: URL",
                 len(browser.page_urls()) == count and
                 not any(u.startswith("file:") for u in browser.page_urls()),
                 f"write: {result}; pages {browser.page_urls()}")
    took, result = fs.write_until(os.path.join(point, "tabs", "create"),
                                  base + "/delta.html",
                                  lambda: base + "/delta.html" in browser.page_urls())
    report.check("read_write: tabs/create opens an http tab", took is not None,
                 f"write: {result}; pages {browser.page_urls()}")
    listing, _ = fs.ls(tab_dir)
    report.check("read_write, scripts off: evals and watches are still not listed",
                 listing is not None and not {"evals", "watches"} & set(listing),
                 str(listing))
    result = fs.touch(os.path.join(tab_dir, "evals", "x.js"))
    report.check("read_write, scripts off: an eval file cannot be made", result != "ok",
                 result)
    report.check("the private tab is still in no listing",
                 fs.find_tab(point, base + "/gamma.html") is None)

    # ------------------------------------------------- back to read_only ---
    settings.must("caracolSetTabFsMode", "read_only")
    time.sleep(1)
    result = fs.write(os.path.join(tab_dir, "url.txt"), alpha)
    time.sleep(2)
    report.check("back in read_only a write changes nothing again", page.url() == beta,
                 f"write: {result}; tab at {page.url()}")

    fs.turn_off(report, settings, browser)
except fs.MountHung as hung:
    keep_running = browser.leave_running = True
    report.check("the mount answers within the time limit", False, str(hung))
    report.info("STOPPED. The browser is left running (pid %d) so that the helper can "
                "still unmount. Do not kill it; look at chrome://caracol." % browser.pid)
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

if not keep_running:
    browser.close(wait=60)
    report.check("after the browser exits no mount is left in the profile",
                 not fs.is_mounted(fs.mount_point(browser)),
                 "DEAD MOUNT? " + fs.mount_point(browser))
    browser.remove_profile()
report.finish()
