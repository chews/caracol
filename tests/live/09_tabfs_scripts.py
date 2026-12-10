#!/usr/bin/env python3
"""Check 9, TabFS power routes, with read_write and the script switch ON.
Four parts; each can run alone (one browser, one mount, one unmount):

  ./09_tabfs_scripts.py A     evals, watches, inputs, debugger
  ./09_tabfs_scripts.py B     extensions: list, read and write of `enabled`
  ./09_tabfs_scripts.py C     visible-tab.png (headless; headed if that fails)
  ./09_tabfs_scripts.py D     control commands; then the script switch OFF
  ./09_tabfs_scripts.py       all four, in one browser

After the machine reset of 2026-12-07 (during this check) run B and C alone,
with nothing else running. Every step is written to results/09_*.journal with
fsync before it starts.

Plan: Phase 3 "Verify". Same mount rules as 06 (tabfs_live.py).
"""
import json
import os
import struct
import sys
import tempfile
import time

from cdp import Browser, CdpError, Report, Settings, journal, serve_pages, wait_for
import tabfs_live as fs

PARTS = [p.upper() for p in sys.argv[1:]] or ["A", "B", "C", "D"]
if not set(PARTS) <= {"A", "B", "C", "D"}:
    sys.exit(__doc__)

FORM = """<!doctype html><html><head><meta charset=utf-8>
<title>Caracol live form</title></head><body data-eval-runs="0" data-big-runs="0">
<h1>Form page</h1>
<input type="text" id="name" value="first value">
<textarea id="notes">note text</textarea>
<input type="password" id="secret" value="hunter2">
<script src="/app.js"></script>
</body></html>"""
APP_JS = ("function greet() { return 'old greeting'; }\n"
          "window.caracolMarker = 'app-js-marker';\n")
PAGES = {
    "/form.html": FORM,
    "/app.js": APP_JS,
    "/one.html": ("Caracol live one", "Page one of the control test, with some text."),
    "/two.html": ("Caracol live two", "Page two of the control test, with some text."),
}
MANIFEST = json.dumps({"manifest_version": 3, "name": "Caracol live ext",
                       "version": "1.0"})


def png_size(data):
    """(width, height) of a PNG, or None."""
    if not data or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def screenshot(report, point, what):
    """True/False for a PNG that was read; None if the route gave an error."""
    data, err = fs.read_bytes(os.path.join(point, "windows", "last-focused",
                                           "visible-tab.png"))
    if data is None:
        report.info(f"visible-tab.png ({what}): {err[-80:]}")
        return None
    dims = png_size(data)
    return report.check(f"visible-tab.png is a PNG of plausible size ({what})",
                        dims is not None and dims[0] >= 200 and dims[1] >= 100 and
                        len(data) > 1000, f"{len(data)} bytes, size {dims}")


def find_script(scripts_dir):
    return wait_for(lambda: next((n for n in (fs.ls(scripts_dir)[0] or [])
                                  if "app.js" in n), None), 10, 1)


# ------------------------------------------------------------------ part A ---

