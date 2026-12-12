#!/usr/bin/env python3
"""Check 16, start page: with no URL on the command line Caracol opens on
chrome://caracol/ask; the user's own "On startup" setting wins; with the feature
off the stock start page stays; nothing is written to the profile for it."""
import json
import os
import shutil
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

# The user chooses "Open the New Tab page" (5) on the real settings page. A value
# written into the Preferences file by hand does not count: Chromium tracks this
# pref and drops a value without its signature.
browser = Browser(first_url="chrome://settings/onStartup")
page = browser.new_page("chrome://settings/onStartup")
time.sleep(3)
page.evaluate("window.__r = ''; chrome.settingsPrivate.setPref("
              "'session.restore_on_startup', 5, '', ok => { window.__r = String(ok); })")
wait_for(lambda: page.evaluate("window.__r") == "true", 10, 0.3)
browser.keep = True
browser.close(wait=60)
with Browser(first_url=None, user_data_dir=browser.user_data_dir) as again:
    tabs = first_tabs(again)
    report.check("the user's 'Open the New Tab page' wins",
                 len(tabs) == 1 and not tabs[0].startswith("chrome://caracol"), str(tabs))
shutil.rmtree(browser.user_data_dir, ignore_errors=True)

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
