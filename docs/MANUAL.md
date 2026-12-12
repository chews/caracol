# Caracol: owner's manual

Caracol is a build of Chromium for Macs with Apple silicon.
It is stock Chromium 159 with proprietary codecs and Touch ID passkeys, plus three additions:

| Addition | What it does |
|---|---|
| **TabFS** | Shows your tabs, windows and page content as files in a folder. Three backends: Apple File Provider (default), FUSE-T, macFUSE. |
| **Memory** | Remembers the pages you read, in a local graph database (relate), so that you can find "the page about X from last week" by meaning. |
| **Intelligence** | One place for AI endpoints: the Anthropic API with your key, any OpenAI-style or Anthropic-style endpoint, or a model on this Mac (for example Ollama). Memory uses it for embeddings. |

All three are **off** until you turn them on at `chrome://caracol`.

## 1. Turn everything off

- Start the app with `--disable-features=Caracol`. Caracol then behaves like stock Chromium:
  no Caracol code runs, `chrome://caracol` does not exist, no helper starts.
  ```
  open -a Caracol --args --disable-features=Caracol
  ```
- The name, the data folders and the keychain item stay Caracol's (see section 4).
- To turn off one capability only, use its switch on `chrome://caracol`.

## 2. Build and update

See `README.md` in the repository root: `scripts/build.sh` fetches Chromium, applies
the patches, builds the libraries and the app, signs and tests it. The result is
`dist/Caracol.app`. It contains the libraries `librelate_ffi.dylib` (memory) and
`libcaracol_llm.dylib` (local model) in
`Contents/Frameworks/Caracol Framework.framework/Libraries/`; the File Provider extension
`Contents/PlugIns/CaracolFileProvider.appex`; the licences in
`Contents/Resources/CaracolLicenses/`; and, with `BUILD_FUSE=1`, the FUSE helpers
`caracol_tabfs` and `caracol_tabfs_macfuse` (only when macFUSE is installed at build time) in
the framework's `Helpers/`. There are no separate servers: memory runs inside the browser,
the local model in a Chromium utility process.

After a Chromium version update: `scripts/rebase.sh <new tag>` (README.md, "Maintaining the
patches").

## 3. The switches on chrome://caracol

`chrome://caracol` is not available in private windows. Each change is saved at once. The
status rows at the end of each section and the **Helpers** table show what runs and why.

### TabFS

| Switch | Gives other programs on this Mac |
|---|---|
| Mode: **Off** | Nothing. No helper, no mount, no File Provider folder. |
| Mode: **Read only** | Reading: titles, URLs and text of all your tabs and windows, screenshots of visible tabs, the Claude artifacts of open claude.ai tabs. No change is possible. |
| Mode: **Read and write** | Also: open, close, reload and navigate tabs and windows, fill form fields. The page asks you to confirm. |
| **Allow scripts** | Also: run JavaScript in your pages (`evals/`, `watches/`, debugger), with your logins. Only http and https pages. The page asks you to confirm. |

| Backend | What it is |
|---|---|
| **File Provider** (default) | Apple's File Provider. A folder in `~/Library/CloudStorage/` named like `Caracol-TabFS (Default)` (the profile folder's name) (macOS picks the exact name; the page shows it). Finder lists it in its sidebar. No kernel extension, no NFS server, nothing to install. |
| FUSE-T | The older backend: a mount at `<profile>/Caracol/tabfs/mnt`, served by FUSE-T's NFS server on a loopback port. FUSE-T must be installed. **Caused system resets on this Mac.** |
| macFUSE | A mount at the same place through macFUSE's FSKit backend (no kernel extension). macFUSE 5.4 or later must be installed. **Not tested; the FUSE warning applies.** |

- Choose the backend on `chrome://caracol`, in the TabFS section. A backend that cannot run
  is shown disabled, with the reason (for example "macFUSE is not installed").