def part_a(report, page, tab_dir):
    journal("== part A: evals")
    evals = os.path.join(tab_dir, "evals")
    script = ("document.body.dataset.evalRuns = "
              "String(Number(document.body.dataset.evalRuns) + 1); 6 * 7")
    result = fs.write_new(os.path.join(evals, "small.js"), script)
    created = report.check("evals: a new .js file can be written", result == "ok",
                           result)
    if created:
        first, _ = fs.cat(os.path.join(evals, "small.js.result"))
        value = wait_for(lambda: fs.cat(os.path.join(evals, "small.js.result"))[0],
                         6, 0.5)
        report.check("evals: <name>.result holds the JSON result within 6 s",
                     value is not None and value.strip() == "42", repr(value))
        report.check("evals: .result is there at once after the write (no wait)",
                     first is not None and first.strip() == "42", repr(first))
        report.check("evals: the script ran in the page exactly once",
                     page.evaluate("document.body.dataset.evalRuns") == "1",
                     page.evaluate("document.body.dataset.evalRuns"))
        report.check("evals: it ran in an isolated world (page globals untouched)",
                     page.evaluate("typeof greet") == "function" and
                     page.evaluate("window.caracolMarker") == "app-js-marker")
        # Larger than one write, in pieces. Every prefix is valid code, so a run
        # per piece would count more than once.
        big = ("document.body.dataset.bigRuns = "
               "String(Number(document.body.dataset.bigRuns) + 1);\n" +
               "void 0;\n" * 12500 + "'big done'\n")
        result = fs.write_new(os.path.join(evals, "big.js"), big, chunk=4096)
        report.check(f"evals: a {len(big) // 1024} KiB script written in 4 KiB pieces",
                     result == "ok", result)
        value = wait_for(lambda: fs.cat(os.path.join(evals, "big.js.result"))[0],
                         10, 0.5)
        runs = page.evaluate("document.body.dataset.bigRuns")
        report.check("evals: the big script ran once, at close (not once per piece)",
                     runs == "1" and value is not None and "big done" in value,
                     f"runs={runs}, result={value!r}")
        time.sleep(1.5)
        names, _ = fs.ls(evals)
        report.check("evals: the folder lists the scripts and their results",
                     names is not None and {"small.js", "small.js.result", "big.js",
                                            "big.js.result"} <= set(names), str(names))
        back, _ = fs.cat(os.path.join(evals, "small.js"))
        report.check("evals: the script file reads back", back == script,
                     repr(back)[:80])
        report.check("evals: a script file can be removed",
                     fs.remove(os.path.join(evals, "small.js")) == "ok")
    else:
        report.skip("evals: result, run-once, big script, listing, removal",
                    "no file can be created (review defect D1)")

    journal("== part A: watches")
    watches = os.path.join(tab_dir, "watches")
    made = fs.touch(os.path.join(watches, "6*7"))
    if report.check("watches: a watch file can be made with touch", made == "ok", made):
        value, err = fs.cat(os.path.join(watches, "6*7"))
        report.check("watches: reading a file evaluates its name",
                     value is not None and value.strip() == "42", f"{value!r} {err}")
        fs.touch(os.path.join(watches, "document.title"))
        value, _ = fs.cat(os.path.join(watches, "document.title"))
        report.check("watches: an expression sees the page",
                     value is not None and json.loads(value) == "Caracol live form",
                     repr(value))
    else:
        report.skip("watches: evaluation", "no file can be created (D1)")

    journal("== part A: inputs")
    inputs = os.path.join(tab_dir, "inputs")
    names, err = fs.ls(inputs)
    report.check("inputs: lists name.txt and notes.txt, not the password field",
                 names is not None and {"name.txt", "notes.txt"} <= set(names) and
                 "secret.txt" not in names, f"{names} {err}")
    value, _ = fs.cat(os.path.join(inputs, "name.txt"))
    report.check("inputs: reads the value of a text input", value == "first value",
                 repr(value))
    took, result = fs.write_until(
        os.path.join(inputs, "name.txt"), "typed by tabfs",
        lambda: page.evaluate("document.getElementById('name').value")
        == "typed by tabfs", limit=15)
    report.check("inputs: a write fills the text input in the page", took is not None,
                 result)
    took, result = fs.write_until(
        os.path.join(inputs, "notes.txt"), "two\nlines",
        lambda: page.evaluate("document.getElementById('notes').value")
        == "two\nlines", limit=15)
    report.check("inputs: a write fills the textarea", took is not None, result)
    secret, err = fs.cat(os.path.join(inputs, "secret.txt"))
    report.check("inputs: the password field cannot be read",
                 secret is None or "hunter2" not in secret, repr(secret))
    result = fs.write(os.path.join(inputs, "secret.txt"), "changed")
    time.sleep(1)
    report.check("inputs: the password field cannot be written",
                 page.evaluate("document.getElementById('secret').value") == "hunter2",
                 f"write: {result}")

    journal("== part A: debugger")
    scripts_dir = os.path.join(tab_dir, "debugger", "scripts")
    entry = find_script(scripts_dir)
    report.check("debugger/scripts lists the page's script", entry,
                 str(fs.ls(scripts_dir)))
    if entry:
        source, err = fs.cat(os.path.join(scripts_dir, entry))
        report.check("debugger/scripts: the file is the script source",
                     source is not None and "old greeting" in source,
                     f"{(source or '')[:60]!r} {err}")
        # Read-only from train 3: V8 159 has no Debugger.setScriptSource.
        result = fs.write(os.path.join(scripts_dir, entry),
                          APP_JS.replace("old greeting", "new greeting"))
        time.sleep(3)
        report.check("debugger/scripts is read-only: a write is refused and the "
                     "running script is unchanged",
                     result != "ok" and page.evaluate("greet()") == "old greeting",
                     f"write: {result}; greet() -> {page.evaluate('greet()')!r}")
    resources_dir = os.path.join(tab_dir, "debugger", "resources")
    names, err = fs.ls(resources_dir)
    resource = next((n for n in names or [] if "app.js" in n), None)
    report.check("debugger/resources lists the page's resources", resource,
                 f"{names} {err}")
    if resource:
        content, err = fs.cat(os.path.join(resources_dir, resource))
        report.check("debugger/resources: the file is the resource content",
                     content is not None and "app-js-marker" in content,
                     f"{(content or '')[:60]!r} {err}")


# ------------------------------------------------------------------ part B ---

