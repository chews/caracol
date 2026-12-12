"""Driver for the live acceptance checks: starts the packaged app with a fresh
profile and talks to it through the DevTools protocol.

Python standard library only. One WebSocket (the browser target) carries every
page session ("flat" sessions), so there is one reader and no threads.

  from cdp import Browser, Report
  report = Report("smoke")
  with Browser() as browser:
      page = browser.new_page("chrome://caracol/")
      report.check("title", page.evaluate("document.title") == "Caracol")
  report.finish()

Environment:
  CARACOL_APP      the .app to test (default: newest dist/*.app)
  CARACOL_HEADED   1 = show windows (default: --headless=new)
  CARACOL_KEEP     1 = keep the temporary profile folder after the run
  CARACOL_MOCK_KEYCHAIN  1 = --use-mock-keychain. The app's "Safe Storage" key is
                   one login-keychain item per macOS user, not per profile. If an
                   item of that name was made by a build with another signature,
                   macOS asks the user and a headless run waits; use this then.
"""

import base64
import glob
import json
import os
import plistlib
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


# ----------------------------------------------------------------- report ---

_journal = None


def journal(text):
    """Appends one line to results/<check>.journal and forces it to the disk
    (fsync) BEFORE the step runs. After a machine reset the last line names the
    step that was running. (On 2026-12-07 the Mac reset during check 09 and the
    normal log could not say which step it was.)"""
    if _journal is None:
        return
    _journal.write(f"{time.strftime('%H:%M:%S')} {text}\n")
    _journal.flush()
    os.fsync(_journal.fileno())


class Report:
    """Prints PASS / FAIL / SKIP per check; finish() exits non-zero on a FAIL."""

    def __init__(self, name):
        self.name = name
        self.failed = 0
        self.passed = 0
        self.skipped = 0
        print(f"=== {name}")
        sys.excepthook = self._crashed
        global _journal
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
        os.makedirs(folder, exist_ok=True)
        _journal = open(os.path.join(folder, name.replace(" ", "_") + ".journal"), "a")
        journal(f"=== start {name} pid {os.getpid()}")

    def _crashed(self, kind, error, trace):
        """An exception ends the check as a FAIL line, not as a bare traceback."""
        import traceback
        where = traceback.extract_tb(trace)[-1]
        self.failed += 1
        print(f"FAIL  the check ran to its end   [{kind.__name__}: {error} "
              f"({os.path.basename(where.filename)}:{where.lineno})]")
        close_all()
        print(f"=== {self.name}: {self.passed} passed, {self.failed} failed, "
              f"{self.skipped} skipped", flush=True)

    def check(self, what, ok, detail=""):
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        tail = f"   [{detail}]" if detail and not ok else ""
        print(f"{'PASS' if ok else 'FAIL'}  {what}{tail}", flush=True)
        journal(f"{'PASS' if ok else 'FAIL'} {what}")
        return bool(ok)

    def skip(self, what, why):
        self.skipped += 1
        print(f"SKIP  {what}   [{why}]", flush=True)

    def info(self, text):
        print(f"      {text}", flush=True)

    def finish(self):
        close_all()
        print(f"=== {self.name}: {self.passed} passed, {self.failed} failed, "
              f"{self.skipped} skipped")
        sys.exit(1 if self.failed else 0)


# -------------------------------------------------------------- websocket ---

