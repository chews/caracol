#!/usr/bin/env python3
"""Check 16, start page: with no URL on the command line Caracol opens on
chrome://caracol/ask; the user's own "On startup" setting wins; with the feature
off the stock start page stays; nothing is written to the profile for it."""
import json
import os
import time

from cdp import Browser, Report, wait_for

ASK = "chrome://caracol/ask"
report = Report("16 start page")


def first_tabs(browser):
    """URLs of the tabs the browser opened by itself."""
    wait_for(lambda: [t for t in browser.http("/json/list") if t["type"] == "page"], 20, 0.5)
    time.sleep(2)  # a second start tab would be open by now
    return [t["url"] for t in browser.http("/json/list") if t["type"] == "page"]


def session_prefs(browser):
    with open(os.path.join(browser.profile_dir, "Preferences")) as f:
        return json.load(f).get("session", {})


with Browser(first_url=None) as browser:
    tabs = first_tabs(browser)
    report.check("no URL given: the one start tab is the ask page",
                 [u.rstrip("/") for u in tabs] == [ASK], str(tabs))
report.check("the start page is a default: no startup setting is written to the profile",
             not {"restore_on_startup", "startup_urls"} & set(session_prefs(browser)),
             str(session_prefs(browser)))
browser.remove_profile()

# 5 = "Open the New Tab page", chosen by the user in Settings > On startup.
with Browser(first_url=None, seed_prefs={"session": {"restore_on_startup": 5}}) as browser:
    tabs = first_tabs(browser)
    report.check("the user's 'Open the New Tab page' wins",
                 len(tabs) == 1 and not tabs[0].startswith("chrome://caracol"), str(tabs))
browser.remove_profile()

with Browser(first_url=None, disable_features=["Caracol"]) as browser:
    tabs = first_tabs(browser)
    report.check("feature off: the stock start page",
                 len(tabs) == 1 and not tabs[0].startswith("chrome://caracol"), str(tabs))
browser.remove_profile()

with Browser() as browser:
    tabs = first_tabs(browser)
    report.check("a URL on the command line wins", tabs == ["about:blank"], str(tabs))
browser.remove_profile()
report.finish()
