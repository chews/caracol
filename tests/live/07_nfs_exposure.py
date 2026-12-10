#!/usr/bin/env python3
"""Check 7, NFS exposure: FUSE-T serves the mount from a local NFS server on a
TCP port. Who else can reach it?

  a. Is the server's port bound to loopback only?            (FAIL if not)
  b. Can a second process of the SAME user mount the export again and read
     the tabs through it?                                    (reported)
  c. Can ANOTHER user do it? That needs sudo or a second account, so this
     script prints the exact commands for the owner and does not run them.

SKIPs while any FUSE-T mount exists before the start. The second mount is
made outside the profile, with `nobrowse`, kept for a few seconds only, and
removed before TabFS is turned off. If that removal fails the script stops and
leaves the browser running: do not kill it.
"""
import os
import re
import subprocess
import tempfile

from cdp import Browser, CdpError, Report, Settings, fuse_t_mounts, serve_pages
import tabfs_live as fs

report = Report("07 nfs exposure")
if not fs.preflight(report):
    report.finish()
base, server = serve_pages({"/alpha.html": ("Caracol live alpha",
                                            "The text of page alpha is quince-alpha.")})
alpha = base + "/alpha.html"


def nfs_listeners(pids):
    """[(pid, address, port)] of TCP listeners of these processes."""
    found = []
    for pid in pids:
        out = subprocess.run(["/usr/sbin/lsof", "-b", "-w", "-nP", "-a", "-p", str(pid), "-iTCP",
                              "-sTCP:LISTEN"], capture_output=True, text=True,
                             timeout=15).stdout
        for line in out.splitlines()[1:]:
            match = re.search(r"TCP (\S+):(\d+) \(LISTEN\)", line)
            if match:
                found.append((pid, match.group(1), int(match.group(2))))
    return found


