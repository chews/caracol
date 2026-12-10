#!/usr/bin/env python3
"""Fake browser peer for caracol_tabfs (protocol: docs/contracts/tabfs_protocol.md).

Starts the helper with pipes and serves a small fixed tree:

  /hello.txt            "hello from the fake browser\n"
  /big.bin              2 MiB + 123 bytes of a fixed pattern (tests 512 KiB chunking)
  /notes.txt            writable, starts empty
  /dir/                 directory
  /dir/link             symlink -> ../hello.txt
  /dir/name with space  file "x\n" (entry name that needs no escape, but has a space)

  /append.txt           writable; after every write the peer stores the text + "\n" (D3 test)
  new files             mknod in "/" creates a writable file; "flush" is answered (all ops are
                        logged one per line to <state>/requests.log: "op path fh=N [size= off=]")
  /clock.txt            grows by one byte every second (tests the NFS client's attribute cache)
  /denied.txt           getattr works, open fails with EACCES (13)

On SIGUSR1 it closes the helper's stdin (as a dying browser would); on SIGUSR2 it sends the
helper SIGTERM instead. Then it waits up to 40 s for the helper to exit and exits with the
helper's exit code (or 99 on timeout).

usage: fake_peer.py <helper> <mount-point> <state-dir>
  state-dir receives: mounted (after the "mounted" notice), big.expected, helper.pid, helper.exit

Socket mode (protocol v3, §9 of the contract; for the File Provider extension):
usage: fake_peer.py --socket <socket-path> <state-dir>
  Listens on an AF_UNIX socket (dir 0700, socket 0600, at most 4 connections) and serves the
  same tree. Adds `hello` and `changes`, getattr `st_mtime_ms` as a change stamp (latest mark
  of the path or an ancestor), and `unlink` of files made by mknod. Every successful write op
  marks the parent. SIGUSR1 adds /new-<n>.txt to "/" and marks "/". SIGTERM removes the socket
  and exits 0. state-dir receives: big.expected, peer.pid, listening, requests.log.
"""
import base64, json, os, random, select, signal, socket, struct, subprocess, sys, time

SOCKET_MODE = sys.argv[1] == "--socket"
if SOCKET_MODE:
    sock_path, state = sys.argv[2:4]
else:
    helper, mnt, state = sys.argv[1:4]

S_IFDIR, S_IFREG, S_IFLNK = 0o040000, 0o100000, 0o120000
EEXIST = 17
ENOENT, EIO, EINVAL, ENOTSUP, ENOSYS, EPERM, EACCES = 2, 5, 22, 45, 78, 1, 13
MAX_MESSAGE = 1024 * 1024
MAX_CHUNK = 512 * 1024

big = bytes((i * 7 + (i >> 9)) & 0xFF for i in range(2 * 1024 * 1024 + 123))
with open(os.path.join(state, "big.expected"), "wb") as f:
    f.write(big)

files = {
    "/hello.txt": b"hello from the fake browser\n",
    "/big.bin": big,
    "/notes.txt": b"",
    "/append.txt": b"",
    "/denied.txt": b"secret\n",
    "/dir/name with space": b"x\n",
}
start_time = time.time()


def clock_bytes():
    return b"x" * (1 + int(time.time() - start_time)) + b"\n"


writable = {"/notes.txt", "/append.txt"}
dirs = {"/": ["hello.txt", "big.bin", "notes.txt", "append.txt", "denied.txt", "clock.txt", "dir"], "/dir": ["link", "name with space"]}
links = {"/dir/link": "../hello.txt"}
handles, next_fh = {}, [1]
max_read_seen = [0]


def b64(data):
    return base64.b64encode(data).decode("ascii")


def handle(req):
    """Like the real browser (protocol 2.1): every successful getattr carries st_mtime_ms = now.
    Socket mode (v3): the stamp of the latest mark instead, and write ops mark the parent."""
    if SOCKET_MODE:
        return handle_v3(req)
    resp = handle_op(req)
    if req.get("op") == "getattr" and "error" not in resp:
        resp.setdefault("st_mtime_ms", int(time.time() * 1000))
    return resp