class WebSocket:
    """A minimal RFC 6455 client: text frames, fragments, ping, close."""

    def __init__(self, url, timeout=30):
        assert url.startswith("ws://"), url
        hostport, _, path = url[5:].partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        # No Origin header: the DevTools server refuses unknown origins.
        self.sock.sendall((
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake: connection closed")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("websocket handshake refused: " +
                                  head.split(b"\r\n", 1)[0].decode("latin1"))
        self.buffer = head.split(b"\r\n\r\n", 1)[1]

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed by the browser")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def _frame(self, opcode, payload):
        mask = os.urandom(4)
        head = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send(self, text):
        self._frame(0x1, text.encode())

    def recv(self, timeout):
        """The next text message, or None at the timeout."""
        message = b""
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0 and not self.buffer:
                return None
            self.sock.settimeout(max(left, 0.05))
            try:
                b0, b1 = self._read(2)
            except socket.timeout:
                return None
            self.sock.settimeout(30)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)  # A server never masks.
            opcode = b0 & 0x0F
            if opcode == 0x9:        # ping
                self._frame(0xA, payload)
            elif opcode == 0x8:      # close
                raise ConnectionError("websocket closed by the browser")
            elif opcode in (0x0, 0x1, 0x2):
                message += payload
                if b0 & 0x80:
                    return message.decode("utf-8", "replace")

    def close(self):
        try:
            self._frame(0x8, b"")
        except OSError:
            pass
        self.sock.close()


# ---------------------------------------------------------------- browser ---

class CdpError(Exception):
    pass


_browsers = []


def close_all():
    """Quits every browser of this run and deletes its temporary profile,
    except one marked `leave_running` (a mount did not answer)."""
    for browser in _browsers:
        if browser.leave_running:
            print(f"      browser {browser.pid} left running; profile "
                  f"{browser.user_data_dir}")
            continue
        browser.close()
        browser.remove_profile()


def find_app():
    app = os.environ.get("CARACOL_APP")
    if not app:
        apps = sorted(glob.glob(os.path.join(REPO, "dist", "*.app")),
                      key=os.path.getmtime)
        if not apps:
            sys.exit("No app: set CARACOL_APP or run scripts/build.sh (dist/Caracol.app)")
        app = apps[-1]
    if not os.path.isdir(app):
        sys.exit(f"No app at {app}")
    return os.path.abspath(app)


def app_binary(app):
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        name = plistlib.load(f)["CFBundleExecutable"]
    return os.path.join(app, "Contents", "MacOS", name)


def helpers_dir(app):
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        name = plistlib.load(f)["CFBundleExecutable"]
    return os.path.join(app, "Contents", "Frameworks", f"{name} Framework.framework",
                        "Versions", "Current", "Helpers")


