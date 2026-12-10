# TabFS route table (contract)

Owner: `tabfs`. Published 2026-12-07, v1. Source: `TabFS/extension/background.js`.
Interface: `tabfs_router.h`. Wire: `tabfs_protocol.md`.

Legend. **Kind**: D directory, L symlink, F content file (`makeRouteWithContents`),
C command file (F without `get`: reads empty, acts on write). **Ops** besides getattr.
**Read / Write level**: `Route::read_level` / `write_level` (R read, W write, S script, – none).
**Worker**: `read` = Phase 2 read routes, `write` = Phase 3 write and power routes,
`core` = tabfs router core. **File**: the overlay file in `chrome/browser/caracol/tabfs/`. Entry points are called from `routes/register_routes.cc` (tabfs). The url.txt `set` and the tab-symlink `unlink` come from `routes/write_hooks.h` (write).

Every route looks only at the service's own (regular) profile: off-the-record windows never
appear, in any route (`write` owns this rule and checks it in each route file).

## Rules for page and URL data

| Rule | Where | Value |
|---|---|---|
| URLs that writes may open (url.txt, tabs/create, windows/<id>/create) | `write_policy.cc` `ParseNavigationUrl` | http, https, about:blank always; data: only with the script switch; file:, javascript:, chrome:, devtools:, chrome-extension:, view-source: and all others never (EACCES) |
| Pages the read routes may show (text.txt, body.html, visible-tab.png) | `IsReadablePageUrl` | http, https, file, about:blank (else EACCES) |
| Pages that may be scripted or debugged (inputs, evals, watches, debugger) | `IsScriptableUrl` + Web Store check | http, https only (else EACCES); evals/watches/debugger also need DevTools allowed by policy |
| /claude | `routes_claude.cc` | only frames whose committed origin is exactly https://claude.ai, checked before every script run |

## Phase 2 (train 2)

| Path | Kind | Ops | Read | Write | Worker | File |
|---|---|---|---|---|---|---|
| `/` | D auto | readdir | R | – | core | – |
| `/tabs` | D auto | readdir | R | – | core | – |
| `/tabs/by-id` | D | readdir | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-id/#TAB_ID` | D auto + `exists` | readdir | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-id/#TAB_ID/url.txt` | F | open read release | R | W (Phase 3: navigate) | read, `set` by write | `routes/routes_tabs.cc` |
| `/tabs/by-id/#TAB_ID/title.txt` | F | open read release | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-id/#TAB_ID/text.txt` | F | open read release | R | – | read | `routes/routes_page.cc` |
| `/tabs/by-id/#TAB_ID/body.html` | F | open read release | R | – | read | `routes/routes_page.cc` |
| `/tabs/by-id/#TAB_ID/window` | L | readlink → `../../../windows/<wid>` | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-title` | D, writable | readdir: `<sanitized title>.<id>` | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-title/:TAB_TITLE.#TAB_ID` | L | readlink → `../by-id/<id>`; unlink (Phase 3) | R | W | read, unlink by write | `routes/routes_tabs.cc` |
| `/tabs/by-window` | D, writable | readdir: `<sanitized wid.title>.<id>` | R | – | read | `routes/routes_tabs.cc` |
| `/tabs/by-window/#TAB_WINDOW_ID.:TAB_TITLE.#TAB_ID` | L | readlink → `../by-id/<id>`; unlink (Phase 3) | R | W | read, unlink by write | `routes/routes_tabs.cc` |
| `/tabs/last-focused` | L | readlink → `by-id/<id>` (active tab of last-focused window; ENOENT if none) | R | – | read | `routes/routes_tabs.cc` |
| `/windows` | D | readdir: window ids | R | – | read | `routes/routes_windows.cc` |
| `/windows/#WINDOW_ID` | D auto + `exists` | readdir | R | – | read | `routes/routes_windows.cc` |
| `/windows/#WINDOW_ID/tabs` | D | readdir: `<sanitized title.id>` | R | – | read | `routes/routes_windows.cc` |
| `/windows/#WINDOW_ID/tabs/:TAB_TITLE.#TAB_ID` | L | readlink → `../../../tabs/by-id/<id>`; unlink (Phase 3) | R | W | read, unlink by write | `routes/routes_windows.cc` |
| `/windows/last-focused` | L | readlink → `<wid>` | R | – | read | `routes/routes_windows.cc` |
| `/windows/#WINDOW_ID/visible-tab.png` | F | open read release (deadline 15 s, exact size) | R | – | read | `routes/routes_windows.cc` |
| `/runtime` | D auto | readdir | R | – | core | – |
| `/runtime/routes.html` | F | open read release (from `Router::ListRoutes()`, HTML-escaped) | R | – | read | `routes/routes_runtime.cc` |

## Phase 3 (train 3)

