"""Shared by 06_tabfs.py and 07_nfs_exposure.py: the safety rules for work on
a FUSE-T mount.

Rules (a dead FUSE-T mount needs `sudo umount -f`, and anything that touches
it hangs for ever):
  1. Never start while a FUSE-T mount exists (`/sbin/mount` only; no stat).
  2. Every file operation runs in a child process with a time limit. A child
     that passes the limit is NOT killed and NOT waited for (a process in an
     NFS call cannot be killed); the check stops and leaves everything running.
  3. No child has its working directory inside the mount.
  4. The profile folder is deleted only when nothing is mounted in it.
  5. `lsof` only with -b (no stat): without it lsof stats every mount point
     and can hang on a dead one.
"""
import errno
import os
import subprocess
import sys

from cdp import fuse_t_mounts, journal, mount_lines, wait_for

LIMIT = 10  # seconds for one file operation


class MountHung(Exception):
    pass


KNOWN_DEAD = set()   # FUSE-T mounts that existed before the start. Never touched.


def port_holder(port=52100):
    """The command of a process that listens on 127.0.0.1:<port>, or ''."""
    out = subprocess.run(["/usr/sbin/lsof", "-b", "-w", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
                         capture_output=True, text=True, timeout=15).stdout
    lines = out.splitlines()[1:]
    return lines[0].split()[0] + " pid " + lines[0].split()[1] if lines else ""


def preflight(report):
    """False (after a SKIP line) if the machine is not safe for a mount test.

    With a FUSE-T mount already there (normally a dead one) the check runs only
    with CARACOL_ALLOW_DEAD_MOUNT=1 and only if something that is not an NFS
    server holds 127.0.0.1:52100: a new FUSE-T server then takes the next port
    and does not collide with the dead mount's port."""
    if any(line.startswith("<mount timed out>") for line in mount_lines()):
        report.skip("every TabFS mount check", "/sbin/mount did not answer in 10 s")
        return False
    if not os.path.exists("/usr/local/bin/go-nfsv4"):
        report.skip("every TabFS mount check",
                    "FUSE-T is not installed (/usr/local/bin/go-nfsv4 is missing)")
        return False
    dead = fuse_t_mounts()
    if not dead:
        return True
    fix = " ; ".join(f'sudo umount -f "{p}"' for p in dead)
    if os.environ.get("CARACOL_ALLOW_DEAD_MOUNT") != "1":
        report.skip("every TabFS mount check",
                    "a FUSE-T mount exists already; a new mount can hang while it "
                    "is there. Ask the owner to run: " + fix +
                    "  (or, with a holder on port 52100: CARACOL_ALLOW_DEAD_MOUNT=1)")
        return False
    holder = port_holder()
    if not holder or holder.startswith("go-nfsv4"):
        report.skip("every TabFS mount check",
                    "CARACOL_ALLOW_DEAD_MOUNT=1 needs a port holder on 127.0.0.1:52100 "
                    f"(found: {holder or 'nothing'}); without it the new server takes "
                    "the dead mount's port and hangs")
        return False
    KNOWN_DEAD.update(dead)
    report.info(f"running beside {len(dead)} FUSE-T mount(s) that existed before "
                f"(never touched); port 52100 is held by {holder}")
    return True


def run(args, limit=LIMIT):
    """(exit code, stdout, stderr) of a command; raises MountHung at the limit."""
    journal("-> " + " ".join(a if len(a) < 90 else "..." + a[-87:] for a in args[:4]))
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, cwd="/")
    try:
        out, err = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        raise MountHung(f"no answer in {limit} s: {' '.join(args)[:120]} "
                        f"(pid {process.pid} left alone)")
    return process.returncode, out, err


def ls(path):
    code, out, err = run(["/bin/ls", "-1", path])
    return (out.splitlines() if code == 0 else None), err.strip()


def size(path):
    """st_size as the kernel reports it now, or None."""
    code, out, err = run(["/usr/bin/stat", "-f", "%z", path])
    return int(out) if code == 0 and out.strip().isdigit() else None


def cat(path):
    code, out, err = run(["/bin/cat", path])
    return (out if code == 0 else None), err.strip()


WRITER = r"""
import errno, os, sys
path, data = sys.argv[1], sys.argv[2].encode()
step = "open"
try:
    fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
    step = "write"
    os.write(fd, data)
    step = "fsync"
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    step = "close"
    os.close(fd)
    print("ok")
except OSError as e:
    print(step + ":" + errno.errorcode.get(e.errno, str(e.errno)))
"""


