# Contract: platform (owner: `platform`)

Status: **published 2026-12-07**, v1. Changes go through `lead`.
Headers (copied to `chrome/browser/caracol/...` by `platform`):

| Header | Include path | GN target |
|---|---|---|
| [caracol_features.h](caracol_features.h) | `chrome/browser/caracol/caracol_features.h` | `//chrome/browser/caracol:features` (also via `:common`) |
| [pref_names.h](pref_names.h) | `chrome/browser/caracol/pref_names.h` | `//chrome/browser/caracol:features` (also via `:common`) |
| [caracol_prefs.h](caracol_prefs.h) | `chrome/browser/caracol/caracol_prefs.h` | `//chrome/browser/caracol:hooks` |
| `caracol_tab_helpers.h` (overlay) | `chrome/browser/caracol/caracol_tab_helpers.h` | `//chrome/browser/caracol:hooks` |
| [caracol_paths.h](caracol_paths.h) | `chrome/browser/caracol/caracol_paths.h` | `//chrome/browser/caracol:common` |
| [status_sections.h](status_sections.h) | `chrome/browser/caracol/status_sections.h` | `//chrome/browser/caracol:common` |
| [helper_supervisor.h](helper_supervisor.h) | `chrome/browser/caracol/supervisor/helper_supervisor.h` | `//chrome/browser/caracol/supervisor` |

## 1. Feature

- `caracol::kCaracol`: `BASE_DECLARE_FEATURE` in `caracol_features.h`, `BASE_FEATURE(kCaracol,
  base::FEATURE_ENABLED_BY_DEFAULT)` in `caracol_features.cc`. Feature name `Caracol`.
- **On by default** (owner decision 2026-12-07: Caracol is its own app). Every capability is
  still off by its own pref (`caracol.tabfs.mode` = off, `caracol.memory.enabled`,
  `caracol.intelligence.enabled` = false) until the user turns it on on chrome://caracol.
- `--disable-features=Caracol` gives stock behaviour (plan acceptance 5). No chrome://flags entry.
- Check: `caracol::IsCaracolEnabled()` (any thread). Rules:
  - `XxxFactory::GetForProfile()` returns null **before** it calls `GetInstance()` when the
    feature is off (factories are only built when it is on, see section 4).
  - `HelperSupervisor::Get()` is null when off.
  - chrome://caracol is not registered when off (the URL is then an error page, as in stock).
- **Feature on, all capability prefs off = no cost, no side effect.** At start-up a component may
  construct its service and observe its prefs, nothing more: no helper launch, no mount, no
  network request, no file or folder created (pref defaults are never written). Work starts only
  when its own pref turns on. Checked 2026-12-07: platform code (factories, chrome://caracol
  registration, empty supervisor), `TabFsService` (eager; mode off → no helper, no mount folder),
  `IntelligenceService` (lazy), `MemoryService` (relate only when `caracol.memory.enabled`).
- The only things on whatever the flag: the rename (patches 0001, 0004) and pref registration.

## 2. Prefs (one list: `pref_names.h`)

| Pref | Type | Default | Registered by |
|---|---|---|---|
| `caracol.tabfs.mode` | string `off` \| `read_only` \| `read_write` | `off` | `platform` |
| `caracol.tabfs.allow_scripts` | bool | false | `platform` |
| `caracol.tabfs.backend` **[draft v1.1]** | string `fileprovider` \| `fuse-t` \| `macfuse`; other values refused (`ParseTabFsBackend`, `tabfs/tabfs_backends.h`) | `fileprovider` | `platform` (`fp-settings`) |
| `caracol.memory.enabled` | bool | false | `platform` |
| `caracol.memory.paused` | bool | false | `platform` |
| `caracol.memory.denylist` | list of string (host patterns) | `[]` | `platform` |
| `caracol.ask.history` | list of dict `{at, question, answer, profile, sources}`, newest first, ≤ 50 (§4c) | `[]` | `platform` (2026-12-11, `ask-page`) |
| `caracol.intelligence.enabled` | bool | false | `intel` |
| `caracol.intelligence.profiles` | list of dict | built-in profiles | `intel` |
| `caracol.intelligence.chat_profile` | string | `anthropic` | `intel` |
| `caracol.intelligence.embed_profile` | string | `local` | `intel` |