| Path | Kind | Ops | Read | Write | Worker | File |
|---|---|---|---|---|---|---|
| `/tabs/create` | C | write: trimmed URL → new tab in last-focused regular window | – (R to see) | W | write | `routes/routes_control.cc` |
| `/windows/#WINDOW_ID/create` | C | write: URL → new tab in that window | R | W | write | `routes/routes_control.cc` |
| `url.txt` `set` | – | write: navigate; empty/blank value ignored | – | W | write | `routes/routes_control.cc` |
| `/tabs/by-id/#TAB_ID/active` | F | read `true\n`/`false\n`; write: starts with `true` → activate | R | W | write | `routes/routes_control.cc` |
| `/windows/#WINDOW_ID/focused` | F | read `true\n`/`false\n`; write `true` → focus | R | W | write | `routes/routes_control.cc` |
| `/tabs/by-id/#TAB_ID/control` | C | write one allowlisted command: `remove`, `reload`, `goForward`, `goBack`, `discard`; anything else EINVAL | – (R to see) | W | write | `routes/routes_control.cc` |
| unlink of the three tab symlinks | – | close the tab | – | W | write | `routes/routes_control.cc` |
| `/tabs/by-id/#TAB_ID/inputs` | D | readdir: `<id>.txt` for each `textarea, input[type=text]` with an id (isolated world, fixed script) | R | – | write | `routes/routes_inputs.cc` |
| `/tabs/by-id/#TAB_ID/inputs/:INPUT_ID.txt` | F | read value; write value (id and value passed as JSON arguments, never as code text) | R | W | write | `routes/routes_inputs.cc` |
| `/tabs/by-id/#TAB_ID/evals` | D, writable | readdir (per-tab in-memory folder) | S | S | write | `routes/routes_script.cc` |
| `/tabs/by-id/#TAB_ID/evals/:FILENAME` | F | create/mknod, unlink, read, write (runs the whole file once in an isolated world at close — `commit_on_release`, committed at `flush` and `release`; result or `{"error": ...}` to `<name>.result`; `.all-frames.js` = all frames); truncate kApply | S | S | write | `routes/routes_script.cc` |
| `/tabs/by-id/#TAB_ID/watches` | D, writable | readdir | S | S | write | `routes/routes_script.cc` |
| `/tabs/by-id/#TAB_ID/watches/:EXPR` | F | mknod, unlink; read evaluates `:EXPR` (isolated world) → JSON + `\n`; write EPERM | S | S | write | `routes/routes_script.cc` |
| `/tabs/by-id/#TAB_ID/debugger` | D auto | readdir | R | – | core | – |
| `/tabs/by-id/#TAB_ID/debugger/resources` | D | readdir: sanitized resource URLs (internal DevTools agent host, `Page.getResourceTree`) | R | – | write | `routes/routes_debugger.cc` |
| `/tabs/by-id/#TAB_ID/debugger/resources/:SUFFIX` | F | read (`Page.getResourceContent`, base64 decoded) | R | – | write | `routes/routes_debugger.cc` |
| `/tabs/by-id/#TAB_ID/debugger/scripts` | D | opendir (enable `Debugger`), readdir `<scriptId>_<sanitized url>` | R | – | write | `routes/routes_debugger.cc` |
| `/tabs/by-id/#TAB_ID/debugger/scripts/:FILENAME` | F | read (`Debugger.getScriptSource`); read-only (mode 0444): V8 in Chromium 159 removed `Debugger.setScriptSource` (it always answers "no longer available"), so a write fails at once | R | – | write | `routes/routes_debugger.cc` |
| `/extensions` | D | readdir `<sanitized name>.<id>` | R | – | write | `routes/routes_extensions.cc` |
| `/extensions/:EXTENSION_TITLE.:EXTENSION_ID/enabled` | F | read `true\n`/`false\n`; write `true`/other → enable/disable; truncate ignored | R | W | write | `routes/routes_extensions.cc` |

Dropped from upstream: `/runtime/reload` (it reloads the extension; there is no extension).
`test/test.c` uses it only to restart; the live-mount test skips that step.

## Phase 4 (train 4, later task, not started)

| Path | Kind | Read | Worker |
|---|---|---|---|
| `/claude` | D | R | read |
| `/claude/:CONVERSATION_ID` | D | R | read |
| `/claude/:CONVERSATION_ID/:ARTIFACT_NAME` | D (`latest`, `v1…vN`) | R | read |
| `/claude/:CONVERSATION_ID/:ARTIFACT_NAME/:REVISION` | D | R | read |
| `/claude/:CONVERSATION_ID/:ARTIFACT_NAME/:REVISION/:FILENAME` | F | R | read |

## Phase 8 (memory)

Owner `memory`; files `chrome/browser/caracol/memory/memory_tabfs_routes.{h,cc}` and
`memory_tabfs_format.{h,cc}` (in memory's folder and GN target, not in tabfs's). `MemoryService`
registers them with `TabFsService::router().Add()` and removes them with
`RemovePrefix("/memory")`; `MemoryServiceFactory` DependsOn `TabFsServiceFactory`. tabfs never
depends on memory. All read-only (read level R, no `set`/`unlink`/`mknod`). The routes are
registered only while memory is readable (on, ready, not paused) and removed otherwise, because
the automatic root listing shows every registered first segment. Reviewed by tabfs 2026-12-07.

| Path | Kind | Ops | Read | Write |
|---|---|---|---|---|
| `/memory` | D | readdir: `days`, `recent`, `search` | R | – |
| `/memory/recent` | D | readdir: newest pages (snapshot ≤ 2 s old) | R | – |
| `/memory/recent/:PAGE` | F | JSON: url, title, last visit | R | – |
| `/memory/search` | D | readdir: the last queries asked | R | – |
| `/memory/search/:QUERY` | F | JSON results for the query in the name; any name not starting with `.` exists (lookup by name); deadline 15 s; one search per query per minute, rate-limited | R | – |
| `/memory/days` | D | readdir: `1`, `7`, `30`, `365` | R | – |
| `/memory/days/#DAYS` | D | readdir: the last queries; 1 ≤ DAYS ≤ max | R | – |
| `/memory/days/#DAYS/:QUERY` | F | as search, visits of the last DAYS days | R | – |

## Permission levels (prefs, from `platform`)

| Pref mode | R | W | S |
|---|---|---|---|
| off (default) | service not started, no mount | | |
| read-only (default once enabled) | yes | EROFS | EROFS |
| read-write, script switch off | yes | yes | EACCES (routes with read level S are invisible) |
| read-write, script switch on | yes | yes | yes |
