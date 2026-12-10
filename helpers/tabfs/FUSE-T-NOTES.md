# FUSE-T 1.2.9 notes for `caracol_tabfs`

Written 2026-12-07 by `tabfs-helper`. Nothing here needed a mount: sources are the FUSE-T wiki,
its GitHub issues, `strings` on the installed binaries, and `~/Library/Logs/fuse-t/fuse-t.log`
from earlier runs. Items marked **(observed)** were seen on this Mac; **(reported)** come only
from GitHub issues; **(inferred)** is my reasoning.

## Live results, 2026-12-07 15:07 (two attempts, with one dead mount still present)

| Question | Result |
|---|---|
| Does the port trick work? A dead `hard` mount (its server was on 52100) existed. A Python listener on 127.0.0.1:52100 accepted and closed connections. | Yes. The new server logged `Failed to listen: 52100`, ran at `127.0.0.1:52101`, and mounted with `port=52101,mountport=52101`. `ls`, `cat` and all of `test/test.sh` worked (35 checks, 3 rounds). **Not proven:** I did not run a control mount without the holder (it could have hung); the two earlier hung runs (13:42 and 13:44, same port 52100, dead mounts present) are the only control. |
| Does `-o attrcache-timeout=1` give `actimeo=1`? | Yes, **but only without `-o noattrcache`.** With both options the mount line was `-o port=...,nonegnamecache,noacc` and the server ran with `--attrcache=false` only. With `attrcache-timeout=1` alone the server ran with `--attrcache-timeout=1` and the mount line was `-o port=52101,mountport=52101,vers=4,actimeo=1`. The helper now passes only `-oattrcache-timeout=1`. |
| Is the attribute cache short on the live mount? | `nfsstat -m` showed `acregmax` 0 or 1. A file growing by one byte per second (`/clock.txt`) showed a new `st_size` within 3 s, and `cat` was not cut. I did not run a control with the old options. |
| Does plain `unmount(2)` (no force) work for the mounting user on a live FUSE-T mount? | Yes: stdin EOF and SIGTERM both unmounted in under 1 s, exit 0. With a shell inside the mount the helper stayed alive and logged "busy" (EBUSY), then unmounted and exited 0 when the shell left. |
| Read size | The macOS NFS client asked for at most 32768 bytes per `read` (`rwsize` default). A 2 MiB file is 64 reads. The helper's 512 KiB chunking never ran. `-o rwsize=N` could cut the request count; untested. |

### Should the port trick go into the product?
No, keep it a test-only measure. A dead mount is a fault that only root can clear; hiding it
would let the browser run beside it, but it would not remove it. The product should do three
other things: (1) the helper already refuses a mount point that `getfsstat` lists (exit 3);
(2) `TabFsService` should list mounts whose `f_mntfromname` starts with `fuse-t:` under its
mount folder and show "dead FUSE-T mount, run `sudo umount -f <path>`" on `chrome://caracol`
(never `stat` the path; use `getfsstat(MNT_NOWAIT)`); (3) a fresh mount path per start is
cheap but does not help while a dead mount holds the same server port: the port holder is
the only thing that worked. If the owner wants a workaround in the product, probe port 52100
first with `connect()`; if nothing listens and `getfsstat` shows a `fuse-t:` mount, start the
holder (a thread in `TabFsService`) before launching the helper. I do not recommend it before
more tests.

## Question: is NFS port 52100 fixed, and can two FUSE-T mounts exist at once?

**Short answer: 52100 is the default, not a fixed port. Several mounts can exist at once. Each
server takes the next free port.** Keep one mount per profile. The plan does not need a change.