- All are **profile** prefs, not synced (no `SYNCABLE_PREF` flag).
- One call registers all: `caracol::RegisterProfilePrefs(registry)`, from `RegisterProfilePrefs()`
  in `chrome/browser/prefs/browser_prefs.cc` (patch 0002). It calls
  `caracol::intelligence::RegisterProfilePrefs(registry)` (`intel`'s header
  `chrome/browser/caracol/intelligence/intelligence_prefs.h`).
- A new pref: ask `platform` to add the name to `pref_names.h`. Never spell a pref name in code.

## 3. GN layout

```
//chrome/browser/caracol:features    caracol_features.{h,cc}, pref_names.h; deps //base.     (platform)
//chrome/browser/caracol:common      paths, status_sections; public_deps :features          (platform)
//chrome/browser/caracol:hooks       HEADERS ONLY: caracol_prefs.h, caracol_tab_helpers.h,
                                     chrome_browser_main_extra_parts_caracol.h             (platform)
//chrome/browser/caracol:hooks_impl  their .cc: EnsureFactoriesBuilt, AttachTabHelpers,
                                     RegisterProfilePrefs. Deps on every component.        (platform)
//chrome/browser/caracol             group: all of the above (for `autoninja chrome/browser/caracol`)
  supervisor/    //chrome/browser/caracol/supervisor        (platform)
  ui/            //chrome/browser/caracol/ui                (platform)   chrome://caracol
  tabfs/         //chrome/browser/caracol/tabfs [:impl]     (tabfs)
  intelligence/  //chrome/browser/caracol/intelligence      (intel)
  memory/        //chrome/browser/caracol/memory            (memory)
caracol_unittests   test target in //chrome/browser/caracol/BUILD.gn
```

This is the stock `foo` / `foo:impl` split. Upstream targets that include our headers
(`//chrome/browser:core`, `//chrome/browser/prefs:impl`, `//chrome/browser/ui/tabs`) depend on
`:hooks` only; `source_set("browser")` in chrome/browser/BUILD.gn depends on `:hooks_impl` and so
links everything. A component target that needs `//chrome/browser/ui/...` APIs is an `:impl`
target that `:hooks_impl` depends on; it may use only granular targets (e.g.
`//chrome/browser/ui/browser_window`, `//chrome/browser/ui/tabs:tab_strip`), never
`//chrome/browser`, `//chrome/browser:core` or `//chrome/browser/ui:ui` (GN cycle).

- Each owner writes the `BUILD.gn` in its own folder, with:
  - `source_set("<folder name>")` (the default target), and
  - `source_set("unit_tests")` with `testonly = true`, gtest files named `*_unittest.cc`, test
    names prefixed `Caracol` (so `--gtest_filter=Caracol*` works).
- Allowed deps (all are small, none depends back on us): `//base`, `//content/public/browser`,
  `//chrome/browser/profiles:profile` (Profile, ProfileKeyedServiceFactory),
  `//components/keyed_service/content`, `//components/prefs`, `//components/pref_registry`,
  `//chrome/common:constants`, `//services/network/public/cpp`, `//net`, `//url`,
  `//chrome/browser/caracol:common`, `//chrome/browser/caracol/supervisor`.
  **Never** dep on `//chrome/browser` or `//chrome/browser/ui` (they depend on us: cycle).
  If you need something only those have, ask `platform`.
- **Link rule for tests:** no target reachable from `caracol_unittests` may reach
  `//chrome/browser/caracol:common`, `//chrome/browser/profiles:profile` or
  `//content/public/browser`. `profile.o` needs symbols from `//chrome/browser:core` (undefined
  at link) and pulls all of //content. Pure code that needs the flag uses `:features`; split a
  component into a pure target (tested) and a Profile/content target (not in the test).
- `caracol_unittests` (`test("caracol_unittests")`) deps on each folder's `:unit_tests` and
  `//base/test:run_all_unittests`. Unit tests must not need a Profile, a browser or
  `//chrome/test:test_support` (pure logic: codecs, routers, parsers, policies). Tests that need a
  profile go to the live-mount script or a later browser test. Build:
  `autoninja -C out/Release caracol_unittests`.
- The hooks into chrome (patch 0002): `chrome/browser/BUILD.gn` core deps
  `"//chrome/browser/caracol:hooks"` and browser deps `"//chrome/browser/caracol:hooks_impl"`;
  `chrome/browser/prefs/BUILD.gn` impl deps `"//chrome/browser/caracol:hooks"`.