CHUNK_WRITER = r"""
import errno, os, sys
path, size = sys.argv[1], int(sys.argv[2])
data = sys.stdin.buffer.read()
step = "open"
try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    step = "write"
    for i in range(0, len(data), size):
        os.write(fd, data[i:i + size])
    step = "close"
    os.close(fd)
    print("ok")
except OSError as e:
    print(step + ":" + errno.errorcode.get(e.errno, str(e.errno)))
"""


def write_new(path, text, chunk=1 << 20, limit=30):
    """Creates (or replaces) a file and writes `text` in pieces of `chunk`
    bytes, one write(2) each, then closes. 'ok' or '<step>:<ERRNO>'."""
    journal(f"-> write_new {len(text)} bytes ...{path[-80:]}")
    process = subprocess.Popen([sys.executable, "-c", CHUNK_WRITER, path, str(chunk)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, cwd="/")
    try:
        out, err = process.communicate(text.encode(), timeout=limit)
    except subprocess.TimeoutExpired:
        raise MountHung(f"no answer in {limit} s: write {path[-60:]} "
                        f"(pid {process.pid} left alone)")
    return out.decode().strip() or f"writer failed: {err.decode().strip()[-120:]}"


def read_bytes(path, limit=20):
    """The file's bytes, or (None, error text)."""
    journal(f"-> read_bytes ...{path[-80:]}")
    process = subprocess.Popen(["/bin/cat", path], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, cwd="/")
    try:
        out, err = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        raise MountHung(f"no answer in {limit} s: cat {path[-60:]} "
                        f"(pid {process.pid} left alone)")
    return (out if process.returncode == 0 else None), err.decode().strip()


def write(path, text):
    """'ok', or '<step>:<ERRNO>' for the step that failed (open, write, fsync,
    close). The macOS NFS client can report a refused write as late as close."""
    code, out, err = run([sys.executable, "-c", WRITER, path, text])
    return out.strip() or f"writer failed: {err.strip()[:100]}"


def remove(path):
    code, _, err = run(["/bin/rm", path])
    return "ok" if code == 0 else err.strip()[-80:]


def touch(path):
    code, _, err = run(["/usr/bin/touch", path])
    return "ok" if code == 0 else err.strip()[-80:]


def mkdir(path):
    code, _, err = run(["/bin/mkdir", path])
    return "ok" if code == 0 else err.strip()[-80:]


def mount_point(browser):
    return os.path.join(browser.profile_dir, "Caracol", "tabfs", "mnt")


def is_mounted(path):
    return path in fuse_t_mounts()


def write_until(path, text, done, limit=75):
    """Writes `text` every 3 s until `done()` is true. Returns (seconds, last
    result). The NFS client caches a file's mode bits (up to 60 s with the
    train 1 helper), so a file that was read-only a moment ago can refuse an
    open for a while although the browser would accept the write."""
    import time
    start = time.monotonic()
    result = ""
    while True:
        result = write(path, text)
        for _ in range(6):
            if done():
                return time.monotonic() - start, result
            time.sleep(0.5)
        if time.monotonic() - start > limit:
            return None, result


def turn_on(report, settings, browser, mode="read_only"):
    """Sets the mode and waits for the mount. Returns the mount point or None."""
    point = mount_point(browser)
    settings.must("caracolSetTabFsMode", mode)
    mounted = wait_for(lambda: is_mounted(point), 20)
    if not report.check(f"mode {mode}: the mount appears at <profile>/Caracol/tabfs/mnt",
                        mounted, f"mounts: {fuse_t_mounts()}; TabFS status: "
                                 f"{settings.section('tabfs')}"):
        return None
    wait_for(lambda: settings.section("tabfs").get("Mounted") is True, 10)
    return point


def turn_off(report, settings, browser):
    """Sets mode off and waits until the mount and the helper are gone."""
    point = mount_point(browser)
    settings.must("caracolSetTabFsMode", "off")
    gone = wait_for(lambda: not is_mounted(point), 40, 1)
    report.check("mode off: the mount goes away", gone,
                 f"still mounted at {point}; helpers: {settings.state().get('helpers')}")
    helper_gone = wait_for(lambda: not browser.children("caracol_tabfs"), 10, 1)
    report.check("mode off: the helper process exits", helper_gone,
                 str(browser.children("caracol_tabfs")))
    return bool(gone)


def find_tab(point, url):
    """The by-id entry of the tab that shows `url`, or None."""
    ids, _ = ls(os.path.join(point, "tabs", "by-id"))
    for tab_id in ids or []:
        text, _ = cat(os.path.join(point, "tabs", "by-id", tab_id, "url.txt"))
        if text is not None and text.strip() == url:
            return tab_id
    return None