# v3 change log (contract §9.3, §9.4): epoch, seq, ring of (seq, container), stamps per path.
epoch = str(random.getrandbits(63) + 1)
seq = [0]
ring = []  # (seq, container path)
RING_MAX = 2048
stamps = {}  # path -> ms of its latest mark
start_ms = int(start_time * 1000)
last_stamp = [start_ms]
WRITE_OPS = ("write", "truncate", "mknod", "unlink", "mkdir", "flush", "release")


def anchor():
    return f"{epoch}:{seq[0]}"


def parent_of(path):
    return path.rsplit("/", 1)[0] or "/"


def mark(container):
    seq[0] += 1
    last_stamp[0] = max(int(time.time() * 1000), last_stamp[0] + 1)
    stamps[container] = last_stamp[0]
    ring.append((seq[0], container))
    del ring[:-RING_MAX]


def stamp_of(path):
    best, p = start_ms, path
    while True:
        best = max(best, stamps.get(p, 0))
        if p == "/":
            return best
        p = parent_of(p)


def changes(since):
    try:
        ep, s = since.split(":")
        s = int(s)
    except ValueError:
        ep, s = None, -1
    oldest = ring[0][0] if ring else seq[0] + 1
    if ep != epoch or s > seq[0] or (s < seq[0] and s + 1 < oldest):
        return {"anchor": anchor(), "containers": [], "reset": True}
    return {"anchor": anchor(), "containers": sorted({c for n, c in ring if n > s}), "reset": False}


def handle_v3(req):
    op, path = req.get("op"), req.get("path", "")
    if op == "hello":
        if not isinstance(req.get("proto"), int):
            return {"error": EINVAL}
        return {"proto": 3, "epoch": epoch, "anchor": anchor()}
    if op == "changes":
        if not isinstance(req.get("since"), str):
            return {"error": EINVAL}
        return changes(req["since"])
    if op == "unlink" and path in writable and path not in ("/notes.txt", "/append.txt"):
        del files[path]
        writable.discard(path)
        dirs[parent_of(path)].remove(path.rsplit("/", 1)[-1])
        resp = {}
    else:
        written = op in ("flush", "release") and req.get("fh") in dirty
        resp = handle_op(req)
        if op == "write" and "error" not in resp:
            dirty.add(req["fh"])
        if op in ("flush", "release"):
            dirty.discard(req.get("fh"))
            if not written:
                return resp
    if op in WRITE_OPS and "error" not in resp:
        mark(parent_of(path))
    if op == "getattr" and "error" not in resp:
        resp.setdefault("st_mtime_ms", stamp_of(path))
    return resp


dirty = set()  # handles written since their last flush