class Browser:
    """One browser process with its own temporary user data dir."""

    def __init__(self, app=None, disable_features=(), extra_args=(),
                 seed_prefs=None, user_data_dir=None, first_url="about:blank"):
        self.app = app or find_app()
        self.own_dir = user_data_dir is None
        self.user_data_dir = user_data_dir or os.path.realpath(
            tempfile.mkdtemp(prefix="caracol-live-"))
        self.profile_dir = os.path.join(self.user_data_dir, "Default")
        self.keep = os.environ.get("CARACOL_KEEP") == "1"
        if seed_prefs is not None:
            os.makedirs(self.profile_dir, exist_ok=True)
            with open(os.path.join(self.profile_dir, "Preferences"), "w") as f:
                json.dump(seed_prefs, f)
        features = ["MacAppCodeSignClone", *disable_features]
        args = [app_binary(self.app),
                f"--user-data-dir={self.user_data_dir}",
                "--remote-debugging-port=0",
                "--no-first-run", "--no-default-browser-check",
                f"--disable-features={','.join(features)}",
                *extra_args]
        if os.environ.get("CARACOL_HEADED") != "1":
            args.append("--headless=new")
        if os.environ.get("CARACOL_MOCK_KEYCHAIN") == "1":
            args.append("--use-mock-keychain")
        if first_url:  # None: no URL, so the browser opens its own start page
            args.append(first_url)
        # A profile that was used before keeps the port file of its last run.
        stale = os.path.join(self.user_data_dir, "DevToolsActivePort")
        if os.path.exists(stale):
            os.remove(stale)
        journal(f"-> start browser {os.path.basename(self.app)} profile "
                f"{self.user_data_dir}")
        self.log_path = os.path.join(self.user_data_dir, "browser-stderr.log")
        self.log = open(self.log_path, "wb")
        self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                        stderr=self.log)
        self.pid = self.process.pid
        self.next_id = 1
        self.events = []
        self.leave_running = False
        self.removed = False
        _browsers.append(self)
        port_file = os.path.join(self.user_data_dir, "DevToolsActivePort")
        start_wait = int(os.environ.get("CARACOL_START_WAIT", "40"))  # a loaded Mac needs more
        deadline = time.monotonic() + start_wait
        while not os.path.exists(port_file):
            if self.process.poll() is not None:
                raise CdpError(f"browser exited with {self.process.returncode} at start "
                               f"(see {self.log_path})")
            if time.monotonic() > deadline:
                self.process.terminate()
                raise CdpError(f"browser did not open its DevTools port in {start_wait} s")
            time.sleep(0.2)
        time.sleep(0.2)
        with open(port_file) as f:
            lines = f.read().split("\n")
        self.port = int(lines[0])
        self.ws = WebSocket(f"ws://127.0.0.1:{self.port}{lines[1]}")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def http(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
            return json.load(r)

    def send(self, method, params=None, session=None, timeout=30):
        """Sends one command and returns its result; raises CdpError on error."""
        message = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.next_id += 1
        self.ws.send(json.dumps(message))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            text = self.ws.recv(left) if left > 0 else None
            if text is None:
                raise CdpError(f"{method}: no answer in {timeout} s")
            answer = json.loads(text)
            if answer.get("id") == message["id"]:
                if "error" in answer:
                    raise CdpError(f"{method}: {answer['error'].get('message')}")
                return answer.get("result", {})
            if "method" in answer:
                self.events.append(answer)
                del self.events[:-500]

    def new_page(self, url="about:blank", new_window=False, context=None):
        params = {"url": "about:blank", "newWindow": new_window}
        if context:
            # A new context has no window yet: its first page needs one.
            params["browserContextId"] = context
            params["newWindow"] = True
        target = self.send("Target.createTarget", params)["targetId"]
        session = self.send("Target.attachToTarget",
                            {"targetId": target, "flatten": True})["sessionId"]
        page = Page(self, target, session)
        if url != "about:blank":
            page.navigate(url)
        return page

    def attach(self, target_id):
        """A Page for a tab that the browser opened itself (a link's new tab)."""
        session = self.send("Target.attachToTarget",
                            {"targetId": target_id, "flatten": True})["sessionId"]
        return Page(self, target_id, session)

    def wait_new_page(self, known_ids, url_suffix, timeout=15):
        """The Page of a tab that is not in `known_ids` and shows `url_suffix`."""
        def find():
            for target in self.targets():
                if (target["type"] == "page" and target["targetId"] not in known_ids
                        and target["url"].endswith(url_suffix)):
                    return target["targetId"]
            return None
        target_id = wait_for(find, timeout, 0.3)
        return self.attach(target_id) if target_id else None

    def page_ids(self):
        return {t["targetId"] for t in self.targets() if t["type"] == "page"}

    def new_private_context(self):
        """An off-the-record browser context, as DevTools makes it."""
        return self.send("Target.createBrowserContext")["browserContextId"]

    def targets(self):
        return self.send("Target.getTargets")["targetInfos"]

    def page_urls(self):
        return [t["url"] for t in self.targets() if t["type"] == "page"]

    def children(self, name=""):
        """Pids of processes below this browser whose program name starts with
        `name` ("go-nfsv4" also finds "go-nfsv4-1.2.9"); all of them for ""."""
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True,
                             text=True, timeout=10).stdout
        parent = {}
        comm = {}
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                parent[int(parts[0])] = int(parts[1])
                comm[int(parts[0])] = parts[2]
        found = []
        for pid in parent:
            p = pid
            for _ in range(6):
                p = parent.get(p, 0)
                if p == self.pid:
                    if os.path.basename(comm[pid]).startswith(name):
                        found.append(pid)
                    break
        return found

    def close(self, wait=40):
        """Asks the browser to quit and waits. Never SIGKILL: a helper may be
        unmounting."""
        if self.log.closed:
            return
        journal(f"-> close browser {self.pid}")
        if self.process.poll() is None:
            try:
                self.send("Browser.close", timeout=5)
            except (CdpError, OSError, ConnectionError):
                pass
            try:
                self.process.wait(wait)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(20)
                except subprocess.TimeoutExpired:
                    print(f"      browser {self.pid} did not exit; left running")
        try:
            self.ws.close()
        except OSError:
            pass
        self.log.close()

    def remove_profile(self):
        """Deletes the temporary profile. Not while something is mounted in it:
        deleting inside a dead mount hangs."""
        if self.removed:
            return
        self.removed = True
        if not self.own_dir or self.keep:
            print(f"      profile kept: {self.user_data_dir}")
            return
        if any(self.user_data_dir in line for line in mount_lines()):
            print(f"      NOT deleting {self.user_data_dir}: a mount is still inside")
            return
        shutil.rmtree(self.user_data_dir, ignore_errors=True)