| Fact | Status | Source |
|---|---|---|
| Each mount starts its own `go-nfsv4` server and a local TCP port. "After the filesystem process dies the server terminates, it also unmounts the folder." | documented | [README](https://github.com/macos-fuse-t/fuse-t/blob/main/README.md) |
| If 52100 is taken, the server logs `Failed to listen: 52100` and moves to the next port; the mount command then uses that port (`port=52101,mountport=52101`). | reported | [issue 131](https://github.com/macos-fuse-t/fuse-t/issues/131) ("every later mount logs `Failed to listen: 52100` and moves to the next port"), [issue 134](https://github.com/macos-fuse-t/fuse-t/issues/134) (log line with `port=52101`) |
| The format string `Failed to listen: %d` is in the server binary. | observed | `strings -a "/Library/Application Support/fuse-t/bin/go-nfsv4-1.2.9"` |
| Two or more volumes mounted at the same time work in one process and in separate processes. | reported | [issue 120](https://github.com/macos-fuse-t/fuse-t/issues/120) (Cryptomator, two vaults), [issue 128](https://github.com/macos-fuse-t/fuse-t/issues/128) (ntfs-3g plus dislocker-fuse, two mounts) |
| `-o listen_addr=<host:port>` (wiki: `-l 0:1234`) moves only the server. The mount command still says `port=52100`, so the mount fails (exit 61, connection refused). | observed | my test 2026-12-07 13:41: server log "running at 127.0.0.1:52777", then `mount [-o port=52100,mountport=52100,...]` failed twice with status 61. The wiki documents `-l` without saying the mount follows it. |
| Do not use `listen_addr` for ports. The default search from 52100 upward is enough. | inferred | the two rows above |
| Port count is not a limit for us: one helper per profile, and the owner's other FUSE-T file systems (sshfs and so on) each take another port. | inferred | |

### Why my second test hung (stale mounts)
The stale mounts from `tabfs`'s first runs are `hard` NFS mounts. Their servers are gone.
The kernel retries forever, so `ls`, `stat` and `cat` on them hang, and `umount -f` needs root.
A new mount while they exist **appeared in `mount` output, but `ls` and `cat` on it hung**.
The new server took 52100 again (the old one was gone, so the port was free). Why the new mount
hangs is **not proven**. My guess: the macOS NFS client keeps state per server address
(127.0.0.1:52100), and the dead mounts' recovery attempts hit the new server (this is the
"recovery" state that [issue 128](https://github.com/macos-fuse-t/fuse-t/issues/128) describes in
another setting). Test after the owner clears the mounts: start a second FUSE-T mount while a
healthy first one runs, and see that the second one gets 52101 and works. I have not done this.

## Things in FUSE-T that change what the helper must do

1. **Attribute caching is NOT really off with `-o noattrcache`, but `-o attrcache-timeout=N`
   probably fixes it.** FUSE-T passes `noacc` to `mount_nfs`; the right option is `noac`, so
   the macOS client keeps its default cache (`acregmin=5, acregmax=60, acdirmin=5,
   acdirmax=60`). Our mounts logged `nonegnamecache,noacc` **(observed in fuse-t.log)**.
   Source: [issue 134](https://github.com/macos-fuse-t/fuse-t/issues/134), open.
   Effect: `st_size`, `st_mode` and directory times can be up to 60 s old at the shell, and a
   `getattr` may never reach the browser. A stale `st_size` can cut `cat` output or pad it
   (NFS reads stop at the cached size).

   **Way out found by reading the binaries (confirmed live 2026-12-07, see the first section):**
   - `libfuse-t.dylib` has the mount option string `attrcache-timeout=%d` (`strings`), which
     it turns into the server flag `--attrcache-timeout=%d` (also a string in the library).
     The server `--help` says "non-default attribute cache timeout (sec)".
   - `go-nfsv4` has the format `,actimeo=%d` next to `,nonegnamecache,noacc`. So
     `-o attrcache-timeout=N` very likely adds `actimeo=N` to `mount_nfs`, and `actimeo=N`
     sets all four client timeouts (`acregmin/max`, `acdirmin/max`) to N seconds.
   - The helper now passes only `-o attrcache-timeout=1`. With `-o noattrcache` too, the timeout
     is dropped. `test/test.sh` checks it: `nfsstat -m` must show
     `acregmax<=1`, and a file that grows by one byte per second (`/clock.txt` in the fake
     peer) must show a new `st_size` within 3 s and must not be cut by `cat`.
   - Open points for the live run: (a) does `attrcache-timeout=0` mean `actimeo=0` (that is
     `noac`) or "use the default"? (the flag text says "non-default", so 0 may be ignored);
     (b) is the option ignored when `noattrcache` is also given? (c) the cost: with
     `actimeo=1` the client asks the browser about once a second per file in use; `0` or `1`
     is acceptable for tabs. Then the 5 s limit in your plan is met: a title change shows in
     `stat`/`cat` within about 1 s. If (b) is true, drop `-onoattrcache`.
   - Other routes I checked and rejected: the ini file (`/Library/Application
     Support/fuse-t/cfg/fuse-t.ini` is root-only; the server also reads `$HOME/.fuse-t/fuse-t.ini`,
     but its keys are global to every FUSE-T mount of the user and I found no timeout key in
     the shipped template); `/etc/nfs.conf` (root-only); a raw "pass NFS options" option
     (none exists in the library's option table).
   - Not a fix: `-o attr_timeout`, `entry_timeout`, `ac_attr_timeout` (libfuse's kernel-cache
     times). The wiki says the NFS client ignores the filesystem's attributes timeouts
     ("Caching of attributes is done by the client").
   - If the live test shows no effect: a fixed large `st_size` is NOT safe (NFS reads stop at
     `st_size`). Ideas left: NFSv4 close-to-open consistency (a new `open()` revalidates
     attributes, so `cat` may see the new size even with a long cache; unverified), or
     reporting the `noacc` typo upstream (issue 134 is open).
   - Live test plan item: change a tab title, then within 5 s `stat` and `cat title.txt`.

2. **`readdir` must list in the same order on every call.** When a listing needs more than one
   NFS READDIR reply, go-nfsv4 calls opendir/readdir(0)/releasedir again for each page and
   skips by position. A different order each time gives repeated and missing names.
   Source: [issue 136](https://github.com/macos-fuse-t/fuse-t/issues/136), open. The browser
   side must sort entries (for example by name or id) before it answers. The helper
   passes the order through unchanged. Put this in the route contract.
3. **`go-nfsv4` can outlive its parent and ignores SIGTERM in some builds.**
   [Issue 111](https://github.com/macos-fuse-t/fuse-t/issues/111) says it ignores SIGTERM;
   [issue 131](https://github.com/macos-fuse-t/fuse-t/issues/131) says it does exit on SIGTERM
   (1.2.9, NFS). Issue 131 also reports that a leaked server keeps holding port 52100. Our
   helper does not rely on signalling the server: it unmounts first, and the server ends on EOF.
4. **Do not let the helper exit before the unmount ends.** When the parent dies first, the
   server runs `umount -f`, which gives EPERM for a normal user and leaves a dead `hard` mount
   **(observed in fuse-t.log: "Parent process has died", then `unmount [-f ...]`, then
   `exit status 1`)**. Hence: plain `unmount(2)` (no `MNT_FORCE`) first, then wait. After a
   `SIGKILL` of the helper (the supervisor's last step after 10 s) the same dead-mount state
   can happen. The browser should `umount` any stale mount at start; a dead `hard` mount
   needs root, so a helper cannot fix that itself.
5. **`fuse_unmount` can block** while another mount of the same process exists
   ([issue 120](https://github.com/macos-fuse-t/fuse-t/issues/120)) or when the server never got
   a session ([issue 125](https://github.com/macos-fuse-t/fuse-t/issues/125)). The helper has one
   mount per process and a 10 s watchdog, so it is not affected. Keep one mount per process.
6. **A kernel panic is reported** from `nfs_vinvalbuf2` when a file system serves unstable
   attributes ([issue 109](https://github.com/macos-fuse-t/fuse-t/issues/109): Apple's NFS
   kext, not FUSE-T). Our attributes are volatile by nature (tab sizes change). This
   supports exact and stable `st_size` within one `open`..`release`.

## Documented mount options (wiki "Supported mount options") and my verdict

Source: [FUSE-T wiki, Home](https://github.com/macos-fuse-t/fuse-t/wiki). Options seen in the
installed library with `strings /usr/local/lib/libfuse-t.dylib`: `listen_addr=%s`, `backend=%s`,
`location=%s`, `rwsize=%d`, `noattrcache`; the server's `--help` lists `--attrcache`,
`--backend`, `--bonjour`, `--dontbrowse`, `--location`, `--namedattr`, `--nfc`,
`--noappledouble`, `--noatime`, `--nomtime`, `--readonly`, `--rwsize`, `--volname`, `-l`.

| Option | Meaning | Use for TabFS? |
|---|---|---|
| `-r` / `-o ro` | read-only | Not now (writes are needed for `evals/`). Candidate for a read-only mode. |
| `-o volname=NAME` | Finder name | Yes later, one name per profile. |
| `-o nobrowse` | hide volume in Finder | Probably yes; the mount is for tools, not for Finder. |
| `-o noattrcache` | disable attribute cache | Keep it, but see item 1: it does not reach the macOS client. |
| `-o rwsize=N` | read/write size, default 32768, power of two | Optional. Larger values mean fewer requests for `visible-tab.png`; the helper still cuts at 512 KiB. Untested. |
| `-o nfc` | NFC names | No (names are already sanitised ASCII-ish). |
| `-o nomtime`, `noappledouble` (`--noappledouble` server flag) | no mtime change on setattr; no `._` files | `noappledouble` is attractive: it would stop `._*` lookups. Not sure the library forwards it as `-o`. Untested. |
| `-o backend=smb|nfs|fskit` | server type; default NFS | Keep NFS (SMB: [issue 78](https://github.com/macos-fuse-t/fuse-t/issues/78) "ready for production?" open; Bonjour name clashes in [issue 116](https://github.com/macos-fuse-t/fuse-t/issues/116)). |
| `-o location=ALIAS` | name in the `fuse-t:/mnt` source; needs `/etc/hosts` | No. |
| `-l ADDR` / `-o listen_addr=` | server address | **No.** Breaks the mount (see above). |
| `-d` | debug log in `~/Library/Logs/fuse-t/` | Useful for diagnosis only. |

Config file `/Library/Application Support/fuse-t/cfg/fuse-t.ini`: every key is commented out
(`backend=nfs`, `bonjour=false`, `logfile=$HOME/Library/Logs/fuse-t/fuse-t.log`, `rwsize=0`,
...). Defaults apply. **(observed)**

## Run-time needs of FUSE-T, as seen
- `libfuse-t` finds the server by `FUSE_NFSSRV_PATH`, else `/usr/local/bin/go-nfsv4`
  (`strings` on `libfuse-t.a`). `/usr/local/bin/go-nfsv4` is a symlink to
  `/Library/Application Support/fuse-t/bin/go-nfsv4-1.2.9`. A static link does not remove this
  need.
- The server mounts with `mount -o port=N,mountport=N,vers=4,nonegnamecache,noacc -t nfs fuse-t:/mnt <dir>`.
  This used no privileges and showed no macOS dialog on this Mac. **(observed)**
- Logs: `~/Library/Logs/fuse-t/fuse-t.log` and `fuse-t.err`.
- `go-nfsv4` is signed by Developer ID team 6DY7Z4SVDZ with the hardened runtime, as is
  `libfuse-t.dylib`.
- Uninstall: `sudo "/Library/Application Support/fuse-t/uninstall.sh"`.

## Not verified
- Two live FUSE-T mounts at once (second server takes 52101). Needs the stale mounts gone.
- That a plain `unmount(2)` as the mounting user works on a live FUSE-T mount.
- That `-o attrcache-timeout=1` really yields `actimeo=1` (`nfsstat -m`). `test/test.sh`
  checks this on the first live run.
- `rwsize` and `noappledouble` as `-o` options through `fuse_mount`.