- The page shows the real folder path while TabFS is on.
- A change of backend while TabFS is on stops the old backend first.
- Private windows never appear in the folder, with any backend.
- Any program that runs as you can read the folder (with File Provider: every program that is
  not sandboxed). In **Read and write** mode such a program can also navigate your tabs through
  `url.txt`. Turn TabFS on only while you need it.

### Intelligence

| Control | Effect |
|---|---|
| Enable intelligence | Off: every AI request fails with "disabled". |
| Anthropic (official) | Enter your API key and a model id ("List models" fills the choices). |
| Profiles table | Test connection (shows the endpoint's own error text), edit, remove, remove key. |
| Add or edit a custom endpoint | Name, base URL, wire format (OpenAI style or Anthropic style), model, key. HTTPS is required, except for this Mac (`127.0.0.1`, `localhost`). The preset "Ollama on this Mac" fills in `http://127.0.0.1:11434/v1`. |
| Chat profile | The endpoint for chat. |
| Embedding profile | The endpoint for memory's embeddings. OpenAI style only. |

- A key is sent to the browser once and never shown again; the page shows only "key set".
- If you change the host of a custom endpoint, its key is deleted. Enter it again.
- Endpoints that are not on this Mac are marked "(off this Mac)".

### Memory

| Control | Effect |
|---|---|
| Remember the pages I visit | Opens the memory store inside Caracol (the relate library) and indexes pages you stay on for 8 s or more. |
| Paused | Stops indexing. Search still works. |
| Never remember these sites | One host per line. Subdomains are included. |
| Forget this site / Forget this time range | Deletes those pages and visits from the store. Asks first. |
| Search | Search by meaning and by words, with an optional time range. |
| Re-embed | Appears after you change to an embedder that is not on this Mac. It re-computes all stored vectors, which can cost money at a paid endpoint. Asks first. |

Never stored: private windows, non-http(s) pages, denylisted sites, pages that failed,
login and OAuth pages, pages seen while paused.

Other programs can read the memory store without a password (like Chromium's own History
file). Agents read it with:
```
relate query --database "<profile>/Caracol/memory/graph" --read-only=live --mode jsonl "<Cypher>"
```

### Ask your memory (chrome://caracol/ask)

Type a question about pages you visited ("Ask your memory" on chrome://caracol). Caracol
searches memory, gives the best text extracts to your **chat profile** and streams the answer
with numbered links to the pages it used. Enter asks, Shift+Enter starts a new line, Stop ends
the answer. Needs intelligence and memory on. One question at a time; each question stands
alone (no conversation).

- The local model ("local") reads slowly: 3 extracts of 700 characters, and the first words can
  take a minute or more. Other profiles get 8 extracts of 1,200 characters.
- **A profile that is not on this Mac (Anthropic, a remote endpoint) receives your question and
  the page text of the extracts.** The page says so above the question box.
- **Previous questions:** completed answers (also "nothing found") are kept on this Mac, in this
  profile, newest first, the last 50: time, question, profile; open one for its answer and
  sources; "Ask again" puts the question back in the box; "Remove" deletes one, "Clear history"
  all. Stopped and failed asks are not kept. Memory's "Forget this site" also removes the
  answers that cite that site; "Forget this time range" (and forgetting all memory) removes every
  kept answer. Nothing is logged. Nothing is sent while intelligence is off. Not available in
  private windows.

#### Graph explorer

The right part of chrome://caracol/ask ("Memory graph") shows your memory as a graph. It needs
memory on (not intelligence) and reads only the memory store on this Mac.

| Do this | Result |
|---|---|
| Open the page, or "Sites" | The 200 sites with the most pages. A larger circle has more pages. |
| Double-click a site (or Enter in the list) | Its newest 100 pages appear around it. |
| Double-click a page | Pages near it by meaning (up to 12) and pages you visited just before or after it in the same tab (up to 12, arrows). |
| "Find pages" | A memory search; the hits go into the graph and the first is selected. |
| Ask a question | The question and its numbered sources are added and highlighted. Click "[n]" or open a previous question to show them again. |
| Select a node | The panel shows title, link (opens a new tab), site, last seen, visits; "Show related", "Open site", "Ask about this page", "Remove from view". |

- Drag the background to move, the wheel or a trackpad pinch (or + − Fit) to zoom; drag a node to
  pin it. Keyboard: Tab to the "In view" list, arrows to move, Enter to open, Delete to remove.
- At most 600 nodes; older nodes that are not pinned, selected or highlighted go first.
  "Clear view" starts again from the sites. The view is not saved.
- With an answer shown, the rest of the graph is dimmed. With "Reduce motion" on (macOS
  Accessibility), nothing glides: the graph jumps to its new layout.
- Pages without text vectors (title-only visits, or before re-embedding) show no "related" pages.
- Nothing is loaded from the network; titles and links are shown as text.

## 4. Where the data is, and how to delete it

`<profile>` is `~/Library/Application Support/Caracol/Default` (other profiles: `Profile 1`,
and so on). Quit Caracol before you delete files.

| Data | Location | Delete it |
|---|---|---|
| All browser data (profiles, history, cookies, passwords) | `~/Library/Application Support/Caracol/` | Delete the folder. |
| Caches | `~/Library/Caches/Caracol/` | Delete the folder. |
| Caracol data of a profile | `<profile>/Caracol/` | Delete the folder (deletes the memory store, the API keys and the FUSE mount point below). |
| Memory store | `<profile>/Caracol/memory/graph/` | On the page: Forget site or time range. All: turn memory off, quit, delete `<profile>/Caracol/memory/`. |
| API keys (encrypted) | `<profile>/Caracol/intelligence/keys.json` | On the page: Remove key. All: delete the file. |
| TabFS folder, File Provider | `~/Library/CloudStorage/Caracol-TabFS (Default)` (a local copy kept by macOS) | Set TabFS to Off, or quit Caracol: the folder and its copy are deleted. After a crash it stays until the next start. |
| TabFS mount point, FUSE backends | `<profile>/Caracol/tabfs/mnt` | Set TabFS to Off. A stale mount: `sudo umount -f "<profile>/Caracol/tabfs/mnt"`. |
| Endpoint profiles, switches, denylist | `<profile>/Preferences` (keys `caracol.*`) | Delete the profile, or change them on the page. |
| Encryption key for cookies, passwords and API keys | Login keychain, item "Caracol Safe Storage" (account "Caracol") | `security delete-generic-password -s "Caracol Safe Storage"`. Without it, the saved passwords, cookies and API keys cannot be read; delete them too. |
| App settings (macOS) | Preferences domain `<BUNDLE_ID>` (caracol.conf) | `defaults delete <BUNDLE_ID>` |
| Models (later) and logs | `~/Library/Application Support/Caracol/Caracol/` | Delete the folder. |

Caracol shares no data with the stock Chromium app. Two system folders still have Chromium's
name and are read only: `/Library/Application Support/Chromium/NativeMessagingHosts` and
`/Library/Application Support/Chromium/Chromium Initial Preferences`.

## 5. Known limits and risks

### TabFS on File Provider (the default)

The live check is `tests/live/12_fileprovider.py`.

How it works: macOS (`fileproviderd`) keeps a local copy of the folder. Caracol's extension
(`CaracolFileProvider.appex`, sandboxed) fills it from the browser over an Apple XPC connection.
There is no socket file and no server. Each end checks the other's code signature (same team,
and the exact app or extension identifier); macOS refuses every other process. If the
connection breaks, the browser connects again (after 1, 2, 4 … 30 s) and drops the open files of
the old connection; meanwhile the folder answers "server unreachable". The browser's access
rules (Off, Read only, Read and write, Allow scripts) apply to every request from the extension,
as for the FUSE helper.

- **Privacy of the local copy.** Files that a program has read (for example `text.txt` of a
  tab) stay on disk in the copy while TabFS is on. Caracol deletes the whole copy when you set
  TabFS to Off, change the backend, or quit Caracol normally. After a crash, a forced quit,
  logout or shutdown, the copy stays until the next start of Caracol (any mode). Spotlight
  indexes the names of the files (tab titles appear as names under `tabs/by-title/`), not their
  content.
  The extension keeps its list of file names (tab titles) in memory only.
- **Changes show within about 5 s.** A tab title, URL, load or tab list change marks the folder
  of that tab; macOS then asks the extension again. A page that changes its text without a
  navigation, a title change or a load keeps the old `text.txt` in the copy until the next such
  event.
- **Writes are sent after the file is closed.** `echo URL > url.txt` returns at once; the tab
  navigates a moment later. A write that the browser refuses (for example in Read only mode) is
  undone in the folder: the file shows the browser's content again.
- **First use:** macOS can ask you to switch Caracol on under System Settings → General →
  Login Items & Extensions → File Providers.
- **Needs a signed build.** An unsigned or ad-hoc signed app cannot pass the signature check;
  the status says "File Provider needs a signed build".
- Names that start with `._` and `.DS_Store` files stay local and are never sent to the browser.
- Large files (screenshots) are read in pieces of 512 KiB; a file over 64 MiB gives an error.

### The FUSE warning

A development Mac reset twice on 2026-12-07 while a test used a fresh FUSE-T mount. The cause
is not known: it can be the Mac's hardware, the kernel NFS client, or the test's rate of
mounts. The FUSE backends are optional (`BUILD_FUSE=1`) and not tested since. Prefer File
Provider; try FUSE on a Mac where a reset costs nothing.

### How to compare the three backends

Use one Caracol, one profile, and change only the backend on `chrome://caracol`. Do the FUSE
runs on a spare Mac (see the FUSE warning).

| Measure | How |
|---|---|
| Works at all | `ls`, `cat title.txt`, `echo URL > url.txt` in Read and write mode, an `evals/` script. |
| Freshness | Change a tab title; time until `cat title.txt` shows it (limit 5 s). |
| Read-only safety | In Read only mode a write to `url.txt` changes nothing in the browser. |
| Privacy | A private window never appears; what stays on disk after Off and after quit. |
| Clean exit | After quit: no folder (File Provider), no mount in `/sbin/mount` (FUSE). |
| System risk | Kernel log during the run (`log show --last 5m --predicate 'process == "kernel"'`). |

The live checks: `12_fileprovider.py` (File Provider), `06_tabfs.py` and `09_tabfs_scripts.py`
(FUSE-T; the same steps apply to macFUSE).

### TabFS and FUSE-T

- **FUSE-T must be installed** (version 1.2.9 tested). The mount helper starts FUSE-T's NFS
  server (`/usr/local/bin/go-nfsv4`). Without FUSE-T, TabFS stays off and the status says why.
- **The mount is an NFS server on a loopback TCP port** (52100, or the next free port). Whether
  another user account on this Mac can connect to it is not tested.
- **Stale mounts need sudo.** If the helper dies before its unmount ends, a dead mount stays.
  `ls` on it hangs, and only `sudo umount -f <dir>` removes it. Later mounts on the same port can
  hang until then. Caracol never kills the helper (it waits and shows "stuck"), and it reports
  a dead mount at start instead of mounting over it.
- **File sizes and times can be old.** The macOS NFS client caches attributes for up to 60 s
  (a FUSE-T bug: `noacc` instead of `noac`). The helper asks for a 1 s cache
  (`attrcache-timeout=1`); this is not yet proven on a live mount. A stale size can cut `cat`.
- **The first live mount tests have not run** (stale mounts from early tests must be removed
  with sudo first).
- **Scripts run when you close the file.** Write JavaScript to `evals/<name>.js`, close it, then
  read `evals/<name>.js.result`. A result is in memory only and goes when the tab closes.
- **The `debugger/` folder attaches DevTools** to its tab until 30 s after the last request;
  Chromium can show its "is being debugged" bar meanwhile. Tools that walk the whole mount
  (`find`, Spotlight, backups) touch every tab: keep the mount out of them.
- **Claude routes** (`/claude/...`) read claude.ai's private web API from your open claude.ai
  tab. They break when claude.ai changes. Only frames on exactly `https://claude.ai` are used.

### Memory

- RAM: the relate library holds the whole graph in the browser's memory, about 160 MB per
  1,000 pages (76 MB measured for 406 pages). The store is
  capped at 15,000 pages and 15,000 text chunks (budget about 500 MB). Older data goes first;
  chunk text after 90 days, pages after 365 days.
- **Embedder rule:** memory stores the first 256 dimensions of each embedding. Models made for
  this (EmbeddingGemma, `text-embedding-3-*`, nomic-embed-text v1.5) work well; others give
  poorer search. Without an embedder, search uses words only.
- With an embedding endpoint that is **not on this Mac**, the text of every page you stay on for
  8 s goes to that endpoint.
- The page URL is stored with a cleaned query string (tracking and secret-like parameters are
  removed by name; an unusual secret name can stay).

### Intelligence

- **The local model** runs in its own Caracol utility process (not sandboxed: it needs Metal
  and the model files). The process starts with the first `local` or `local-embed` request and
  exits 5 minutes after the last one, which frees its GPU memory. If it crashes, pending requests
  fail and the next request starts it again; memory search then uses words only.
- **`chrome://net-export` captures show the Anthropic API key** (`x-api-key` is not hidden by
  Chromium's network log). Do not share such a capture.
- The Anthropic API version header (`anthropic-version`) is not yet proven with a real key; test
  one request before you rely on it.
- A custom HTTPS endpoint on a private network host is allowed without a warning.
- The keys file is encrypted with the "Caracol Safe Storage" key; the first use can show a
  keychain prompt.

### Other

- The app icon and the product logos are Caracol's. To change them, replace
  `branding/caracol-icon-source.png` (a square PNG, 1024 px or more is best) and run
  `branding/make-icons.sh`. Still Chromium's: the vector logos (`product_logo.svg`,
  `product_logo_animation.svg`), the logo-with-name images and the monochrome menu-bar icon.
- Other languages show English for the renamed strings (their translations no longer match).
- The client hint header `Sec-CH-UA` still says "Chromium" (on purpose, for web compatibility).

## 6. If you distribute this app

Read `licenses/NOTICE.md` first. In short:

1. **AGPL and GPL.** Caracol's code is AGPL-3.0-or-later; the TabFS-derived files are
   GPL-3.0-or-later. Offer the complete corresponding source (this repository at the commit you
   built, and the Chromium tag) to every recipient, and to every user who interacts with a
   modified version over a network.
2. **FUSE-T.** Only with `BUILD_FUSE=1`. `caracol_tabfs` links FUSE-T statically. The FUSE-T
   binary distribution is free for **non-commercial** use only; its libfuse part is LGPL, so
   recipients must be able to relink the helper. **macFUSE**: never bundle it or install it for
   the user. **File Provider** is part of macOS and needs no extra licence.
3. **relate.** Keep `relate-LICENSE.txt` and `relate-THIRDPARTY-NOTICES.md`. The crates inside
   `libcaracol_llm.dylib` are not yet listed (`rust/caracol_llm_ffi/Cargo.lock` names them).
4. **Bundle ID and signing.** Use a bundle ID that you own. A development signature works on
   the Macs in its provisioning profile only. Other Macs need a Developer ID signature and
   notarization. Touch ID passkeys need a provisioning profile with the keychain group for that ID.
5. **Names and marks.** "Chromium" text and some Chromium logos remain (section 5). Check them.
6. **Chromium's own licences** are in `chrome://credits`; keep them.