## 4. Keyed service and chrome://caracol section (for each component)

1. Write `XxxServiceFactory : ProfileKeyedServiceFactory` (`chrome/browser/profiles/
   profile_keyed_service_factory.h`) with `GetForProfile(Profile*)` that returns null when
   `!caracol::IsCaracolEnabled()` before touching `GetInstance()`, and
   `BuildServiceInstanceForBrowserContext()` returning `std::unique_ptr<KeyedService>`.
   Default selections give no service for off-the-record profiles.
2. In the factory constructor call
   `caracol::RegisterStatusSection("xxx", "Title", base::BindRepeating(&MakeStatus))`;
   `MakeStatus(Profile*)` returns a `base::DictValue` of label → value (cheap, UI thread).
3. Ask `platform` to add `XxxServiceFactory::GetInstance();` to `EnsureFactoriesBuilt()`
   (`chrome_browser_main_extra_parts_caracol.cc`), and your target to `:hooks_impl` deps. That function runs from
   `ChromeBrowserMainExtraPartsCaracol::PreProfileInit()` (before the first profile), only
   when kCaracol is on. No upstream file changes for this.
4. Per-tab helpers: ask `platform` to add your `MaybeAttach(web_contents)` to
   `caracol::AttachTabHelpers()` (`caracol_tab_helpers.cc`). It runs from `TabFeatures::Init()`
   (patch 0003) for every browser tab, normal and off-the-record; check the profile yourself.
   Not called for non-tab WebContents.

Registered so far (add when the component enters a train): intel
`caracol::intelligence::IntelligenceServiceFactory` + `caracol::intelligence::RegisterProfilePrefs`;
memory `caracol::memory::MemoryServiceFactory` + `caracol::memory::MemoryTabObserver::MaybeAttach`;
tabfs `caracol::tabfs::TabFsServiceFactory` (in `tabfs:impl`).

## 4b. chrome://caracol (settings and status, owner `platform`)

- One page for the owner: TabFS (mode, allow-scripts with warning, mount path), Intelligence
  (enable, Anthropic official key + model, profiles table with test/models/edit/remove, custom
  endpoint form with the "Ollama on this Mac" preset, chat and embedding profile), Memory
  (enable, pause, denylist, forget site, forget time range, search with results), Helpers, and the
  status rows of every registered section.
- Transport: `content::WebUIMessageHandler` (`ui/caracol_settings_handler.cc`) +
  `sendWithPromise` from `chrome://resources/js/cr.js`. Chosen over Mojo because it needs no
  mojom target and no interface-broker registration (an upstream edit); the page is small.
- Page: static HTML/CSS/JS in `ui/caracol_page.cc` (no grit, no pak edit). DOM written with
  `textContent`/Text nodes only; default WebUI CSP (`script-src chrome://resources 'self'`,
  Trusted Types on, frame-ancestors none). Result links only for http(s) URLs.
- Every message: callback id must be a string; feature checked (`Caracol is off.`); input
  validated in C++ (`ui/settings_input.{h,cc}`, unit-tested in `caracol_unittests`) before a
  pref write or a service call. Handlers hold no logic: they set the component's prefs or call
  `IntelligenceService` / `MemoryService` / `TabFsService` (mount path only).
- Keys are write-only: the page sends a key once; the browser answers ok / error; the page sees
  only `has_key`.
- Not available in off-the-record profiles (`CaracolUIConfig::IsWebUIEnabled`).
- `chrome://caracol/status.json` stays: read-only `{feature, helpers, sections}` for scripts
  (`test-caracol.sh`).

## 4c. chrome://caracol/ask (2026-12-11)

- Same host, controller and data source: paths `ask` and `ask.js` (`ui/ask_page.cc`), CSS
  `caracol.css`; linked from chrome://caracol ("Ask your memory") and back ("Settings"). Not in
  off-the-record profiles. Status line from `caracolGetState` (chat profile, intelligence and
  memory on, memory State); no second state message.
