# Live acceptance checks

Owner: `verify`. These scripts start the packaged app with a new temporary profile, drive it
through the DevTools protocol, and print `PASS` / `FAIL` / `SKIP` for each check. A script exits
non-zero if a check failed. Python standard library and system tools only.

```
./run_all.sh                      # 01-05 and 12 on the newest dist/*.app (stop rule: no FUSE checks)
./run_all.sh 01 03                # some of them
CARACOL_APP=/path/Caracol.app ./04_intelligence.py
./dryrun_stock.py                 # the driver itself, against the stock .34 app
```

| Script | What it proves | Plan line | Needs | Time |
|---|---|---|---|---|
| `01_smoke.py` | The app starts; `chrome://caracol` loads; feature on; every capability off; no helper, no mount, no file under `<profile>/Caracol`. | Phase 1 Verify | | 10 s |
| `02_flag_off.py` | With `--disable-features=Caracol` and prefs that ask for everything: no page, no helper, no mount, no folder. | Acceptance 5 | | 15 s |
| `03_settings.py` | Each of the 19 page messages rejects bad input (117 cases for 17 messages; the 2 without input must answer); the state stays that of a new profile. | Review of the control surface | | 30 s |
| `04_intelligence.py` | Custom OpenAI-style profile on Ollama: model list, one streamed chat, one embedding, endpoint error text, dead endpoint; the key is in no page answer and in no file of the user data dir. | Phase 5 Verify, acceptance 4 (in part) | Ollama with `phi4-mini`, `nomic-embed-text` | 1 min |
| `05_memory.py` | (Rewritten for train 6, written, not run: relate runs in the browser as a C library. No `relate` process and no new listening port while memory runs; the store opens and searches; the outside reader `~/.local/bin/relate --read-only=live` sees a page that arrives while the browser holds the store; after memory is turned off an outside writable open works.) Eight local pages indexed after the dwell; keyword, paraphrase and time-filter search; a private window, a denylisted host, a login path and a paused page leave nothing; forget site; store read from outside with `relate --read-only=live`. From train 4 (written, not run): the graph model: CAME_FROM for a link in the same tab and for a link in a new tab, none for typed and back/forward, NEXT in the tab's order, a short visit as Visit + Page without chunks, short visits to excluded pages leave nothing. | Phase 7 Verify, acceptance 3 (small) | `~/.local/bin/relate` (outside reader); Ollama for the paraphrase | 2 min |
| `06_tabfs.py` | The mount lists live tabs; `read_only` blocks every write; `read_write` navigates through `url.txt` and refuses `file:`, `javascript:`, `chrome:`; script folders stay hidden; private tabs never appear; mode off unmounts. | Phase 2 and 3 Verify, acceptance 2 | FUSE-T; **no FUSE-T mount before the start** | 1 min |
| `07_nfs_exposure.py` | The NFS server of the mount: bound to loopback only? Can a second process of the same user mount it again and read tabs? Prints the commands for the test with another user. | Review note N6 | as 06 | 1 min |

## Check 12: TabFS on File Provider over XPC (rewritten 2026-12-07 for the unified plan, not run yet)

`./12_fileprovider.py` mounts nothing. The browser and the extension talk over XPC (no socket);
each end checks the other's code signature. Run it in a window that `lead` opens, with no other
Caracol running (it SKIPs otherwise: another app copy registers the same extension ID). `run_all.sh` runs it after 01–05. Every step has a time limit and fsync'd journal lines
before and after it (`results/12_fileprovider.journal`); file operations run in child processes
with a 10 s limit (`tabfs_live.run`).