def part_b(report, point):
    journal("== part B: extensions")
    names, err = fs.ls(os.path.join(point, "extensions"))
    report.check("extensions: the folder can be listed", names is not None, err)
    ext = next((n for n in names or [] if n.startswith("Caracol_live_ext.")), None)
    if not ext:
        report.skip("extensions: enabled file",
                    f"--load-extension gave no listed extension (listing: {names})")
        return
    flag = os.path.join(point, "extensions", ext, "enabled")
    enabled, _ = fs.cat(flag)
    report.check("extensions: the loaded extension is listed and reads enabled",
                 enabled is not None and enabled.strip() == "true", repr(enabled))
    journal("== part B: write false to enabled (the step after the last log line "
            "before the reset of 2026-12-07)")
    result = fs.write(flag, "false")
    journal(f"== part B: write returned {result}")

    def reads(word):
        # The state: NUL bytes that a stale client cache adds are ignored here
        # and judged in the "exact" check below.
        return (fs.cat(flag)[0] or "").replace("\x00", "").strip() == word

    off = wait_for(lambda: reads("false"), 8, 1)
    report.check("extensions: writing false disables it", off,
                 f"write: {result}; enabled now reads {fs.cat(flag)!r}")
    exact_off, _ = fs.cat(flag)
    result = fs.write(flag, "true")
    on = wait_for(lambda: reads("true"), 8, 1)
    report.check("extensions: writing true enables it again", on,
                 f"write: {result}; enabled now reads {fs.cat(flag)!r}")
    exact_on, _ = fs.cat(flag)
    report.check("extensions: a read after a write returns the file's real content "
                 "(no bytes of the writer's own data, no NUL)",
                 exact_off == "false\n" and exact_on == "true\n",
                 f"after false: {exact_off!r}; after true: {exact_on!r}")


# ------------------------------------------------------------------ part C ---

def part_c(report, browser, page, point):
    journal("== part C: visible-tab.png (GPU surface copy)")
    browser.send("Page.bringToFront", session=page.session)
    time.sleep(0.5)
    headed = os.environ.get("CARACOL_HEADED") == "1"
    return screenshot(report, point, "headed" if headed else "headless")


# ------------------------------------------------------------------ part D ---

def part_d(report, browser, settings, page, point, tab_dir, base):
    journal("== part D: control")
    one, two = base + "/one.html", base + "/two.html"
    nav = browser.new_page(one, new_window=True)
    nav_tab = wait_for(lambda: fs.find_tab(point, one), 8, 1)
    if report.check("control: the test tab is listed", nav_tab):
        nav_dir = os.path.join(point, "tabs", "by-id", nav_tab)
        control = os.path.join(nav_dir, "control")
        fs.write(os.path.join(nav_dir, "url.txt"), two)
        report.check("control: (setup) url.txt navigated to page two",
                     wait_for(lambda: nav.url() == two, 10))
        result = fs.write(control, "goBack")
        report.check("control goBack", wait_for(lambda: nav.url() == one, 8),
                     f"{result}; at {nav.url()}")
        result = fs.write(control, "goForward")
        report.check("control goForward", wait_for(lambda: nav.url() == two, 8),
                     f"{result}; at {nav.url()}")
        nav.evaluate("document.body.dataset.mark = 'before reload'")
        result = fs.write(control, "reload")

        def reloaded():
            try:
                return nav.evaluate("document.body.dataset.mark") is None
            except CdpError:
                return False
        report.check("control reload", wait_for(reloaded, 8), result)
        count = len(browser.page_urls())
        result = fs.write(control, "duplicate")
        time.sleep(2)
        report.check("control: a command that is not on the list does nothing",
                     len(browser.page_urls()) == count and nav.url() == two,
                     f"{result}; pages {len(browser.page_urls())}")
        # discard needs a background tab.
        front = browser.new_page(one + "?front")
        browser.send("Page.bringToFront", session=front.session)
        time.sleep(1)
        result = fs.write(control, "discard")
        time.sleep(2)
        still_listed = fs.find_tab(point, two)
        report.check("control discard: accepted, the tab stays listed",
                     result == "ok" and still_listed is not None,
                     f"{result}; listed as {still_listed}")
        target = still_listed or nav_tab
        result = fs.write(os.path.join(point, "tabs", "by-id", target, "control"),
                          "remove")
        closed = wait_for(lambda: two not in browser.page_urls(), 8)
        report.check("control remove closes the tab", closed,
                     f"{result}; pages {browser.page_urls()}")

    journal("== part D: script switch off")
    evals = os.path.join(tab_dir, "evals")
    watches = os.path.join(tab_dir, "watches")
    scripts_dir = os.path.join(tab_dir, "debugger", "scripts")
    entry = find_script(scripts_dir)
    watch_made = fs.touch(os.path.join(watches, "1+1")) in ("ok",) or \
        "1+1" in (fs.ls(watches)[0] or [])
    name_before, _ = fs.cat(os.path.join(tab_dir, "inputs", "name.txt"))
    greet_before = page.evaluate("greet()")

    settings.must("caracolSetTabFsAllowScripts", False)
    time.sleep(2.5)
    listing, _ = fs.ls(tab_dir)
    report.check("switch off: evals and watches are not listed any more",
                 listing is not None and not {"evals", "watches"} & set(listing),
                 str(listing))
    if watch_made:
        value, _ = fs.cat(os.path.join(watches, "1+1"))
        report.check("switch off: a watch made before cannot be read", value is None,
                     repr(value))
    else:
        report.skip("switch off: a watch made before", "no watch could be made (D1)")
    before = page.evaluate("document.body.dataset.evalRuns")
    result = fs.write_new(os.path.join(evals, "late.js"),
                          "document.body.dataset.evalRuns = '99'")
    time.sleep(2)
    report.check("switch off: an eval file cannot be written and nothing runs",
                 result != "ok" and
                 page.evaluate("document.body.dataset.evalRuns") == before,
                 f"{result}; runs {page.evaluate('document.body.dataset.evalRuns')}")
    if entry:
        result = fs.write(os.path.join(scripts_dir, entry),
                          APP_JS.replace("old greeting", "third greeting"))
        time.sleep(3)
        report.check("switch off: debugger/scripts cannot patch the page",
                     page.evaluate("greet()") == greet_before,
                     f"{result}; greet() -> {page.evaluate('greet()')!r}")
    value, _ = fs.cat(os.path.join(tab_dir, "inputs", "name.txt"))
    report.check("switch off: inputs still work (they are not script routes)",
                 value is not None and value == name_before, repr(value))