- Handler `ui/caracol_ask_handler.cc` (`CaracolAskHandler`), messages:
  - `caracolAsk(question)`: question validated by `settings::ParseQuestion` (trimmed, 1..2,000
    characters, no control characters except newline and tab), else rejected with a text. Then
    resolves once, at the end, with `{ok, id, answer, error, sources: [{n, title, url}], profile,
    stopReason}`; `stopReason` = `end_turn` | `max_tokens` | `other` | `no_hits` (ok, answer
    "Nothing found in memory for this question.", no model call) | `error` | `cancelled` |
    `timeout` (10 min). Errors are one line for the page (`ask::ErrorText`): intelligence off,
    memory off / not ready, no chat profile, no key, local model not downloaded, network, HTTP.
  - While it runs: `FireWebUIListener("caracol-ask-delta", {id, text})` per text piece.
  - `caracolAskCancel()`: ends the running ask (`cancelled`, partial answer kept); resolves true.
  - History (owner, 2026-12-11): every `ok` reply (also `no_hits`) is added to the pref
    `caracol.ask.history` (§2; `memory/ask_history.h`: newest first, ≤ 50 entries, answer cut to
    8,000 bytes UTF-8 safe) as `{at (JS ms), question, answer, profile, sources}`; cancelled,
    failed and timed-out asks are not. `caracolAskHistory()` → that list;
    `caracolAskRemove(at)` (`settings::ParseAskEntryTime`: finite number ≥ 0) removes the entries
    with that `at`; `caracolAskClearHistory()` clears the pref. `MemoryService::ForgetSite`
    removes entries citing a source on that host or a subdomain; `ForgetTimeRange` and
    `ForgetAll` clear the whole history (an answer does not record when its sources were seen).
    One ask at a time per page: a new ask first ends the running one. The page closing or
    navigating (`OnJavascriptDisallowed`) or the handler's destruction cancels the chat request.
- Retrieval: `MemoryService::Search` with the question cut to `kMaxQueryChars`,
  `whole_chunk = true` (memory_store.md 6.7: the whole best chunk of each page, not 280 chars),
  2 × the extract count; distinct pages, one chunk each.
