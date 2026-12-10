# macFUSE 5.5.0 with the FSKit backend: findings for `caracol_tabfs`

Written 2026-12-07 by `tabfs-helper`, Part 1: **nothing was mounted, no helper was started**.
Sources: the installed files under `/Library/Filesystems/macfuse.fs`, `strings`/`otool`/`plutil`
on them, `pluginkit` (read only), the macFUSE GitHub releases and issues (API), and the
[FUSE Backends wiki page](https://github.com/macfuse/macfuse/wiki/FUSE-Backends).
Marks: **(installed)** seen on this Mac; **(docs)** macFUSE documentation or release notes;
**(issue N)** a report in [macfuse/macfuse](https://github.com/macfuse/macfuse/issues), not
confirmed by me; **(inferred)** my reasoning; **(untested)** nobody has shown it on macOS 15.7.1.

## 1. Verdict in four lines

1. **On this Mac (macOS 15.7.1) the FSKit backend is only half there.** The module that mounts a
   normal (non-"local") volume needs macOS 26: `io.macfuse.app.fsmodule.macfuse` has
   `LSMinimumSystemVersion 26.0` **(installed)**. On macOS 15.4 to 25 only the module
   `macfuse-local` can mount, with `-o local` **(installed, docs: 5.1.0 notes)**.
2. **`macfuse-local` mounts a virtual disk, not a plain folder volume.** Its Info.plist says
   `FSSupportsBlockResources 1`, `FSSupportsGenericURLResources 0`, media type "macFUSE Local GPT"
   **(installed)**; a reported mount line reads `/dev/disk4s1 on /Volumes/fusebig (macfuse, local,
   ...)` and `diskutil info` says "File System: None" for it **(issue 1241, issue 1242)**.
   So FSKit-local still attaches a block device (inferred: a disk image). I do not know what that
   does at kernel level on this Mac, which had two resets during mounts. **(untested)**
3. **The FSKit caches cannot be invalidated.** `entry_timeout` is ignored; `attr_timeout` works
   since 5.4.0, but FSKit has its own cache and no way to learn about changes made outside
   **(issue 1207, Apple forum thread 832647)**. A browser that changes a title behind the mount
   (defect D3) can show stale data for seconds to minutes. D3 fixes on our side help only
   partly. **(untested on 15.7.1)**
4. **Good news for the dead-mount worry:** with the FSKit backend a dead daemon is a clean case.
   New requests fail with ENXIO and a plain `umount` as the user removes the volume
   **(issue 1228, 5.5.0)**. There is no loopback NFS server and no `umount -f` that needs root.
   One hole is left in 5.5.0: if the daemon dies with a request pending, `umount` waits for
   `daemon_timeout` and then fails with EBUSY; a second `umount` works. Fixed in 5.6.0 (not
   released yet, per the maintainer in issue 1228). Our helper answers all pending requests with
   EIO before it unmounts, so only SIGKILL can hit this.

**Recommendation:** do not make macFUSE the default. The build mode exists (`BACKEND=macfuse`),
the smoke test is written, and it should run once on the lead's word. But read the "Risks"
list before you spend the one run. If the owner wants a robust path on macOS 15, the choices are
(a) the macFUSE **kernel** backend (needs a kernel extension: the owner said no), (b) FSKit on
macOS 26+ (needs an OS upgrade), (c) no mount at all: serve the same tree through a command-line
tool or the browser's own pages.

## 2. How a FUSE 2 high-level program picks the FSKit backend

- **A mount option, nothing else.** `-o backend=fskit` (docs: "By default, macFUSE uses the VFS
  API ... When specifying the mount-time option `-o backend=fskit`, macFUSE will use FSKit").
  The string `backend=%s` and the value `fskit` are in `/usr/local/lib/libfuse.2.dylib`
  **(installed)**. I found no environment variable and no other entry point. The only env names
  in the library are `FUSE_NO_MOUNT`, `FUSE_THREAD_STACK` and the private `_FUSE_*` ones.
- On macOS 15 add `-o local` (docs, 5.1.0). The helper passes `-obackend=fskit -olocal`
  when built with `BACKEND=macfuse`. Option `-o volname=NAME` names the volume.
- **Same API as before.** `fuse_mount` / `fuse_new` / `fuse_loop_mt` / `fuse_unmount` with
  `FUSE_USE_VERSION 26` compile and link against macFUSE's headers and `libfuse.2.dylib`
  (`make BACKEND=macfuse`: no warnings, `otool -L` shows `/usr/local/lib/libfuse.2.dylib` only).
  Since 5.3.3 the library defers the real macOS mount until the first session use, and does not
  fork **(docs)**; our helper never forks, and `no_detach` is irrelevant.
- The mount runs through `MFMount.framework` and the privileged LaunchDaemon
  `io.macfuse.app.launchservice.daemon` (mach service `io.macfuse.mount`). That daemon is
  already installed here **(installed: /Library/PrivilegedHelperTools, plist dated 2026-12-07
  09:53; launchctl: loaded, not running, starts on demand)**. So the "Install Helper Tool" step
  is already done.

## 3. What the owner must enable (state read without mounting)

- **Now:** the macFUSE FSKit modules are **not registered with PluginKit**:
  `pluginkit -m -A -D -i io.macfuse.app.fsmodule.macfuse` and `...macfuse-local` print "(no
  matches)"; `pluginkit -m -v -p com.apple.fskit.fsmodule` lists only Apple's `msdos` and `exfat`
  **(installed)**. So nothing macFUSE is visible in System Settings yet.
- **No kernel extension is loaded** (`kextstat` shows no fuse; `systemextensionsctl list`: 0).
- Registration happens automatically before the first mount, or by hand with
  `/Library/Filesystems/macfuse.fs/Contents/Resources/macfuse.app/Contents/MacOS/macfuse install --components file-system-extensions`
  (docs, 5.1.2/5.2.0; `macfuse install --help` shows `--components` and `--force`).
  I did **not** run it: it changes PluginKit state. Ask the lead.
- **Then the owner turns the module on once.** Click path as reported for macOS 26/27 (issues
  1194, 1232; the macOS 15 layout is **not verified**, I cannot see it before the modules exist):
  System Settings, General, **Login Items & Extensions**, scroll to **Extensions**, open the (i)
  next to **File System Extensions** (this is the "By Category" view), switch on **macFUSE
  (local)** (the one macOS 15 needs) and also **macFUSE**. Issue 1194 says the "By Application"
  view can ignore clicks (macOS bug); use "By Category".
- **Known trouble with that switch:** after repeated mounts the extension can show as "not
  enabled" until it is switched on again (issue 1232, macOS 27); and the module can fail with
  "File system named macfuse not found" intermittently (issue 1132, macOS 26.1).
- **macOS 15.7.8 bug:** `/sbin/mount` is refused by `fskitd` (MountError Code=4) on 15.7.8;
  "worked in earlier macOS 15 releases"; a macOS bug, no fix on the macFUSE side (issue 1242).
  This Mac runs 15.7.1 (24G231), which should be before it. **(untested)**

## 4. What FSKit supports of what we use

| We need | FSKit backend 5.5.0 | Source |
|---|---|---|
| create | `FUSE_CREATE`; falls back to `FUSE_MKNOD` if the server has no create (5.4.0). We have both. | docs |
| flush / close | `FUSE_FLUSH` is sent on close (5.5.0). Errors from flush cannot reach `close(2)` on macOS 27; on 15 unknown. | docs |
| fsync | **No per-file fsync callback in FSKit.** Our `.fsync` is never called; only the flush at close. | docs |
| release | handles are released on close/reclaim (5.4.0 cleanup of handles). | docs |
| write / truncate | yes (setattr). A small-write zero-fill bug was fixed in 5.4.0. | docs |
| `direct_io` | **unknown.** "Most mount options previously handled by the kernel are not implemented yet." The helper still sets `fi->direct_io`. | docs |
| `attr_timeout` | honoured since 5.4.0, but FSKit keeps a second cache that has no deadline. | docs, issue 1207 |
| `entry_timeout` | **ignored** (FSKit and kernel backends). | issue 1207 |
| mtime / ctime | forwarded in getattr; FSKit caches the item attributes. D3 below. | docs |
| readdir order | macFUSE expects stable, sorted listings when several readers list at once; unstable ones hide entries in Finder. The router now sorts (protocol 4.3). A listing that restarts after an interrupted enumeration can stay cut (issue 1241, open). | issue 1131, 1241 |
| readdir offset | libfuse 2 calls our `readdir` once at offset 0 and slices the buffer; mode 1 (filler offset 0) is the documented mode. | docs |
| reads | an empty `FUSE_READ` reply (a read past the end) is turned into **EIO** since 5.5.0 (crash workaround). A file that shrinks while open, or a stale `st_size`, can give read errors. | docs 5.5.0, issue 1188 |
| read order | a sequential reader's READs can arrive out of order, up to 13 in flight (we read by offset, so fine). | issue 1215 |
| read-only mount | `-o ro` works on macOS 26.4+ only (before: mounted read-write). | docs, issue 1208 |
| `daemon_timeout` | supported (5.5.0); default 60 s; the helper uses 15 s. | docs |
| unmount by the mounting user | `umount` as the user works (issue 1228, with the kernel-less FSKit backend). `diskutil unmount` is refused for local mounts (StorageKit 119); Finder eject works (issue 1242). Our helper calls `unmount(2)` without force. **(untested)** | issues |
| daemon dies | new requests fail with ENXIO; `umount` removes the volume. Pending request: `umount` waits `daemon_timeout`, then EBUSY (fixed in 5.6.0). No stale NFS state. | issue 1228 |
| other | an fskitd mach-port leak per file read, kept after unmount (issue 1220, open). | issue |

## 5. D3: mtime and ctime (done, both backends)

Code: `change_time.h` (unit test `make unit`, 15 checks) and `tabfs_getattr`.

- **Helper side:** every write, truncate, create, mknod, unlink, mkdir, and the close of a
  writable file gives that path and its parent directory a new time, strictly larger than any
  before. Times of `atime`, `mtime`, `ctime` are equal. Untouched paths show the mount time.
  A table of 64 paths; when full, the floor for all paths rises (more cache misses, no stale
  hit).
- **Browser side (needs `tabfs`):** an **optional** key in the `getattr` response,
  `st_mtime_ms` (integer, ms since the epoch, at most 2^53-1). The helper shows
  `max(helper change time, st_mtime_ms, mount time)`. For anything that can change behind the
  mount (titles, urls, text, screenshots, directory listings of tabs) the browser should send
  the **current time in ms** (or the time of the last known change; "now" is simpler and
  safest). A missing key means "no browser-side change": that is today's behaviour.
- `test/test.sh` has three new cases (needs a mount window): mtime changes after a write,
  mtime follows `st_mtime_ms` (`/clock.txt` in the fake peer), ctime changes after a write.
- FUSE-T: with `actimeo=1` and a new mtime, the NFS client drops its data cache at the next
  revalidation. **(untested live: needs a window)**
- FSKit: the same times are the only signal we can give. FSKit's own cache may still serve old
  data for longer (section 1, point 3).

## 6. Build, bundling, signing, licence

- **Build:** `make BACKEND=macfuse OUT=caracol_tabfs_macfuse` (dynamic only; `STATIC=1` stops
  with an error because macFUSE has no static libfuse 2). `make check-link BACKEND=macfuse
  OUT=caracol_tabfs_macfuse` fails on a wrong library. The default stays `BACKEND=fuse-t`:
  FSKit does not look workable enough on macOS 15.7.1 to change it.
  The source is one file; the backend differences are two small `#if` blocks (the mount
  options) and the header search path in the Makefile.
- **The library lives outside the app and cannot move into it.** `libfuse.2.dylib` has the install
  name `/usr/local/lib/libfuse.2.dylib` and depends on `MFMount.framework` in
  `/Library/Filesystems/macfuse.fs` **(installed, otool -L)**. macFUSE must be installed on the
  Mac. `TabFsService` should test that `/usr/local/lib/libfuse.2.dylib` exists before it launches
  the helper (without it, dyld kills the helper at start with no message). Both helper builds
  can be installed side by side; the Makefile never mixes headers and library.
- **Signing:** `libfuse.2.dylib` is signed by Developer ID **3T5GSNBU6W (Benjamin Fleischer)**,
  without the hardened-runtime flag **(installed, codesign)**. A helper signed with the hardened
  runtime has library validation on: it refuses a library from another team. Either sign the
  helper **without** `runtime`, or with the entitlement
  `com.apple.security.cs.disable-library-validation` (on the helper only, not on the browser).
  The same holds for the FUSE-T dylib (team 6DY7Z4SVDZ); static linking was the answer there,
  which macFUSE does not offer. Unverified: whether the macFUSE LaunchDaemon checks the caller's
  signature when it mounts (an ad-hoc `make` binary is what the smoke test uses).
- **Licence (installed License.rtf):** BSD-style, with clause 4: **"Redistributions in binary
  form, bundled with commercial software, are not allowed without specific prior written
  permission. This includes the automated download or installation ... in the context of
  commercial software."** So Caracol must not ship or auto-install macFUSE if it is commercial
  software; the owner installs macFUSE separately (as now). `libfuse` is LGPL and
  `MFMount.framework` is LGPL; dynamic linking from our GPL-3 helper is fine. For a private
  build the owner uses himself, nothing is redistributed.

## 7. Risks to weigh before the one smoke run (Part 2)

1. It attaches a virtual block device on macOS 15 (section 1, point 2). Two resets happened
   with FUSE-T mounts; this is a different stack but it is also kernel-adjacent. Run only with
   nothing else open, as the lead said.
2. The first mount may open a system dialog and needs the module switched on first.
3. The smoke script stops at the first failure and **does not clean up** (killing a helper
   while the mount is busy is what makes dead mounts).
4. Even if the smoke test passes, FSKit's cache behaviour for browser-side changes is the open
   question; the smoke test does not test it.

## 8. Smoke test (prepared, not run)

`test/smoke_macfuse.sh` (needs `CARACOL_SMOKE_GO=1`; refuses otherwise). One mount against
`fake_peer.py`; steps: preflight (OS, libraries, no kext, link check), mount, `ls`, `cat`,
`stat`, one write and read back, close stdin, wait for exit 0 and for the mount to go. Every
step has a 15 s alarm and a journal line, written with `F_FULLFSYNC` **before** the step runs, in
`~/caracol-smoke/journal.log` (outside the temp folders, new folder, no wildcards over other
tests). At the first failure or timeout it stops, touches nothing and prints the helper pid
and the one command to end it (`kill -USR1 <peer pid>`).