browser = Browser()
keep_running = False
second = None
try:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    browser.new_page(alpha, new_window=True)
    point = fs.turn_on(report, settings, browser, "read_only")
    if not point:
        raise SystemExit
    tab = fs.find_tab(point, alpha)
    report.check("the first mount shows the tab", tab is not None)

    servers = browser.children("go-nfsv4")
    if not servers:
        # The server can detach from the helper: take every one of this user
        # (the preflight proved that no FUSE-T mount existed before the start).
        servers = [int(p) for p in subprocess.run(
            ["/usr/bin/pgrep", "-u", str(os.getuid()), "-f", "go-nfsv4"],
            capture_output=True, text=True).stdout.split()]
    listeners = nfs_listeners(servers)
    if not report.check("the NFS server of the mount is found (a child of the helper)",
                        listeners, f"server pids {servers}"):
        raise SystemExit
    for pid, address, port in listeners:
        report.info(f"go-nfsv4 pid {pid} listens on {address}:{port}")
    report.check("a. the NFS port is bound to loopback only",
                 all(a in ("127.0.0.1", "[::1]", "localhost") for _, a, _ in listeners),
                 str(listeners))
    port = listeners[0][2]
    options = f"port={port},mountport={port},vers=4,nonegnamecache,nobrowse"

    # b. A second mount by the same user, outside the profile. Only if this user
    # can remove it again: macOS lets the user who made a mount unmount it. The
    # first mount shows that rule at work: it is "mounted by <me>", and the
    # helper removes it with a plain unmount(2) as this user (helper test,
    # 35 of 35 on 2026-12-07; check 06 "mode off: the mount goes away").
    import getpass
    import time
    me = getpass.getuser()

    def line_of(path):
        return next((l for l in subprocess.run(
            ["/sbin/mount"], capture_output=True, text=True, timeout=10
        ).stdout.splitlines() if f" on {path} (" in l), "")

    first_line = line_of(point)
    can_unmount = f"mounted by {me}" in first_line
    report.check("the first mount is owned by this user (so a second one can be "
                 "unmounted by this user)", can_unmount, first_line)
    if os.environ.get("CARACOL_07_SECOND_MOUNT") != "1":
        report.skip("b. second mount by the same user",
                    "not repeated: on trains 1 and 2 it timed out after 135 s with "
                    "nothing mounted. CARACOL_07_SECOND_MOUNT=1 runs it")
    elif not can_unmount:
        report.skip("b. second mount by the same user", "cannot prove the unmount")
    else:
        second = os.path.realpath(tempfile.mkdtemp(prefix="caracol-nfs2-"))
        command = ["/sbin/mount", "-o", options, "-t", "nfs", "127.0.0.1:/mnt", second]
        # The mount command itself can wait for minutes (seen on 2026-12-07: the
        # server did not complete a second client's mount; mount_nfs gave up
        # after about 150 s and nothing was mounted). That is an answer, not a
        # dead mount: wait for the command, never go on while it is pending.
        attempt = subprocess.Popen(command, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, cwd="/")
        started = time.monotonic()
        while attempt.poll() is None and time.monotonic() - started < 240:
            if line_of(second):
                break
            time.sleep(2)
        waited = time.monotonic() - started
        if attempt.poll() is None and not line_of(second):
            # Nothing is mounted, so ending the attempt cannot leave a mount.
            subprocess.run(["/usr/bin/pkill", "-TERM", "-P", str(attempt.pid)])
            attempt.terminate()
            try:
                attempt.wait(60)
            except subprocess.TimeoutExpired:
                keep_running = browser.leave_running = True
                report.check("the second mount attempt ends", False,
                             f"mount pid {attempt.pid} is still pending after "
                             f"{waited:.0f} s and a SIGTERM")
                report.info("STOPPED. The browser is left running (pid %d). Wait until "
                            "`pgrep mount_nfs` is empty, then quit the browser."
                            % browser.pid)
                raise SystemExit
        code = attempt.returncode if attempt.poll() is not None else 0
        err = attempt.stderr.read() if attempt.poll() is not None else ""
        second_line = line_of(second)
        if not second_line:
            report.info(f"b. FINDING: a second mount by the same user did NOT complete: "
                        f"the mount command ended after {waited:.0f} s with exit {code} "
                        f"{err.strip()[:160]!r}; nothing was mounted. Tabs are not "
                        "readable through a second kernel mount (with these options).")
            first_ok, _ = fs.ls(point)
            report.check("the first mount still answers after the attempt",
                         first_ok is not None)
        else:
            listing, _ = fs.ls(second)
            text = None
            if tab:
                text, _ = fs.cat(os.path.join(second, "tabs", "by-id", tab, "url.txt"))
            readable = text is not None and text.strip() == alpha
            # Unmount first, report after: keep the second mount as short as possible.
            code, err = 1, ""
            for _ in range(15):
                code, _, err = fs.run(["/sbin/umount", second], limit=20)
                if code == 0 or not line_of(second):
                    break
                time.sleep(2)
            still = line_of(second)
            report.info("b. FINDING: a second process of the same user CAN mount the "
                        "export again; no credential is asked. Root: " + str(listing))
            report.info("b. FINDING: tabs are " +
                        ("READABLE" if readable else "not readable") +
                        " through the second mount (" + second_line.split(" (")[-1])
            if not report.check("the second mount is removed again", not still,
                                f"exit {code}: {err.strip()[:200]}"):
                keep_running = browser.leave_running = True
                report.info(f"STOPPED. Second mount still at {second}. The browser "
                            f"(pid {browser.pid}) is left running so that the server "
                            "stays alive. Run: umount \"%s\" and then quit the browser."
                            % second)
                raise SystemExit

    # c. Another user: for the owner.
    other = "/private/tmp/caracol-nfs-other"
    report.info("c. NOT RUN (needs another account). While the mount is up "
                "(CARACOL_KEEP_MOUNT=1 ./07_nfs_exposure.py keeps it up), run as the "
                "owner:")
    report.info(f"     sudo -u nobody /bin/mkdir -p {other}")
    report.info(f"     sudo -u nobody /sbin/mount -o {options} -t nfs 127.0.0.1:/mnt "
                f"{other}")
    report.info(f"     sudo -u nobody /bin/ls {other}/tabs/by-id      "
                "# a listing = other users can read your tabs")
    report.info(f"     sudo /sbin/umount {other}                      "
                "# before TabFS is turned off")
    report.info("   Expected for a private mount: the mount command fails.")

    if os.environ.get("CARACOL_KEEP_MOUNT") == "1":
        input("The mount is up. Press Return to turn TabFS off and end the check... ")
    fs.turn_off(report, settings, browser)
except fs.MountHung as hung:
    keep_running = browser.leave_running = True
    report.check("the mount answers within the time limit", False, str(hung))
    report.info("STOPPED. The browser is left running (pid %d). Do not kill it."
                % browser.pid)
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

if not keep_running:
    browser.close(wait=60)
    report.check("after the browser exits no mount is left in the profile",
                 not fs.is_mounted(fs.mount_point(browser)),
                 "DEAD MOUNT? " + fs.mount_point(browser))
    if second and not any(second in l for l in subprocess.run(
            ["/sbin/mount"], capture_output=True, text=True, timeout=10
    ).stdout.splitlines()):
        os.rmdir(second)
    browser.remove_profile()
report.finish()