class Page:
    def __init__(self, browser, target, session):
        self.browser = browser
        self.target = target
        self.session = session
        browser.send("Page.enable", session=session)
        browser.send("Runtime.enable", session=session)

    def navigate(self, url, wait=20, transition=None):
        """Loads `url`. `transition` is the DevTools transitionType ("typed",
        "link", ...); DevTools uses "typed" when none is given."""
        journal(f"-> navigate {url[:120]}")
        params = {"url": url}
        if transition:
            params["transitionType"] = transition
        result = self.browser.send("Page.navigate", params, self.session)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                if self.evaluate("document.readyState") == "complete":
                    return result
            except CdpError:
                pass  # The old document is going away.
            time.sleep(0.2)
        return result

    def evaluate(self, expression, timeout=30):
        """The value of a JS expression; a promise is awaited."""
        result = self.browser.send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            self.session, timeout)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text")
            raise CdpError(f"JS exception: {text}")
        return result["result"].get("value")

    def url(self):
        return self.evaluate("location.href")

    def url_or_none(self):
        """location.href, or None while a navigation replaces the document."""
        try:
            return self.url()
        except CdpError:
            return None

    def wait_url(self, suffix, timeout=15):
        """True when the tab shows a URL that ends with `suffix`, loaded."""
        def there():
            try:
                return (self.url().endswith(suffix) and
                        self.evaluate("document.readyState") == "complete")
            except CdpError:
                return False
        return wait_for(there, timeout, 0.3)

    def click(self, selector):
        """A real mouse click (with user activation) on the middle of the
        element: what a link needs to open a new tab."""
        journal(f"-> click {selector}")
        self.browser.send("Page.bringToFront", session=self.session)
        point = self.evaluate(
            "(() => { const e = document.querySelector(%s); e.scrollIntoView();"
            " const r = e.getBoundingClientRect();"
            " return [r.left + r.width / 2, r.top + r.height / 2]; })()"
            % json.dumps(selector))
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.browser.send("Input.dispatchMouseEvent",
                              {"type": kind, "x": point[0], "y": point[1],
                               "button": "none" if kind == "mouseMoved" else "left",
                               "clickCount": 0 if kind == "mouseMoved" else 1},
                              self.session)

    def back(self):
        """History back, started by the browser (as the Back button)."""
        journal("-> history back")
        history = self.browser.send("Page.getNavigationHistory", session=self.session)
        entry = history["entries"][history["currentIndex"] - 1]
        self.browser.send("Page.navigateToHistoryEntry", {"entryId": entry["id"]},
                          self.session)
        return entry["url"]

    def dwell(self, seconds):
        """Brings the tab to the front and keeps it there. True if the page was
        visible at the start and at the end (only the front tab of a window
        counts as visible, and headless shows at most a few windows)."""
        self.browser.send("Page.bringToFront", session=self.session)
        time.sleep(0.3)
        before = self.evaluate("document.visibilityState")
        time.sleep(seconds)
        return before == "visible" and self.evaluate("document.visibilityState") == "visible"

    def close(self):
        self.browser.send("Target.closeTarget", {"targetId": self.target})


