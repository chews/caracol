#!/usr/bin/env python3
"""Check 2, flag off: with --disable-features=Caracol the page does not exist
and no Caracol pref is acted on, even when the prefs ask for everything.

Plan: acceptance item 5; platform.md section 1.
"""
import json
import os

from cdp import Browser, Report, mount_lines, tree_files

SEED = {"caracol": {
    "tabfs": {"mode": "read_write", "allow_scripts": True},
    "memory": {"enabled": True, "paused": False, "denylist": []},
    "intelligence": {"enabled": True},
}}

report = Report("02 flag off")
with Browser(disable_features=["Caracol"], seed_prefs=SEED) as browser:
    page = browser.new_page("chrome://caracol/")
    title = page.evaluate("document.title")
    report.check("chrome://caracol is not the Caracol page", title != "Caracol", title)
    has_send = page.evaluate("typeof chrome !== 'undefined' && typeof chrome.send")
    report.check("the tab has no WebUI message channel", has_send != "function",
                 str(has_send))

    web = browser.new_page("about:blank", new_window=True)
    report.check("an ordinary page still works", web.evaluate("1 + 1") == 2)
    import time
    time.sleep(8)  # Time for a wrongly started helper to show.

    for helper in ("caracol_tabfs", "relate", "caracol_llm", "go-nfsv4"):
        pids = browser.children(helper)
        report.check(f"no {helper} process although the prefs ask for it", not pids,
                     str(pids))
    inside = [l for l in mount_lines() if browser.user_data_dir in l]
    report.check("nothing is mounted inside the profile", not inside, str(inside))
    files = tree_files(os.path.join(browser.profile_dir, "Caracol"))
    report.check("no file under <profile>/Caracol", not files, str(files[:5]))

report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")
with open(os.path.join(browser.profile_dir, "Preferences")) as f:
    prefs = json.load(f)
kept = prefs.get("caracol", {}).get("tabfs", {}).get("mode")
report.check("the seeded prefs were read, not reset (mode still read_write)",
             kept == "read_write", str(prefs.get("caracol")))
browser.remove_profile()
report.finish()
