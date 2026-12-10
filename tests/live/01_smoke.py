#!/usr/bin/env python3
"""Check 1, smoke: the app starts, chrome://caracol loads, the feature is on,
every capability is off, and nothing was started or written.

Plan: Phase 1 "Verify" (build is green with the flag on), platform.md section 1
("feature on, all capability prefs off = no cost, no side effect").
"""
import os

from cdp import Browser, Report, Settings, fuse_t_mounts, mount_lines, tree_files

report = Report("01 smoke")
with Browser() as browser:
    report.info(browser.http("/json/version").get("Browser", ""))
    settings = Settings(browser)
    if not report.check("chrome://caracol loads (title Caracol)",
                        settings.title() == "Caracol", settings.title()):
        report.finish()

    status = settings.status()
    report.check('status.json says "feature": true', status.get("feature") is True,
                 str(status)[:120])
    report.check("status.json lists no helper", status.get("helpers") == [],
                 str(status.get("helpers")))
    sections = [s.get("id") for s in status.get("sections", [])]
    for wanted in ("tabfs", "intelligence", "memory"):
        report.check(f"status.json has the {wanted} section", wanted in sections,
                     str(sections))

    state = settings.state()
    report.check("TabFS mode is off", state["tabfs"]["mode"] == "off",
                 str(state["tabfs"]))
    report.check("TabFS scripts switch is off", state["tabfs"]["allow_scripts"] is False)
    report.check("intelligence is off", state["intelligence"]["enabled"] is False)
    report.check("memory is off", state["memory"]["enabled"] is False)
    report.check("memory is not paused and has no denylist",
                 state["memory"]["paused"] is False and state["memory"]["denylist"] == [],
                 str(state["memory"]))
    ids = sorted(p["id"] for p in state["intelligence"]["profiles"])
    report.check("built-in profiles anthropic, local and local-embed exist, no key stored",
                 ids == ["anthropic", "local", "local-embed"] and
                 not any(p["has_key"] for p in state["intelligence"]["profiles"]),
                 str(state["intelligence"]["profiles"]))

    for helper in ("caracol_tabfs", "relate", "caracol_llm", "go-nfsv4"):
        pids = browser.children(helper)
        report.check(f"no {helper} process below the browser", not pids, str(pids))
    inside = [l for l in mount_lines() if browser.user_data_dir in l]
    report.check("nothing is mounted inside the profile", not inside, str(inside))

    caracol_dir = os.path.join(browser.profile_dir, "Caracol")
    files = tree_files(caracol_dir)
    report.check("no file under <profile>/Caracol", not files, str(files[:5]))
    report.check("no folder <user data dir>/Caracol",
                 not os.path.exists(os.path.join(browser.user_data_dir, "Caracol")))

report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")
files = tree_files(os.path.join(browser.profile_dir, "Caracol"))
report.check("still no file under <profile>/Caracol after exit", not files, str(files[:5]))
browser.remove_profile()
report.finish()
