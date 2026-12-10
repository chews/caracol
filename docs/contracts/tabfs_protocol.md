# TabFS wire protocol (contract)

Owner: `fs-lead` (was `fp-browser`, `tabfs`). Status: **published 2026-12-07, v3** (v2: op `flush`, `create` mapping; v2.1: optional `st_mtime_ms`; v3: ops `hello` and `changes`, `st_mtime_ms` is a change stamp, §9; v3 XPC, 2026-12-07 late: the File Provider transport is Apple XPC instead of a Unix socket, §9.1, ops unchanged). Changes go through `lead`.

This is the protocol between a client and the browser side `TabFsService` (C++, in
`chrome/browser/caracol/tabfs/`). Clients: the FUSE mount helpers
`caracol_tabfs` / `caracol_tabfs_macfuse` (C, in `helpers/tabfs/`, over pipes, §1) and
**[v3]** the File Provider extension `CaracolFileProvider.appex` (Objective-C++, built by GN from
`chrome/browser/caracol/tabfs/file_provider/`, over XPC, §9.1). "Helper" below means any client. It is the protocol of upstream
`TabFS/fs/tabfs.c` (osnr/TabFS `cdf0f2e`), with the gaps of upstream closed. Items marked
**[new]** are not in upstream; everything else is upstream behaviour, written down.

## 1. Processes and pipes

```
TabFsService (browser, UI thread + one blocking pipe sequence)
   │  helper stdin  ◀── responses        (browser → helper)
   │  helper stdout ──▶ requests          (helper → browser)
   │  helper stderr ──▶ log lines, UTF-8 text, never parsed
caracol_tabfs <mount-point>      (FUSE-T, one thread per FUSE request)
```

- The browser starts the helper through `HelperSupervisor` with argv
  `caracol_tabfs <absolute-mount-point>` **[new]** (upstream used `$TABFS_MOUNT_DIR` and `mnt`).
  The helper creates the mount directory if it is missing (mode 0700), with `mkdir(2)`, never
  with `system()`.
- The helper writes **nothing but frames** on stdout. Logs go to stderr (upstream wrote
  `log.txt` in the working directory; the helper does not).
- **Life cycle [new]:**

| Event | Helper does |
|---|---|
| stdin reaches EOF or a read error | unmount (retry while busy), then exit 0 |
| SIGTERM, SIGINT, SIGHUP | unmount (retry while busy), then exit 0 |
| mount point already mounted at start | message on stderr, exit 3 |
| mount fails | message on stderr, exit 3 |
| bad arguments | usage on stderr, exit 2 |
| an inbound frame breaks the rules in §2 | message on stderr, unmount, exit 4 |

  The helper never kills other processes and never force-unmounts (upstream ran
  `pgrep tabfs | xargs kill -9` and `diskutil umount force`). It never exits while its mount
  is still listed by `getfsstat`: on stdin EOF or a stop signal it answers every request with
  `EIO` and retries a plain `unmount(2)` every second until the mount is gone (a shell whose
  folder is inside the mount keeps it busy). If the mount point is already a mount at start
  (a dead mount from a crash), the helper exits 3 and touches nothing. Only root can remove a
  dead FUSE-T mount (`sudo umount -f`); `TabFsService` shows that command on
  `chrome://caracol`. The supervisor never SIGKILLs this helper (`kill_after_grace = false`).

## 2. Framing

Each message, both directions, is one frame:

```
┌──────────────────────────┬──────────────────────────────┐
│ length: uint32, 4 bytes, │ JSON object, UTF-8,          │
│ host byte order (little  │ exactly `length` bytes,      │
│ endian on arm64)         │ no terminator                │
└──────────────────────────┴──────────────────────────────┘
```

- This is the Chrome native-messaging framing. Host byte order is little endian on every Mac
  Caracol runs on; both sides may hard-code little endian.
- **Cap: `kMaxMessageSize` = 1,048,576 bytes (1 MiB) for the JSON part, in both directions.**
  Upstream checked it only for requests. **[new]** The browser never sends a larger frame; the
  helper treats a larger length as a broken peer (exit 4). The browser treats a larger request
  length the same way (it stops the helper and lets the supervisor restart it).
- A frame of length 0, or one that is not a JSON object, is a broken peer.
- Every message is a single JSON object. Unknown keys are ignored by both sides.

## 3. Requests and responses