def handle_op(req):
    op, path = req.get("op"), req.get("path", "")
    if path.rsplit("/", 1)[-1].startswith("._"):
        return {"error": ENOTSUP}
    if op == "getattr":
        if path in dirs:
            return {"st_mode": S_IFDIR | 0o755, "st_nlink": 3, "st_size": 0}
        if path in links:
            return {"st_mode": S_IFLNK | 0o444, "st_nlink": 1, "st_size": len(links[path])}
        if path == "/clock.txt":
            return {"st_mode": S_IFREG | 0o444, "st_nlink": 1, "st_size": len(clock_bytes()),
                    "st_mtime_ms": int(start_time * 1000) + 1000 * (len(clock_bytes()) - 2)}
        if path in files:
            mode = 0o644 if path in writable else 0o444
            return {"st_mode": S_IFREG | mode, "st_nlink": 1, "st_size": len(files[path])}
        return {"error": ENOENT}
    if op in ("opendir", "releasedir"):
        return {"fh": 0} if op == "opendir" else {}
    if op == "readdir":
        if path not in dirs:
            return {"error": ENOENT}
        return {"entries": [".", ".."] + dirs[path]}
    if op == "readlink":
        return {"buf": b64(links[path].encode())} if path in links else {"error": ENOENT}
    if op == "open":
        if path == "/clock.txt":
            fh = next_fh[0]
            next_fh[0] += 1
            handles[fh] = bytearray(clock_bytes())
            return {"fh": fh}
        if path not in files:
            return {"error": ENOENT}
        if path == "/denied.txt":
            return {"error": EACCES}
        if (req["flags"] & 3) and path not in writable:
            return {"error": EPERM}
        fh = next_fh[0]
        next_fh[0] += 1
        handles[fh] = bytearray(files[path])
        return {"fh": fh}
    if op == "read":
        if req["size"] > MAX_CHUNK:
            return {"error": EINVAL}
        max_read_seen[0] = max(max_read_seen[0], req["size"])
        data = handles.get(req["fh"])
        if data is None:
            return {"error": EIO}
        return {"buf": b64(bytes(data[req["offset"]:req["offset"] + req["size"]]))}
    if op == "write":
        data = handles.get(req["fh"])
        if data is None or path not in writable:
            return {"error": EPERM}
        buf = base64.b64decode(req["buf"])
        off = req["offset"]
        if len(data) < off:
            data.extend(b"\0" * (off - len(data)))
        data[off:off + len(buf)] = buf
        if path == "/append.txt":
            # The browser changes content behind the mount: it stores the text plus one "\n"
            # (so the size differs from what the writer wrote). verify's D3 test.
            data[:] = bytes(data).rstrip(b"\n") + b"\n"
        files[path] = bytes(data)
        return {"size": len(buf)}
    if op == "truncate":
        if path not in writable:
            return {"error": EPERM}
        files[path] = files[path][:req["size"]].ljust(req["size"], b"\0")
        return {}
    if op == "release":
        handles.pop(req.get("fh"), None)
        return {}
    if op == "flush":
        return {} if req.get("fh") in handles else {"error": EIO}
    if op == "mknod":
        parent = path.rsplit("/", 1)[0] or "/"
        if parent != "/":
            return {"error": EPERM}
        if path in files or path in dirs or path in links:
            return {"error": EEXIST}
        files[path] = b""
        writable.add(path)
        dirs["/"].append(path[1:])
        return {}
    if op in ("unlink", "mkdir"):
        return {"error": EPERM}
    return {"error": ENOSYS}