| Step | What it proves |
|---|---|
| preflight | No FUSE or NFS mount before the start (else SKIP); the app has `PlugIns/CaracolFileProvider.appex`; `pluginkit` lists that copy. |
| start | `caracolSetTabFsBackend("fileprovider")` accepted; status row `Backend` = `fileprovider`. |
| read_only | The status `Path` is under `~/Library/CloudStorage` and exists; no `caracol_tabfs` process; `ls tabs/by-id` finds the tab; `cat title.txt` = the tab title; a title change shows within 5 s. |
| read_only write | `echo URL > url.txt` does not navigate (judged in the browser); `url.txt` shows the tab's URL again; a `touch`ed file does not stay (no ghost). |
| transport | The status has no "needs a signed build" error; no socket file in the app-group container or the profile (Chromium's own `SingletonSocket` link excepted); no `relate` or `caracol_llm` process and no such program in `Helpers/` (success criterion 2). |
| extension killed | SIGKILL to this copy's extension; a new tab title shows in `title.txt` within 30 s (relaunch, reconnect with back-off, working set signalled). SKIP if no process of this copy runs. |
| read_write | `url.txt` becomes writable after the mode change (review D1); `echo URL > url.txt` navigates within 5 s. |
| scripts on | `evals/` listed; `evals/fp.js` = `6 * 7` gives `fp.js.result` = `42` within 5 s. |
| mode off | The folder and the status path go away; Spotlight hits printed (information). |
| quit | Mode on again, `Browser.close`: the folder goes away; no `listings-*` cache (page titles) is left in the extension's container (review X3). |
| every step | `/sbin/mount` shows no FUSE or NFS line; the private tab is in no listing (five points). |

Not proven by this check: that XPC refuses a client with another signature (a Python harness
cannot open the anonymous listener; the code review covers `setCodeSigningRequirement:` on both
ends), and the handle release on disconnect (unit test `tabfs_connection_handles_unittest`).

macOS may ask once whether the Terminal may "access data from other apps" (the app-group
folder; the socket search is then a SKIP) or ask to switch the File Provider on in System
Settings → General → Login Items & Extensions. The check prints the hint when the path does not
appear.

## Checks written after the reset of 2026-12-07 (not run yet)

Each line is one run. Run them alone, in this order, with nothing else running, and look at
the kernel log for NFS messages between runs (docs/MANUAL.md, "The FUSE warning").
Every step is written with `fsync` to `results/<check>.journal` before it starts; after a
machine reset the last line of the journal names the step that was running.

| Order | Run | What it proves |
|---|---|---|
| 1 | `./06_tabfs.py` | Canary: the mount path works on the clean machine. |
| 2 | `./09_tabfs_scripts.py A` | `evals` (result, runs once at close, 97 KiB script in pieces), `watches`, `inputs` (password field unreachable), `debugger/scripts` and `resources`. |
| 3 | `./09_tabfs_scripts.py B` | `extensions`: list, and `enabled` read and write. |
| 4 | `./09_tabfs_scripts.py C` | `visible-tab.png` is a real PNG (headless; once headed if that gives an error). |
| 5 | `./09_tabfs_scripts.py D` | The five `control` commands and one that is not allowed; script switch off hides the script paths again. |
| 6 | ~~`./10_helper_lifecycle.py relate`~~ | **Obsolete from train 6:** relate runs inside the browser (no `relate serve`). Only for builds before train 6. |
| 7 | `./10_helper_lifecycle.py helper` | TabFS helper gets SIGTERM while mounted: restarted, mount works, one process, no dead mount. |
| 8 | `./10_helper_lifecycle.py stuck` | Mode off while a shell has its cwd in the mount: "stopping", then "stuck", nothing killed; clears when the shell leaves. |
| 9 | `./11_browser_death.py sigterm` | Browser SIGTERM while mounted: helper unmounts and exits within 15 s. |
| 10 | `./11_browser_death.py sigkill` | The same with SIGKILL. **Last and once**: it can leave a dead mount; read the script's head first. |

`run_all.sh` does not run 09, 10 or 11 by default.

## Environment

| Variable | Meaning |
|---|---|
| `CARACOL_APP` | The `.app` to test. Default: the newest `dist/*.app`. |
| `CARACOL_HEADED=1` | Show windows. Default is `--headless=new`. Use it if tabs are not listed or pages are not indexed headless. |
| `CARACOL_KEEP=1` | Keep the temporary profile (its path is printed). |
| `CARACOL_MOCK_KEYCHAIN=1` | Start with `--use-mock-keychain`. The "Caracol Safe Storage" key is one item per macOS user. If a build with another signature made it, macOS asks the user and a headless run waits. |
| `OLLAMA`, `CHAT_MODEL`, `EMBED_MODEL` | Defaults `http://127.0.0.1:11434`, `phi4-mini`, `nomic-embed-text`. |
| `CARACOL_KEEP_MOUNT=1` | `07` only: keep the mount up until Return is pressed (for the test with another user). |
| `14_ask.py` | chrome://caracol/ask: three local pages indexed; a question answered by `phi4-mini` from memory extracts: text events, the fact in the answer, the source page linked; Stop ends a long answer within 2 s; bad input refused; memory off and intelligence off said on the page; previous questions: listed after a reload and after a restart, stopped/failed asks not kept, Clear history empties list and pref, forget site and forget range empty it; with the history cleared no question in any file. Optional: `CARACOL_ASK_LOCAL=1` (local model, up to 6 min), `ANTHROPIC_KEY` (Anthropic profile, off-this-Mac line, key removed and in no file). Page harness without a build: `harness/ask/run.py`. | Owner request 2026-12-11 | Ollama with `phi4-mini` and `nomic-embed-text` (or `CARACOL_LLM_MODELS` for local-embed) | 2 min (+6 local) |
| `15_graph.py` | The graph explorer on chrome://caracol/ask: four local pages visited with dwell (ferry → orchid → glacier by link clicks in one tab, fares in its own tab); the overview shows the site `127.0.0.1` with its 4 pages; opening the site lists them; opening the ferry page adds the orchid page (visited next, nav edge, glacier not linked) and, with embeddings, the fares page as the closest related page; with `phi4-mini` an answer highlights its source node in view; bad input and an unknown page are rejected; memory off shows the error with Retry; Clear view changes nothing in the profile (memory store files, Caracol prefs, overview, ask history); the ask page loads only chrome:// URLs. All bad-input cases are in 03. Page harness without a build: `harness/ask/run.py` (fixture from the published sample graph). | Owner request 2026-12-11, contracts/graph_explorer.md | Ollama with `nomic-embed-text` (or `CARACOL_LLM_MODELS`) for related; `phi4-mini` for the answer (else SKIP) | 2 min |

## Safety rules for the mount checks (`tabfs_live.py`)

A dead FUSE-T mount needs `sudo umount -f`, and every command that touches it hangs.

1. `06` and `07` do not start while `/sbin/mount` shows a `fuse-t:` line. They print the `sudo`
   command for the owner and SKIP. They never stat a mount point to find out.
2. Every file operation on the mount runs in a child process with a 10 s limit. A child that
   passes the limit is not killed and not waited for. The check stops, prints `STOPPED`, and
   leaves the browser running so that the helper can still unmount. Do not kill it.
3. A write is judged by its effect in the browser (read through DevTools). The error code is
   printed as information: the macOS NFS client can report a refused write at `close`, or not.
4. The browser is closed with `Browser.close`, then SIGTERM, never SIGKILL.
5. The temporary profile is deleted only when nothing is mounted inside it.

## Files

- `cdp.py`: launcher, WebSocket client, DevTools sessions, `Settings` (the `chrome://caracol`
  tab; messages go through the page's own `sendWithPromise`), `Report`, a small page server.
- `tabfs_live.py`: the mount rules above.
- `results/`: logs of `run_all.sh` (not in git).

## Results (2026-12-07)

| Check | Train 1 app | Train 2 app |
|---|---|---|
| 01 smoke | 21 PASS | 21 PASS |
| 02 flag off | 11 PASS | 11 PASS |
| 03 settings | 25 PASS | 25 PASS |
| 04 intelligence | 19 PASS | 19 PASS |
| 05 memory | 32 PASS | 32 PASS |
| 06 tabfs | 37 PASS, 1 FAIL | 38 PASS, 1 FAIL |
| 07 nfs exposure | stopped by a harness fault (fixed) | 10 PASS |

- The one FAIL in 06 is a product defect: the TabFS root lists `memory` while memory is off
  (owner `memory`; fixed in the source for the next train; not yet run again).
- 06 and 07 ran beside one dead FUSE-T mount with `CARACOL_ALLOW_DEAD_MOUNT=1`. That switch
  needs a process that holds 127.0.0.1:52100, so that the new NFS server takes the next port.
- 07: the server listens on 127.0.0.1 only. A second mount of the export by the same user did
  not complete (`mount_nfs: ... Operation timed out` after 135 s; nothing mounted). The test
  with another user is printed for the owner and was not run.
- All runs used `CARACOL_MOCK_KEYCHAIN=1` and `--headless=new`.

## What the checks do not prove

- Access to the NFS port by another user, or by a program that speaks NFS without a kernel mount.
- The real keychain path (mock keychain was used).
- The Anthropic default profile and an Anthropic-format custom profile with a real key; the
  local model.
- Script routes with the script switch on (`evals`, `watches`, `debugger`), `inputs`,
  `extensions`, the Claude routes, `visible-tab.png`.
- A helper or browser crash while mounted; a supervisor restart.
- Memory at real size (acceptance item 3: one hour of browsing).
- `dryrun_stock.py` proves the driver itself on the stock .34 app (12 of 12).