- Every request has `id` (uint32) and `op` (string). The helper picks `id`; it is unique
  among the requests that are in flight. **[new]** The helper uses an atomic counter
  (upstream used the truncated `pthread_self()`, which can collide). `id` 0 is reserved for
  notices (§6).
- The browser sends **exactly one response per request**, with the same `id`, in any order.
  Requests run concurrently: one FUSE thread waits per request.
- A response may echo `op`. The helper ignores it.
- **Error:** a response with key `error` (a positive integer, a Darwin errno, §5) is a failure;
  the helper returns `-error` to FUSE and ignores the other keys. `error: 0` is not allowed;
  on success the key is absent.
- **Success:** the keys listed for the op. A missing key is `EIO` in the helper.
- **Deadline [changed]:** the browser answers every request within its deadline, with
  `error: 60` (ETIMEDOUT) if the work is not done. Default 5 s; a route may set up to 15 s
  (screenshots, page script). A late result is dropped. Upstream used 1 s and the Linux
  number 110, which is wrong on macOS.
- **Integers:** JSON numbers without fraction or exponent. `offset` and `size` may reach
  2^53 − 1; `fh` is in [0, 2^31 − 1] (so it fits in `base::Value` int); `st_size` is in
  [0, 2^31 − 1] (upstream scans it with `%d`).
- **Strings** (`path`, entry names): JSON strings, UTF-8, with standard JSON escapes. The helper
  sends paths escaped (`%Q`). **[new]** The helper unescapes readdir entry names (upstream
  copied the raw JSON text). The browser still emits only names that need no escape (§4.3).
- **`buf`:** binary data as standard base64 (RFC 4648 §4, alphabet `A–Z a–z 0–9 + /`, with
  `=` padding, no line breaks). Empty data is `""`. The decoded bytes are the file bytes;
  there is no text encoding step.

## 4. Operations

`path` is always absolute, starts with `/`, has no trailing `/` except for the root `/`, and
has no `.` or `..` segments. `flags` is the `open(2)` flags word on Darwin (`O_ACCMODE` = 3,
`O_WRONLY` = 1, `O_RDWR` = 2, `O_APPEND` = 8, `O_CREAT` = 0x200, `O_TRUNC` = 0x400).

| op | Request keys (besides `id`, `op`) | Success response keys | FUSE call |
|---|---|---|---|
| `getattr` | `path` | `st_mode`, `st_nlink`, `st_size`, optional `st_mtime_ms` (v2.1) | `getattr` |
| `readlink` | `path` | `buf` (base64 of the link target) | `readlink` |
| `open` | `path`, `flags` | `fh` | `open` |
| `read` | `path`, `fh`, `offset`, `size`, `flags` | `buf` (base64, at most `size` bytes) | `read` |
| `write` | `path`, `fh`, `offset`, `buf`, `flags` | `size` (bytes accepted) | `write` |
| `release` | `path`, `fh` | (none) | `release` |
| `opendir` | `path`, `flags` | `fh` | `opendir` |
| `readdir` | `path`, `offset` (always 0) | `entries` (array of strings) | `readdir` |
| `releasedir` | `path`, `fh` | (none) | `releasedir` |
| `truncate` | `path`, `size` | (none) | `truncate` (also `ftruncate`) |
| `unlink` | `path` | (none) | `unlink` |
| `mkdir` | `path`, `mode` | (none) | `mkdir` |
| `mknod` | `path`, `mode` | (none) | `mknod`; the helper's `create` sends `mknod` then `open` (FUSE-T has no kernel fallback) |
| `hello` **[v3]** | `proto` | `proto`, `epoch`, `anchor` | none (§9.2) |
| `changes` **[v3]** | `since` | `anchor`, `containers`, `reset` | none (§9.3) |
| `flush` **[new, v2]** | `path`, `fh` | (none) | `flush` (each close) and `fsync`. The browser commits a written `commit_on_release` handle here and again at `release` only if written since. The helper treats `ENOSYS` (an older browser) as success. |

Examples (the frame length prefix is not shown):

```json
→ {"id": 7, "op": "getattr", "path": "/tabs/by-id/12/title.txt"}
← {"id": 7, "op": "getattr", "st_mode": 33060, "st_nlink": 1, "st_size": 14}
→ {"id": 8, "op": "open", "path": "/tabs/by-id/12/title.txt", "flags": 0}
← {"id": 8, "fh": 3}
→ {"id": 9, "op": "read", "path": "/tabs/by-id/12/title.txt", "size": 4096, "offset": 0, "fh": 3, "flags": 0}
← {"id": 9, "buf": "RXhhbXBsZSBEb21haW4K"}
→ {"id": 10, "op": "readdir", "path": "/nope", "offset": 0}
← {"id": 10, "error": 2}
```