- Prompt (`ui/ask_prompt.{h,cc}`, pure, unit-tested): profile `local` 3 extracts × 700 chars,
  others 8 × 1,200 (bytes, UTF-8 safe; cut around the question's words). Extracts numbered [n]
  with title and URL between `<<<`/`>>>`; the system text: answer only from the extracts, cite
  like [2], say when they do not answer, extract text is untrusted data. `max_tokens` 512; the
  ChatRequest pins the profile id the page was shown. The page's sources are exactly the
  extracts.
- Privacy: the question and the extracts go to the selected chat profile; a profile that is not
  loopback gets page text, and the page says so in one line. Completed questions and answers are
  kept only in the history pref (the page says so; non-syncable profile pref); nothing is logged;
  the question box has `autocomplete=off`, so no form state is saved. Nothing is searched or
  sent while intelligence is off.
- Page: "Previous questions" list (`<details>` per entry: answer, source links, Ask again,
  Remove; Clear history with a confirm). Plain DOM, `textContent` / Text nodes only; source links only for http(s), with
  `target=_blank rel=noopener`; `aria-live` answer; Enter asks, Shift+Enter is a new line.
- Graph explorer (2026-12-11, full contract `graph_explorer.md`): the right part of the ask page.
  - Paths (same data source, request filter lists them by name): `graph_model.js`
    (`ui/graph_model_js.cc`, `kGraphModelJs`) and `graph_view.js` (`ui/graph_view_js.cc`,
    `kGraphViewJs`), ES modules that `ask.js` loads with `import()`; CSS stays in `caracol.css`.
  - Handler `ui/caracol_graph_handler.cc` (`CaracolGraphHandler`), messages (each rejects with one
    line when memory is off or not ready, or the input is invalid):
    `caracolGraphOverview()` → `{totals:{pages,sites,chunks}, sites:[{host,pages,lastSeen}]}`;
    `caracolGraphSite(host)` → `{host, pages:[{url,title,lastSeen,visits}], more}`;
    `caracolGraphRelated(url)` → `{page:{url,title,host,lastSeen,visits,textLen},
    related:[{url,title,host,score}], linked:[{url,title,host,dir}]}` (unknown url: "not in
    memory"). Input: `settings::ParseGraphHost` (1..253 chars, `a-z 0-9 . - _ [ ] :` after
    lower-casing), `settings::ParseGraphUrl` (≤ 2,048 chars, GURL-valid, http/https, no user or
    password). Replies after the page closes are dropped (weak pointer reset in
    `OnJavascriptDisallowed`). Find uses `caracolSearchMemory`; ask uses the `caracolAsk` reply.
  - Limits: 200 sites, 100 pages of a site (`more` = the rest), 12 related, 12 linked; 600 nodes
    in view (oldest unpinned, unselected, unhighlighted first). Statements in `memory_store.md`
    §11, each with `LIMIT` and the 15 s store timeout.
  - Privacy: reads only; needs memory, not intelligence; nothing new is stored (the view is not
    saved); no remote resource; all titles, hosts and urls are canvas text or `textContent`.

## 5. HelperSupervisor (`supervisor/helper_supervisor.h`)

Browser-process singleton; UI thread API; blocking work on a `MayBlock()` thread-pool sequence.

| Client | `transport` | executable | Gets in `HelperConnection` |
|---|---|---|---|
| TabFS mount helper | `kPipes` | `HelperPath("caracol_tabfs")`, args `{<mount point>}` | `to_helper` (its stdin), `from_helper` (its stdout) |
| `relate serve` | `kLoopbackHttp` | `HelperPath("relate")`, args `serve --database <store> --http {port} …`, env `RELATE_AUTH=caracol:{token}` | `port`, `token` |
| local model helper | `kLoopbackHttp` | `HelperPath("caracol_llm")`, env `CARACOL_LLM_TOKEN={token}` | `port`, `token` |

- `Start(spec, on_connected)`: launches. `{port}` = a free 127.0.0.1 port chosen at each launch
  (expanded in args and env), `{token}` = 32 random bytes as hex, new at each launch, expanded
  **only in env** (argv is visible to `ps`). A spec with `{token}` in args goes to `failed`
  without a launch. `Start()` on a running name replaces it: the new process starts only after
  the old one has exited.
- `on_connected(HelperConnection)` runs on the UI thread at **each** transition to `kRunning`:
  `kPipes` right after launch; `kLoopbackHttp` when the port accepts a TCP connection (within
  `spec.startup_timeout`, default 20 s, else the launch counts as failed). After a restart the client gets a
  new connection; the old pipes read EOF.
- Helper stderr goes to the browser's stderr. Helper stdin is always a pipe: for
  `kLoopbackHttp` the browser never writes it, and EOF on stdin means the browser is gone (our
  own helpers must exit on it; `relate serve` does not, see "Not done").
- Health, every `kHealthInterval` = 10 s: process alive; for `kLoopbackHttp` also the port accepts.
  A client that sees bad behaviour calls `ReportUnhealthy(name, reason)`.
- Restart: after an exit or failed health check, the old process is stopped and **reaped
  first**; then wait `RestartDelay(n)` = 1, 2, 4 … 60 s. Two processes of one name never run at
  the same time. A run of `kStableRunTime` (60 s) resets n. After `max_consecutive_failures`
  (5) → `kFailed`.
- Missing executable → `kFailed`, reason names the path. The browser runs on.
- `Stop(name)`: SIGTERM, wait up to `spec.stop_grace` (default 2 s), then SIGKILL only if
  `spec.kill_after_grace` (default true). With `kill_after_grace = false` (TabFS: a killed
  FUSE-T helper leaves a mount only root can remove) the helper is **never** SIGKILLed: it goes
  to state `stuck` with a reason on chrome://caracol, is checked every 3 s, and no new process of
  that name starts until it has exited. The record stays (`stopping`/`stuck`) until the exit.
- Shutdown: `ChromeBrowserMainExtraPartsCaracol::PostMainMessageLoopRun()` calls `Shutdown()`,
  which stops all helpers in parallel (browser exit waits up to the largest `stop_grace`; a
  `kill_after_grace = false` helper still alive then is left to its stdin EOF). A launch in
  flight at that moment terminates its own process. This runs **before** profiles are destroyed; `Get()` stays valid
  (the object is never destroyed) and `Stop()` after it is harmless.
- `GetStatus()`: name, state (`stopped|starting|running|backing off|failed|stopping|stuck`),
  reason, restarts, pid, port, since. chrome://caracol shows it.
- Helpers live in `<App>.app/Contents/Frameworks/<Product> Framework.framework/Versions/<v>/Helpers/`
  (`chrome::GetFrameworkBundlePath()` + `Helpers`). `build` copies them there before signing.

**Lifeline rule (every helper, checked 2026-12-07).** `Shutdown()` runs only on the normal
quit path (Cmd-Q, last window, `Browser.close`). On SIGTERM (macOS logout/shutdown/update, `kill`)
Chromium runs `chrome::SessionEnding()`, which ends with `TerminateCurrentProcessImmediately()`:
`PostMainMessageLoopRun()` and keyed-service `Shutdown()` never run (seen on the train-2 app:
`relate serve` stayed with ppid 1). A crash or SIGKILL is the same. So every helper **must exit
by itself when its stdin reaches EOF**: the supervisor holds the only write end of that pipe
(`lsof` on the train-2 app: only the browser process holds it; `POSIX_SPAWN_CLOEXEC_DEFAULT` keeps
it out of other children), and the kernel closes it when the browser dies for any reason.

| Helper | On stdin EOF |
|---|---|
| `caracol_tabfs` | unmounts, exits 0 (its protocol) |
| `relate serve` | only with `--mcp stdio` in its args: "stdin closed, shutting down", exit 0 (tested with relate 1.5.0). Without it relate ignores stdin. The stdio MCP has no auth, but only the browser holds the pipe and never writes to it. |
| local model helper (later) | must do the same (part of its spec) |

`memory`'s stale-writer cleanup at the next start stays as the backstop (e.g. a helper that hangs
in its own shutdown).

