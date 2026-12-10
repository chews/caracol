#!/usr/bin/env python3
"""Dry run of the driver against a stock Chromium (no chrome://caracol there).
Proves: start, DevTools WebSocket, flat sessions, chrome:// pages, the page's
own sendWithPromise, a second window, a private context, process and mount
listing, clean exit.

  ./dryrun_stock.py [path/to/Chromium.app]
"""
import json
import os
import sys

from cdp import (Browser, CdpError, REPO, Report, SEND, fuse_t_mounts, serve_pages,
                 tree_files)

if len(sys.argv) < 2:
    sys.exit("usage: dryrun_stock.py <stock Chromium.app>")
app = sys.argv[1]
report = Report("dry run against " + os.path.basename(app))

base, server = serve_pages({"/": ("Dry run", "A page of the dry run.")})

with Browser(app=app) as browser:
    version = browser.http("/json/version")
    report.check("DevTools HTTP endpoint answers", "Browser" in version, str(version)[:80])
    report.info(version.get("Browser", ""))

    page = browser.new_page("chrome://version/")
    report.check("chrome://version loads (title About Version)",
                 page.evaluate("document.title") == "About Version",
                 page.evaluate("document.title"))
    answer = page.evaluate(SEND % (json.dumps("requestVariationInfo"), json.dumps([False])))
    report.check("the page's own sendWithPromise works from Runtime.evaluate",
                 answer.get("ok") is True, str(answer)[:120])

    missing = browser.new_page("chrome://caracol/")
    report.check("chrome://caracol does not exist in the stock app",
                 missing.evaluate("document.title") != "Caracol",
                 missing.evaluate("document.title"))

    web = browser.new_page(base + "/", new_window=True)
    report.check("a web page loads in a second window",
                 web.url().startswith(base), web.url())
    report.info("visibilityState of the new window: " +
                web.evaluate("document.visibilityState"))
    first = browser.new_page(base + "/?first")
    second = browser.new_page(base + "/?second")
    report.info("two tabs in one window: " + first.evaluate("document.visibilityState") +
                ", " + second.evaluate("document.visibilityState"))

    context = browser.new_private_context()
    private = browser.new_page(base + "/?private", context=context)
    report.check("a page loads in a private (off-the-record) context",
                 "private" in private.url(), private.url())
    report.check("the browser lists all pages",
                 len(browser.page_urls()) >= 5, str(browser.page_urls()))
    try:
        page.evaluate("(() => { throw new Error('boom'); })()")
        report.check("a JS exception is reported", False)
    except CdpError as error:
        report.check("a JS exception is reported", "boom" in str(error), str(error))
    report.check("helper search runs (no relate below a stock browser)",
                 browser.children("relate") == [])
    report.info("renderer/helper processes below the browser: %d" %
                len(browser.children("")))
    profile = browser.profile_dir
    pid = browser.pid

report.check("the browser exited after Browser.close", browser.process.poll() is not None)
report.check("Preferences were written at exit",
             os.path.exists(os.path.join(profile, "Preferences")))
report.info("files in the profile: %d" % len(tree_files(browser.user_data_dir)))
report.info("FUSE-T mounts now (never touched): " + (", ".join(fuse_t_mounts()) or "none"))
browser.remove_profile()
report.check("temporary profile removed", not os.path.exists(browser.user_data_dir))
report.finish()