### 4.1 getattr

- `st_mode` is the full mode: type bits and permission bits. Types used: `S_IFDIR` 0040000,
  `S_IFREG` 0100000, `S_IFLNK` 0120000.
- **[new]** The helper scans each value into an `int` and then assigns it to `struct stat`
  (upstream wrote `%d` straight into the 16-bit `st_mode` and `st_nlink` fields of Darwin's
  `struct stat`, which overwrites the next field).
- **`st_size` must be exact for regular files.** FUSE-T serves the mount over NFS; the NFS
  client may stop reading at `st_size` and caches sizes. Upstream's "100" and "10 MB"
  placeholders are not allowed. For a symlink, `st_size` is the byte length of the target.
- **[v3] `st_mtime_ms` is a change stamp** (§9.4). The browser sends it on every getattr answer;
  it no longer moves on every call. The v2.1 text below is history.
- **[v2.1] Optional `st_mtime_ms`** (integer, ms since the Unix epoch, ≤ 2^53 − 1). The v2.1
  browser sent the current time on every getattr answer (files, directories, links): all content is
  generated, and the macOS NFS client drops its cached pages only when the mtime changes
  (without it, a read after a write returned the writer's own bytes padded with NUL: defect D3).
  The helper reports atime/mtime/ctime = max(mount time, its own last change of the path,
  `st_mtime_ms`). Missing key = the helper's own times only (older browsers).
- The helper sets `st_uid`/`st_gid` to its own uid/gid.
- The macOS NFS client caches attributes. The helper mounts with `-o attrcache-timeout=1`
  (gives `actimeo=1`; it only works without `-onoattrcache`), so a size can be up to about 1 s
  old.

### 4.2 open, read, write, release (files)

- `open` returns a handle `fh`. For content files (§ router contract) the browser computes the
  whole file once at `open` and serves every `read` of that handle from that copy until
  `release`, as upstream `makeRouteWithContents` does.
- `read` returns at most `size` bytes starting at `offset`. Fewer bytes means end of file.
- **Large files and the 1 MiB cap.** base64 makes data 4/3 larger, so one response can carry
  at most about 786 KB of data. **The helper never asks for more than `kMaxIoChunk` =
  524,288 bytes (512 KiB) in one `read` or sends more than that in one `write`.** When FUSE
  asks for more, the helper splits it into several requests at increasing offsets and joins
  the results; it stops at the first short read. (Measured 2026-12-07: the macOS NFS client
  under FUSE-T reads and writes in 32 KiB pieces, so the split does not happen today; it stays
  as a guard. Writes larger than 32 KiB therefore arrive as several `write` requests: a route
  that must see the whole content uses `commit_on_release`.) The browser rejects a `read` with
  `size` > 524,288 with `EINVAL` and a frame over the cap is never built. So a 10 MB
  screenshot is served as 20 reads of 512 KiB from the copy cached at `open`.
- `write` carries the bytes at `offset`; the response `size` is the number of bytes accepted
  (all of them, or an error).
- `release` frees the handle. The kernel ignores its result; the browser always answers with
  success, also for an unknown handle.

### 4.3 opendir, readdir, releasedir (directories)

- `readdir` returns every entry in one response, `"."` and `".."` first, **then the names
  sorted bytewise, without duplicates**. FUSE-T's NFS server calls readdir once per NFS page
  and skips entries by position, so the order must be the same on every call. `offset` is
  always 0.
- Entry names are non-empty, at most 255 bytes of UTF-8, and never contain `/` or NUL. The
  browser sanitises names (upstream `sanitize()`: `/ ? < > \ : * | "` and space and control
  characters become `_`, names are cut to 200 characters), so they need no JSON escape.
- The response must stay under 1 MiB. A directory that would exceed it is cut and the cut is
  logged; at about 220 bytes a name this allows several thousand entries.

### 4.4 truncate, unlink, mkdir, mknod

- `truncate` sets the file to `size` bytes. Shell `>` sends `truncate(0)` before `open`.
- `mknod` creates a regular file (only in writable directories: `evals/`, `watches/`).
- `mkdir` is accepted by no current route; the browser answers `EPERM`. It stays in the
  protocol for later routes.

### 4.5 Operations the helper answers itself [new]

The helper answers these FUSE calls without a request, so tools such as `touch` work:
`utimens` and `chmod` succeed and do nothing; `chown`, `rename`, `rmdir`, `symlink`, `link`,
`setxattr`, `getxattr`, `listxattr`, `removexattr` return `ENOTSUP` (45) where FUSE-T asks for
them. AppleDouble paths (last segment starting with `._`) are answered by the browser with
`ENOTSUP`, as upstream does.

## 5. Error numbers (Darwin values)

| Name | Value | Used for |
|---|---|---|
| EPERM | 1 | the route forbids the op (e.g. writing a watch file) |
| ENOENT | 2 | no route matches, or the tab/window/item does not exist |
| ESRCH | 3 | (reserved) |
| EIO | 5 | a handler failed; the browser side threw |
| EBADF | 9 | (not used: unknown `fh` is EIO) |
| EACCES | 13 | the permission level does not allow the op (script switch off) |
| EEXIST | 17 | mknod of an existing name |
| ENOTDIR | 20 | readdir on a file |
| EISDIR | 21 | open/read on a directory |
| EINVAL | 22 | bad request field (e.g. `size` > 512 KiB, bad UTF-8 where text is needed) |
| EFBIG | 27 | content larger than the route's cap |
| EROFS | 30 | any write op while the mode is read-only |
| EMSGSIZE | 40 | a frame would exceed 1 MiB |
| ENOTSUP | 45 | AppleDouble `._*`, an op the route does not have |
| ETIMEDOUT | 60 | deadline passed (§3) |
| ENOSYS | 78 | op name unknown to the browser |

## 6. Notices [new]

A message with `id` 0 is a one-way notice; it gets no response.

| Direction | Notice | Meaning |
|---|---|---|
| helper → browser | `{"id": 0, "op": "mounted", "path": "<mount point>"}` | Sent once from FUSE `init`: the mount is live. The browser shows "mounted" on `chrome://caracol`. |

The browser must not depend on the notice for correctness (it only drives status UI). The
browser sends no notices. **[v3]** XPC carries no notices (§9.1); change delivery
is pull-only (`changes`, §9.3), woken by the system's working-set signal.

## 7. Threading notes for implementers

- Helper: one reader thread reads stdin and wakes the waiting FUSE thread by `id`; all stdout
  writes hold one mutex (upstream design, kept). On stdin EOF the reader starts the unmount;
  FUSE threads still waiting get `EIO`.
- Browser: one `base::SequencedTaskRunner` with `MayBlock` owns both pipe ends and the codec.
  Decoded requests go to the UI thread; responses come back to the pipe sequence. The UI thread
  never blocks on the helper.

## 8. Reference

- Upstream source: `TabFS/fs/tabfs.c` (protocol), `TabFS/extension/background.js` (routes,
  `onMessage` dispatch at lines 1096–1137).
- JSON library in the helper: `TabFS/fs/vendor/frozen.{c,h}` (Apache-2.0); `%V` is the base64
  conversion.
- Licence: the helper is a derivative of GPL-3 `tabfs.c`; keep the GPL-3 notice.

## 9. Version 3 [v3, 2026-12-07]

v3 adds a second transport and two operations. **The messages of §3 to §8 stay the same** for
both transports: the 1 MiB cap, ids, one response per request, deadlines, the errno table,
base64, the path rules, every v2 operation and its keys. Only the FUSE pipes use the length
prefix of §2; XPC carries one JSON object per message (§9.1). A v2.1 helper works with a v3
browser unchanged (it never sends `hello` or `changes`; it only sees more stable `st_mtime_ms`
values, §9.4).

### 9.1 XPC transport (File Provider backend) [v3 XPC]

The socket transport of the first v3 (`<group container>/t/<id8>.s`, peer audit token) is
removed. The shared declarations are in
`chrome/browser/caracol/tabfs/tabfs_xpc_protocol.h` (Objective-C++, Foundation and
`chrome_version.h` only); both GN targets include it.

```
TabFsService ─ TabFsXpcHost (browser)                       CaracolFileProvider.appex (one instance per domain)
  1. addDomain OK                                             supportedServiceSourcesForItemIdentifier:
  2. NSFileProviderManager getServiceWithName:                  → source "<BUNDLE_ID>.tabfs.v1",
     "<BUNDLE_ID>.tabfs.v1" itemIdentifier:       restricted, endpoint of an anonymous NSXPCListener
     root → getFileProviderConnectionWithCompletionHandler:
  3. setCodeSigningRequirement(appex), export CaracolTabFsHost,  listener:shouldAcceptNewConnection:
     remote CaracolTabFsExtension, resume, ping: ───────────▶     setCodeSigningRequirement(browser), export
                                                                  CaracolTabFsExtension, remote CaracolTabFsHost
  4. ◀── ping reply: connected; signal the working set
  5. ◀────────────── hello:, request:reply: (every op) ──────── remoteObjectProxyWithErrorHandler:
```

| Item | Value |
|---|---|
| Service | `NSFileProviderServiceSource` named `<BUNDLE_ID>.tabfs.v1` (`kCaracolTabFsServiceName`), `isRestricted = YES` (only a process that manages the domain, our browser, gets it). An incompatible change gets a new name. |
| Who opens | The browser, after `addDomain` succeeds: `getServiceWithName:itemIdentifier:` on `NSFileProviderRootContainerItemIdentifier` (macOS 13, our deployment target), then `getFileProviderConnectionWithCompletionHandler:`. This launches the extension if it is not running. No endpoint is passed by us and no socket or file exists. |
| Who calls | The browser **exports** `CaracolTabFsHost`; the extension calls it. The extension exports `CaracolTabFsExtension` with only `ping:`: XPC opens a connection at its first message, so the browser sends `ping:` right after `resume` (the extension sees no connection before it). |
| Security | `-[NSXPCConnection setCodeSigningRequirement:]` on both ends before `resume`. The browser requires `anchor apple generic and certificate leaf[subject.OU] = "<MAC_TEAM_ID>" and identifier "<MAC_BUNDLE_ID>.FileProvider"`; the extension requires the same with `identifier "<MAC_BUNDLE_ID>"`. Both from `chrome_version.h`. Unsigned or ad-hoc build (empty team id, or error `NSXPCConnectionCodeSigningRequirementFailure` 4102): no connection; the status shows "File Provider needs a signed build". |
| `request:reply:` | `request` = one request JSON object of §3/§4/§9 as UTF-8, **without** the length prefix, with `id` and `op` (the extension counts ids; the browser echoes them). `reply` = the response object in the same form. At most 1 MiB each way (`kCaracolTabFsMaxJsonBytes`). The browser calls each reply block **exactly once**: a request that does not decode gets an `error` reply (`EINVAL`, or `EMSGSIZE` over the cap), and a request still running when the connection or the service stops gets `error: 5` (EIO) or is dropped with the connection. |
| `hello:` | Op `hello` of §9.2 without arguments: reply `@{@"proto": @3, @"epoch": <NSString>, @"anchor": <NSString>}`. The extension calls it first on each new connection. The `hello` op through `request:reply:` stays valid. |
| `ping:` | Reply = connected: both requirement checks passed and the extension instance holds this connection. The browser then resets its back-off; after the first ping of a domain start it calls `reimportItemsBelowItemWithIdentifier:` on the root (this clears fileproviderd's throttling of items that failed before the connection), and then signals the working set (the extension may have answered `serverUnreachable` before). |
| Connections | One connection for each domain (regular profile); none for off-the-record profiles. The extension keeps its listener, the connection and the listing cache for each domain for the life of its process, not of one extension instance: fileproviderd replaces an idle instance after about 5 s in the same process. The newest accepted connection wins and the older one is invalidated. |
| Reconnect | On interruption or invalidation the browser invalidates the connection (interrupted is treated as invalid: the anonymous listener died with the process), releases that connection's handles, and opens a new one after a back-off of 1, 2, 4, 8, 16, 30, 30 … s, reset to 1 s by a `ping` reply. It stops trying when the backend stops. |
| Handles | The browser tracks the open handles of each connection (`tabfs_connection_handles.{h,cc}`: any successful reply with `fh > 0`; a `release` request gives it up at request time). On invalidation it frees them with `Router::ReleaseHandle` (no commit). A late reply for a connection that is gone frees its handle at once. |
| No connection | A call waits up to 15 s for the browser's connection, then fails with `NSFileProviderErrorServerUnreachable` (the system backs off and retries; its back-off grows to an hour, so early failures must be rare). The root item is static (a `0555` directory) and never asks the browser: fileproviderd asks for it at domain start, before the browser connects. A request whose connection breaks gets the proxy's error handler → `serverUnreachable`. |
| Timeout | The extension fails a request after 20 s without a reply (`kCaracolTabFsRequestTimeoutSeconds`, more than the 15 s route deadline) as retryable. |
| Threading | XPC calls exported methods and handlers on its own queues. The browser posts each to the UI thread (`base::BindPostTask`, a `WeakPtr` and the connection id, never a raw `this`); the reply block may run on any thread. |
| Notices | None in either direction. The `mounted` notice (§6) is FUSE-only. |
| Domain life cycle | **No folder while the browser does not run.** The browser removes the domain when the backend stops: mode off, another backend, and browser quit (`Shutdown` removes it and waits at most 2 s; the folder is gone within about 0.2 s). Every start removes any old domain with its id first, then adds it again, so a start never shows tabs of an earlier session. macOS keeps the user's "switched on" setting for the extension, so a removed and re-added domain comes up enabled. Measured on macOS 15.7 with the mock harness (`harness/fileprovider/RESULTS.md`): after a start the current tabs list in 0.5-0.9 s and `url.txt`/`title.txt` read in 1.0-1.6 s (limit: 2 s). |
| Browser gone (crash) | The extension treats a connection that is lost or never made for 2 s as "browser gone" and removes its own domain (`removeDomain:` works from the sandboxed extension), so a crash or SIGKILL leaves no folder within about 2 s (limit 5 s). It is held by `xpc_transaction` only while connected; the system may end an idle extension process (about every 15-28 s), and the new process arms the same 2 s timer. A domain that a new start added meanwhile is not removed: the domain `userInfo` carries an `incarnation` (macOS 15 and later; older systems empty the folder through the working set instead). If the extension process is dead at the crash, the folder stays until the next start, which removes it first. |
| Anchor expiry | There is no re-import. Re-importing the root made fileproviderd create duplicate folders (`tabs 2`). The extension keeps its listing cache in the app group container (`listing-<domain id>.bin`, macOS 15, tied to the domain's incarnation). On a new epoch it lists the cached folders again and reports the difference itself. It expires the anchor only when it knows no listing. The file holds page titles, so it is deleted whenever the domain is removed (quit, mode off, crash, stale at the next start). |
| Folder name | The display name is `TabFS (<profile folder name>)`; the folder is `<App>-<display name>`. fileproviderd refuses two domains with one name (`addDomain` error "a file with the same name already exists", NSCocoaErrorDomain 516), so when another domain has the name, the last 4 characters of the domain id are appended, e.g. `<App>-TabFS(Default)s9b` in the harness: two profiles called "Default" get two folders. |
| Switched off | If the user has switched the provider off in System Settings > General > Login Items & Extensions > File Providers, the status page shows `File Provider "<name>" is switched off. Switch it on in System Settings > General > Login Items & Extensions > File Providers.` (checked at the start, then every 3 s). Quit does not wait for it. |

### 9.2 `hello`

```json
→ {"id": 1, "op": "hello", "proto": 3}
← {"id": 1, "proto": 3, "epoch": "9817263544120034471", "anchor": "9817263544120034471:42"}
```

- Request: `proto` (integer) = the newest version the client speaks. Missing or not an integer:
  `EINVAL`.
- Response: `proto` = the version the browser speaks (3), `epoch` = the change-log epoch as a
  decimal string (an unsigned 64-bit number does not fit a JSON double), `anchor` = the current
  anchor (§9.3). A client that needs a higher `proto` than the answer closes the connection.
- `hello` is answered in every mode the service runs in (read-only and read-write). It changes
  nothing and marks nothing.
- The epoch is a random 64-bit number chosen when the browser's change log starts, and again
  each time the access mode or the script switch changes (the mode bits, and so the item
  capabilities, of every item may change). A new epoch means: every anchor the client holds is
  void, re-enumerate. The browser signals the working set at once (no 1 s coalescing) after a new
  epoch. A client that sees a new epoch in a `hello` or `changes` answer re-enumerates.

### 9.3 `changes`

```json
→ {"id": 5, "op": "changes", "since": "9817263544120034471:42"}
← {"id": 5, "anchor": "9817263544120034471:45", "containers": ["/tabs/by-id", "/tabs/by-id/12", "/windows"], "reset": false}

→ {"id": 6, "op": "changes", "since": ""}
← {"id": 6, "anchor": "9817263544120034471:45", "containers": [], "reset": true}
```

- **Anchor format:** a JSON string `"<epoch>:<seq>"`, both decimal without sign or leading
  zeros (`seq` 0 is `"0"`). `seq` counts marks since the epoch started; it starts at 0 and grows
  by 1 per mark. Clients treat an anchor as opaque except for storing and sending it back
  (the extension stores the UTF-8 bytes as its `NSFileProviderSyncAnchor`).
- **Request:** `since` (string, required; missing or not a string: `EINVAL`) = the anchor the
  client last received. It means "I have seen every change up to and including this seq".
- **Response, normal case** (`reset: false`): `anchor` = the current anchor; `containers` =
  every container path marked with a seq greater than `since`'s seq, without duplicates,
  sorted bytewise. It is `[]` when nothing changed (then `anchor` equals `since`).
- **Response, reset case** (`reset: true`, `containers: []`, `anchor` = current): when `since`
  is empty or does not parse, its epoch is not the current epoch, its seq is greater than the
  current seq (a new epoch: browser restart or access change, §9.2), its seq is older than the oldest entry the ring still holds (the ring keeps the
  last **2,048** marks), or the list would not fit in one frame. The client then drops what it
  derived from older anchors and re-enumerates from the root (the extension reports
  `.syncAnchorExpired`). `since: ""` is the documented way to read the current anchor.
- **Container path:** a protocol path (§4) of a directory whose listing, or the attributes or
  content of whose direct children, may have changed. A mark of a container does not list
  which child changed; the client re-lists the container and diffs. A container may no longer
  exist (a closed tab): its `getattr`/`readdir` then gives `ENOENT`, which the client treats as
  a deletion. Containers may be outside what the current access mode lets the client see; the
  usual `ENOENT` answers apply.
- **What marks a container** (browser side, for client authors): a successful write op
  (`write`, `truncate`, `mknod`, `unlink`, `mkdir`, and a `flush`/`release` that committed)
  marks the parent of its path; tab navigation, title change, load complete, tab insert, close
  and move mark the tab's folder and the tab list folders; window open and close mark the window
  list folders; memory marks `/memory` at most once every 10 s. Page content that changes
  without one of these events (scripts changing the page) is **not** marked; such files are
  fresh when the client re-reads them for another reason.
- `changes` is answered in every mode the service runs in and marks nothing.
- When the change log advances, the browser asks the system to re-enumerate the working set
  (`signalEnumeratorForContainerItemIdentifier: .workingSet`), at most once per second. That
  signal carries no data; the extension then calls `changes`.

### 9.4 `st_mtime_ms` is a change stamp

- Every getattr answer carries `st_mtime_ms` (files, directories, links).
- Value = the stamp of the latest mark of the path itself **or any of its ancestors** (so a
  mark of `/tabs/by-id/12` moves the stamp of every file under it); if none was marked since the
  epoch started, the service start time. A route that sets its own time keeps it.
- A stamp is ms since the Unix epoch and strictly increases inside one epoch: a mark gets
  `max(now_ms, previous stamp + 1)`. Equal stamps therefore mean "no mark in between".
- The extension uses it as `contentVersion` (and mode + size as `metadataVersion`); FUSE helpers
  use it as before (§4.1). Defect D3 still holds fixed: a write marks its parent, so the written
  file's mtime moves.
- Stamps are not comparable across epochs (a browser restart may give a smaller stamp after a
  clock change); a new epoch means re-enumerate anyway.

### 9.4a Directory write bit [v3]

A directory's user-write bit (0200) says whether entries can be added to it or removed from it
in the current access mode: `0777` for a writable directory (`by-title`, `by-window`,
`windows/<id>/tabs`, `evals`, `watches`) while writing is allowed, else `0555` (v2 sent `0755`).
The File Provider extension makes its capabilities from it (add sub-items, delete children).
Files keep their own bits (write bits `0222` only while their route can be written; `0444` when readable). A FUSE client now sees `EACCES`
from the NFS client for a create in a `0555` directory, which is the right answer.

### 9.5 Errors added in v3

None. `hello` and `changes` use `EINVAL` for bad fields; an older browser answers both with
`ENOSYS`, which the extension reports as "the browser is too old" (it never happens inside one
`Caracol.app`).