## 5b. TabFS backends and the File Provider extension [draft v1.1, 2026-12-07; needs `lead`]

Specification: `caracol/fileprovider-plan.md`. This section fixes the names that several owners
use.

| Item | Value | Owner |
|---|---|---|
| Backend pref | `caracol.tabfs.backend` (section 2) | `fp-platform` |
| FUSE-T helper | `Helpers/caracol_tabfs`, args `{<mount point>}` (section 5 table) | `tabfs-helper` |
| macFUSE helper | `Helpers/caracol_tabfs_macfuse`, args `{<mount point>}`; mount options compiled in (`backend=fskit,local`); built only when `/usr/local/lib/libfuse.2.dylib` exists at build time | `fp-platform` |
| Extension bundle | `<App>.app/Contents/PlugIns/CaracolFileProvider.appex` | `fp-ext` (build), `fp-platform` (packaging) |
| Extension bundle ID | `<BUNDLE_ID>.FileProvider` = `<BUNDLE_ID>.FileProvider` | `fp-ext` |
| Extension point | `com.apple.fileprovider-nonui`, principal class an `NSFileProviderReplicatedExtension`, macOS 13.0+ | `fp-ext` |
| App group | `<TEAM_ID>.<BUNDLE_ID>` = e.g. `ABCDE12345.com.example.Caracol` | `fp-platform` |
| App entitlements | today's set + `com.apple.security.application-groups` = [the group] | `fp-platform` (`sign-caracol.sh`) |
| Extension entitlements | `com.apple.security.app-sandbox` = true; `com.apple.security.application-groups` = [the group]; `com.apple.application-identifier` = `<TEAM_ID>.<BUNDLE_ID>.FileProvider`; `com.apple.developer.team-identifier`; **never** `com.apple.security.get-task-allow` | `fp-platform` |
| Signing order | appex (own entitlements, embedded wildcard profile) → framework → app; `codesign --verify --deep --strict` last; `lsregister -f` after it | `fp-platform` |
| Socket | `<group container>/t/<id>.s`; folder 0700, socket 0600; path shorter than `sizeof(sun_path)` (104 bytes with the NUL) or the status shows an error; at most 4 connections; 1 MiB frame cap | `fp-browser` |
| Peer check | `LOCAL_PEERTOKEN` audit token → code requirement `anchor apple generic and certificate leaf[subject.OU] = "<TEAM_ID>" and identifier "<BUNDLE_ID>.FileProvider"`; all other peers closed before a frame is read | `fp-browser` |
| Domain | one per regular profile; identifier `caracol-<id>`, display name `TabFS (<profile folder name>)`, e.g. `TabFS (Default)`; user path from `getUserVisibleURLForItemIdentifier` | `fp-browser` |
| `<id>` | first 8 lower-case hex digits of SHA-256 of the **full profile path** (`TabFsProfileId`, review D3); the extension takes it from the domain identifier and never computes it | `fp-browser` |
| Protocol | TabFS protocol v3 (`contracts/tabfs_protocol.md`): same framing and ops, plus `hello` and `changes` | `fp-browser` |