# -------------------------------------------------------------------- main ---

report = Report("09 tabfs scripts " + "".join(PARTS))
if not fs.preflight(report):
    report.finish()
base, server = serve_pages(PAGES)
form_url = base + "/form.html"
ext_dir = tempfile.mkdtemp(prefix="caracol-live-ext-")
with open(os.path.join(ext_dir, "manifest.json"), "w") as f:
    f.write(MANIFEST)

png_ok = True
args = [f"--load-extension={ext_dir}"] if "B" in PARTS else []
browser = Browser(extra_args=args)
try:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    page = browser.new_page(form_url, new_window=True)
    settings.must("caracolSetTabFsAllowScripts", True)
    point = fs.turn_on(report, settings, browser, "read_write")
    if not point:
        raise SystemExit
    tab = fs.find_tab(point, form_url)
    if not report.check("the form tab is under tabs/by-id", tab):
        raise SystemExit
    tab_dir = os.path.join(point, "tabs", "by-id", tab)
    listing, _ = fs.ls(tab_dir)
    report.check("with the script switch on, evals and watches are listed",
                 listing is not None and {"evals", "watches", "inputs", "debugger"}
                 <= set(listing), str(listing))
    if "A" in PARTS:
        part_a(report, page, tab_dir)
    if "B" in PARTS:
        part_b(report, point)
    if "C" in PARTS:
        png_ok = part_c(report, browser, page, point)
    if "D" in PARTS:
        part_d(report, browser, settings, page, point, tab_dir, base)
    fs.turn_off(report, settings, browser)
except fs.MountHung as hung:
    browser.leave_running = True
    report.check("the mount answers within the time limit", False, str(hung))
    report.info("STOPPED. The browser is left running (pid %d). Do not kill it."
                % browser.pid)
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

if not browser.leave_running:
    browser.close(wait=60)
    report.check("after the browser exits no mount is left in the profile",
                 not fs.is_mounted(fs.mount_point(browser)),
                 "DEAD MOUNT? " + fs.mount_point(browser))
    browser.remove_profile()
    os.remove(os.path.join(ext_dir, "manifest.json"))
    os.rmdir(ext_dir)

# The screenshot needs a real surface: if headless gave an error, once headed.
if ("C" in PARTS and png_ok is None and not browser.leave_running and
        os.environ.get("CARACOL_HEADED") != "1"):
    journal("== part C again, headed")
    os.environ["CARACOL_HEADED"] = "1"
    headed = Browser()
    try:
        settings = Settings(headed)
        headed.new_page(base + "/one.html", new_window=True)
        point = fs.turn_on(report, settings, headed, "read_only")
        if point:
            time.sleep(1)
            if screenshot(report, point, "headed") is None:
                report.check("visible-tab.png can be read in a headed window", False)
            fs.turn_off(report, settings, headed)
    except fs.MountHung as hung:
        headed.leave_running = True
        report.check("the mount answers within the time limit", False, str(hung))
    if not headed.leave_running:
        headed.close(wait=60)
        headed.remove_profile()
report.finish()