# ------------------------------------------------------ chrome://caracol ---

SEND = """(async () => {
  const {sendWithPromise} = await import('chrome://resources/js/cr.js');
  try {
    return {ok: true, value: await sendWithPromise(%s, ...%s)};
  } catch (error) {
    return {ok: false, error: String(error)};
  }
})()"""


class Settings:
    """The chrome://caracol tab: sends the page's own messages."""

    def __init__(self, browser):
        self.page = browser.new_page("chrome://caracol/")

    def title(self):
        return self.page.evaluate("document.title")

    def call(self, message, *args, timeout=30):
        """{'ok': True, 'value': ...} or {'ok': False, 'error': text}."""
        if message != "caracolGetState":
            # The name and plain switches only: arguments can hold a key.
            shown = [a for a in args if isinstance(a, (bool, int))] or \
                ([args[0]] if message == "caracolSetTabFsMode" and args else [])
            journal(f"-> {message} {shown}")
        return self.page.evaluate(SEND % (json.dumps(message), json.dumps(list(args))),
                                  timeout)

    def must(self, message, *args, timeout=30):
        answer = self.call(message, *args, timeout=timeout)
        if not answer["ok"]:
            raise CdpError(f"{message}{args}: {answer['error']}")
        return answer["value"]

    def state(self):
        return self.must("caracolGetState")

    def status(self):
        """chrome://caracol/status.json. Read in a tab of its own: fetch() does
        not load chrome:// URLs, also not from a chrome:// page."""
        page = self.page.browser.new_page("chrome://caracol/status.json")
        try:
            return json.loads(page.evaluate("document.body.innerText"))
        finally:
            page.close()

    def section(self, section_id):
        return self.state()["sections"].get(section_id, {}).get("rows", {})


# ------------------------------------------------------------------ misc ---

def serve_pages(pages):
    """Serves {path: (title, body text) or raw content} on 127.0.0.1; returns
    (base URL, server). Unknown paths are 404."""
    import html
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            entry = pages.get(path)
            if not entry:
                self.send_error(404)
                return
            kind = "text/html; charset=utf-8"
            if isinstance(entry, str):       # Raw content, as given.
                body = entry.encode()
                if path.endswith(".js"):
                    kind = "text/javascript; charset=utf-8"
            else:
                title, text = entry
                body = ("<!doctype html><html><head><meta charset=utf-8><title>%s"
                        "</title></head><body><h1>%s</h1><p>%s</p></body></html>" %
                        (html.escape(title), html.escape(title),
                         html.escape(text))).encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}", server


def mount_lines():
    """`mount` output. It reads the kernel's table and does not touch the
    mounted file systems, so a dead mount cannot hang it."""
    try:
        return subprocess.run(["/sbin/mount"], capture_output=True, text=True,
                              timeout=10).stdout.splitlines()
    except subprocess.TimeoutExpired:
        return ["<mount timed out>"]


def fuse_t_mounts():
    """Mount points of every FUSE-T mount (lines 'fuse-t:/... on <path> (nfs, ...')."""
    points = []
    for line in mount_lines():
        if line.startswith("fuse-t:") and " on " in line:
            points.append(line.split(" on ", 1)[1].rsplit(" (", 1)[0])
    return points


def wait_for(condition, timeout, interval=0.5):
    """Polls `condition()` until it is truthy; returns its last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(interval)


def tree_files(path):
    found = []
    for root, _, files in os.walk(path):
        found += [os.path.join(root, f) for f in files]
    return found