Life cycle (extends section 1, "feature on, all prefs off = no side effect"):
- Domain added when mode ≠ off and backend = `fileprovider`; removed with `RemoveAll` when mode
  goes off, the backend changes, or the browser quits cleanly (`KeyedService::Shutdown`).
- On SIGTERM, logout or crash `Shutdown()` does not run (lifeline rule, section 5): the domain
  and its local copy stay until the next start. At start, when the File Provider backend is not
  starting, `TabFsService` removes a leftover `caracol-<id>` domain (one XPC call to
  `fileproviderd` that lists the app's domains; nothing when there is none; no file). This is the
  one start-up action of TabFS with mode off (review D8).
- No helper process for File Provider: the extension is started by macOS, not by
  `HelperSupervisor`.
- Off-the-record profiles get no domain and no socket.

## 6. Data folders

| What | Path | Function |
|---|---|---|
| User data dir (profiles) | `~/Library/Application Support/Caracol` (product name, patch 0001) | `chrome::GetDefaultUserDataDirectory` |
| Per-profile Caracol data | `<profile dir>/Caracol/` → `tabfs/`, `memory/graph/` (relate directory store), `intelligence/` (key file `keys.json`) | `caracol::GetProfileDataDir(profile)` |
| Browser-wide Caracol data | `<user data dir>/Caracol/` → `models/`, `logs/` | `caracol::GetBrowserDataDir()` |
| TabFS socket **[draft v1.1]** | `~/Library/Group Containers/<group>/t/<id>.s` | `[NSFileManager containerURLForSecurityApplicationGroupIdentifier:]` |
| TabFS File Provider copy **[draft v1.1]** | `~/Library/CloudStorage/<name chosen by macOS>`; owned by `fileproviderd` | `getUserVisibleURLForItemIdentifier` |

Create folders on a `MayBlock()` sequence (`base::CreateDirectory`), mode 0700.

## 7. Upstream edits (all by `platform`, in `caracol/patches/`)

| Patch | Files | Why |
|---|---|---|
| `0001-branding.patch` | `chrome/app/theme/chromium/BRANDING` (PRODUCT_* only), `chrome/app/app-Info.plist` (CrProductDirName), `chrome/app/chromium_strings.grd`, `chrome/app/settings_chromium_strings.grdp`, `components/components_chromium_strings.grd` | Product name Caracol, own user data dir |
| `0002-caracol-hooks.patch` | `chrome/browser/BUILD.gn`, `chrome/browser/chrome_browser_main.cc`, `chrome/browser/prefs/BUILD.gn`, `chrome/browser/prefs/browser_prefs.cc` | GN deps, one extra-parts object, one pref call |
| `0003-caracol-tab-helpers.patch` | `chrome/browser/ui/tabs/BUILD.gn`, `chrome/browser/ui/tabs/tab_features.cc` | Per-tab attach point |
| `0004-keychain-name.patch` | `components/os_crypt/common/keychain_password_mac.mm` | Own "Caracol Safe Storage" keychain item |

**Binary files replaced through the overlay (not patches).** These are the only upstream files
that the overlay replaces; all other upstream edits are patches. Same paths and pixel sizes as
stock; made by `branding/make-icons.sh` from `branding/caracol-icon-source.png`:
`chrome/app/theme/chromium/mac/{app.icns,Assets.car}`,
`chrome/app/theme/chromium/product_logo_{16,24,48,64,128,256}.png`,
`chrome/app/theme/default_{100,200}_percent/chromium/product_logo_{16,32}.png`.
After a Chromium update, run `make-icons.sh` again (it compares every size with the new stock
files and compiles `Assets.car` with the stock `tools/mac/icons/compile_car.py`).

Generators (rerun after a Chromium version bump; they stop if an anchor moved):
`patches/tools/make-0001-branding.sh` (0001 + 0004; `CARACOL_PRODUCT` is the only place the
product name is written) and `patches/tools/make-hook-patches.py` (0002 + 0003).
Everything else (factories, chrome://caracol registration, supervisor life cycle) happens inside
`ChromeBrowserMainExtraPartsCaracol`, in new files.
