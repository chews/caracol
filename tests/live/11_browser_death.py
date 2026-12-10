#!/usr/bin/env python3
"""Check 11, the browser dies while TabFS is mounted. The helper must see the
end of its stdin, unmount and exit; nothing may stay mounted.

  ./11_browser_death.py sigterm    the browser gets SIGTERM (a clean quit path)
  ./11_browser_death.py sigkill    the browser gets SIGKILL. RUN LAST AND ONCE.

No default: name the step. One step per run. Run alone, with nothing else
running. `sigkill` can leave a dead FUSE-T mount, which only
`sudo umount -f <path>` or a reboot removes. So this script:
  - does not start while any FUSE-T mount exists (no override for sigkill);
  - writes the mount line and the NFS port to results/11_*.journal (fsync)
    before the signal;
  - never touches the mount point after the signal (only /sbin/mount, ps);
  - if a mount without a server remains: does not retry, starts a holder on
    the server's port (so that a later FUSE-T server takes another port, as
    ~/caracol-mnt-test/hold_port.py did), prints the `sudo umount -f` line for
    the owner, and keeps the profile folder. Reboot soon after that; do not
    work for hours beside a dead mount.
"""
import os
import re
import signal
import subprocess
import sys
import time

from cdp import (Browser, CdpError, Report, Settings, fuse_t_mounts, journal,
                 mount_lines, serve_pages, wait_for)
import tabfs_live as fs

if len(sys.argv) != 2 or sys.argv[1] not in ("sigterm", "sigkill"):
    sys.exit(__doc__)
STEP = sys.argv[1]
SIGNAL = signal.SIGTERM if STEP == "sigterm" else signal.SIGKILL
LIMIT = 15      # seconds for unmount and exit ("about 10 s")
PATIENCE = 90   # then the state is judged

HOLDER = """
import socket, sys
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1]))); s.listen(16)
while True:
    c, _ = s.accept(); c.close()
"""


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def listen_port(pid):
    out = subprocess.run(["/usr/sbin/lsof", "-b", "-w", "-nP", "-a", "-p", str(pid),
                          "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True,
                         timeout=15).stdout
    match = re.search(r"TCP \S+:(\d+) \(LISTEN\)", out)
    return int(match.group(1)) if match else 0


def port_in_use(port):
    out = subprocess.run(["/usr/sbin/lsof", "-b", "-w", "-nP", f"-iTCP:{port}",
                          "-sTCP:LISTEN"], capture_output=True, text=True,
                         timeout=15).stdout
    return len(out.splitlines()) > 1


report = Report("11 browser death " + STEP)
if STEP == "sigkill" and fuse_t_mounts():
    report.skip("browser SIGKILL while mounted",
                "a FUSE-T mount exists already: " + ", ".join(fuse_t_mounts()))
    report.finish()
if not fs.preflight(report):
    report.finish()
base, server = serve_pages({"/one.html": ("Death page", "A page for the mount.")})

browser = Browser()
killed = False
try:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        raise SystemExit
    browser.new_page(base + "/one.html", new_window=True)
    point = fs.turn_on(report, settings, browser, "read_only")
    if not point:
        raise SystemExit
    root, err = fs.ls(point)
    if not report.check("the mount answers before the signal",
                        root is not None and "tabs" in root, f"{root} {err}"):
        raise SystemExit
    helpers = browser.children("caracol_tabfs")
    servers = browser.children("go-nfsv4")
    if not report.check("one helper and one NFS server", len(helpers) == 1 and
                        len(servers) == 1, f"{helpers} {servers}"):
        fs.turn_off(report, settings, browser)
        raise SystemExit
    helper, nfs = helpers[0], servers[0]
    port = listen_port(nfs)
    line = next((l for l in mount_lines() if f" on {point} (" in l), "")
    journal(f"MOUNT LINE: {line}")
    journal(f"NFS PORT: {port}  helper pid {helper}  server pid {nfs}  "
            f"browser pid {browser.pid}")
    journal(f'IF A DEAD MOUNT RESULTS: sudo umount -f "{point}"')
    report.info(f"mount: {line}")
    report.info(f"NFS port {port}, helper {helper}, server {nfs}")
    if not report.check("the NFS port is known before the signal", port > 0):
        fs.turn_off(report, settings, browser)
        raise SystemExit

    journal(f"-> {STEP.upper()} browser pid {browser.pid}")
    os.kill(browser.pid, SIGNAL)
    killed = True
    started = time.monotonic()

    def all_gone():
        return (not alive(browser.pid) and not alive(helper) and not alive(nfs)
                and not fs.is_mounted(point))

    wait_for(all_gone, PATIENCE, 0.5)
    took = time.monotonic() - started
    try:
        browser.process.wait(5)     # Reap our child.
    except subprocess.TimeoutExpired:
        pass
    mounted = fs.is_mounted(point)
    report.check("the browser process is gone", not alive(browser.pid))
    report.check("the mount is gone", not mounted, point)
    report.check("the helper exited", not alive(helper), f"pid {helper}")
    report.check("the NFS server exited", not alive(nfs), f"pid {nfs}")
    report.check(f"all of that within {LIMIT} s", all_gone() and took <= LIMIT,
                 f"{took:.1f} s")
    report.info(f"time from {STEP.upper()} to a clean state: "
                + (f"{took:.1f} s" if all_gone() else f"not reached in {PATIENCE} s"))
    left = [p for p in subprocess.run(["/usr/bin/pgrep", "-f", browser.user_data_dir],
                                      capture_output=True, text=True).stdout.split()]
    report.check("no process of this profile is left", not left, str(left))

    if mounted:
        if alive(helper):
            report.info(f"The helper (pid {helper}) is alive and still tries to "
                        "unmount: NOT a dead mount yet. Do not kill it. Close "
                        "whatever uses the mount; look again with /sbin/mount.")
        else:
            report.info("DEAD MOUNT: the helper is gone and the mount is still in "
                        "the table. NO RETRY.")
            report.info(f'For the owner:  sudo umount -f "{point}"   then reboot or '
                        "at least stop the holder below.")
            if not port_in_use(port):
                holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(port)],
                                          stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL,
                                          start_new_session=True)
                journal(f"port holder pid {holder.pid} on 127.0.0.1:{port}")
                report.info(f"Port holder started: pid {holder.pid} on 127.0.0.1:{port} "
                            f"(stop it after the umount: kill {holder.pid}).")
            else:
                report.info(f"Port {port} still has a listener (the server lives?); "
                            "no holder started.")
            report.info(f"The profile folder is kept: {browser.user_data_dir}")
except fs.MountHung as hung:
    browser.leave_running = not killed
    report.check("the mount answers within the time limit", False, str(hung))
    report.info("STOPPED. Nothing was killed after this point.")
except SystemExit:
    pass
except CdpError as error:
    report.check("the DevTools driver works", False, str(error))

# finish() closes a browser that still lives (the paths that stopped before the
# signal) and deletes the profile only if nothing is mounted inside it.
report.finish()