def main():
    proc = subprocess.Popen([helper, mnt], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out_fd, in_pipe = proc.stdout.fileno(), proc.stdin
    open(os.path.join(state, "helper.pid"), "w").write(str(proc.pid))
    stop = [False]
    by_term = [False]
    signal.signal(signal.SIGUSR1, lambda *_: stop.__setitem__(0, True))

    def on_usr2(*_):
        by_term[0] = True
        proc.terminate()
        stop[0] = True
    signal.signal(signal.SIGUSR2, on_usr2)
    buf = b""
    while not stop[0]:
        try:
            r, _, _ = select.select([out_fd], [], [], 0.2)
        except InterruptedError:
            continue
        if not r:
            if proc.poll() is not None:
                break
            continue
        chunk = os.read(out_fd, 1 << 20)
        if not chunk:
            break
        buf += chunk
        while len(buf) >= 4:
            (n,) = struct.unpack("<I", buf[:4])
            if n == 0 or n > MAX_MESSAGE:
                print(f"fake_peer: bad frame length {n}", file=sys.stderr)
                sys.exit(98)
            if len(buf) < 4 + n:
                break
            req = json.loads(buf[4:4 + n])
            buf = buf[4 + n:]
            if req.get("id") == 0:
                if req.get("op") == "mounted":
                    open(os.path.join(state, "mounted"), "w").write(req.get("path", ""))
                continue
            rop = req.get("op")
            extra = ""
            if rop == "read":
                extra = f" size={req.get('size')} off={req.get('offset')}"
            elif rop == "write":
                extra = f" size={len(base64.b64decode(req.get('buf', '')))} off={req.get('offset')}"
            with open(os.path.join(state, "requests.log"), "a") as log:
                log.write(f"{rop} {req.get('path', '')} fh={req.get('fh', '-')}{extra}\n")
            resp = handle(req)
            resp["id"] = req["id"]
            data = json.dumps(resp).encode()
            assert len(data) <= MAX_MESSAGE
            in_pipe.write(struct.pack("<I", len(data)) + data)
            in_pipe.flush()

    print(f"fake_peer: stopping helper (largest read request {max_read_seen[0]})",
          file=sys.stderr)
    if not by_term[0]:  # SIGTERM mode keeps stdin open: only the signal may end the helper.
        in_pipe.close()
    deadline = time.time() + 40  # a busy mount keeps the helper alive on purpose
    while proc.poll() is None and time.time() < deadline:
        # Keep draining so the helper never blocks on a full stdout pipe.
        r, _, _ = select.select([out_fd], [], [], 0.1)
        if r and not os.read(out_fd, 1 << 20):
            time.sleep(0.05)
    code = proc.poll()
    if code is None:
        proc.kill()
        code = 99
    open(os.path.join(state, "helper.exit"), "w").write(str(code))
    sys.exit(code)


def log_request(req):
    rop = req.get("op")
    extra = ""
    if rop == "read":
        extra = f" size={req.get('size')} off={req.get('offset')}"
    elif rop == "write":
        extra = f" size={len(base64.b64decode(req.get('buf', '')))} off={req.get('offset')}"
    with open(os.path.join(state, "requests.log"), "a") as log:
        log.write(f"{rop} {req.get('path', '')} fh={req.get('fh', '-')}{extra}\n")


def socket_main():
    os.makedirs(os.path.dirname(sock_path), mode=0o700, exist_ok=True)
    os.chmod(os.path.dirname(sock_path), 0o700)
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    os.chmod(sock_path, 0o600)
    srv.listen(8)
    open(os.path.join(state, "peer.pid"), "w").write(str(os.getpid()))
    stop, added = [False], [0]
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__(0, True))
    signal.signal(signal.SIGUSR1, lambda *_: added.__setitem__(0, added[0] + 1))
    made = 0
    conns = {}  # socket -> input buffer
    open(os.path.join(state, "listening"), "w").write(sock_path)
    while not stop[0]:
        while made < added[0]:  # SIGUSR1: a new file appears in "/"
            made += 1
            name = f"new-{made}.txt"
            files["/" + name] = f"new file {made}\n".encode()
            dirs["/"].append(name)
            mark("/")
        try:
            r, _, _ = select.select([srv] + list(conns), [], [], 0.2)
        except InterruptedError:
            continue
        for s in r:
            if s is srv:
                c, _ = srv.accept()
                if len(conns) >= 4:
                    c.close()
                else:
                    conns[c] = b""
                continue
            chunk = s.recv(1 << 20)
            if not chunk:
                del conns[s]
                s.close()
                continue
            buf = conns[s] + chunk
            while len(buf) >= 4:
                (n,) = struct.unpack("<I", buf[:4])
                if n == 0 or n > MAX_MESSAGE:  # broken peer: close this connection only
                    print(f"fake_peer: bad frame length {n}", file=sys.stderr)
                    buf = None
                    break
                if len(buf) < 4 + n:
                    break
                req = json.loads(buf[4:4 + n])
                buf = buf[4 + n:]
                if req.get("id") == 0:
                    continue
                log_request(req)
                resp = handle(req)
                resp["id"] = req["id"]
                data = json.dumps(resp).encode()
                assert len(data) <= MAX_MESSAGE
                s.sendall(struct.pack("<I", len(data)) + data)
            if buf is None:
                del conns[s]
                s.close()
            else:
                conns[s] = buf
    for c in conns:
        c.close()
    srv.close()
    os.unlink(sock_path)
    sys.exit(0)


if __name__ == "__main__":
    socket_main() if SOCKET_MODE else main()
