# Caracol

Caracol is a macOS web browser built on Chromium 159 (tag `159.0.8154.59`). It is
stock Chromium with proprietary codecs and Touch ID passkeys, plus three
additions:

| Addition | What it does | Where it runs |
|---|---|---|
| **Memory** | Remembers the pages you read in a local graph store, so you can find a page by meaning, words or time. | [relate](https://github.com/relatedb/relate), embedded in the browser process |
| **Intelligence** | One place for AI endpoints: Anthropic, any OpenAI- or Anthropic-style endpoint, Ollama, or a local model on this Mac. | The local model runs in a Chromium utility process that exits when idle |
| **TabFS** | Your tabs, windows and page content as files in a Finder folder. | A File Provider extension that talks to the browser over XPC |

`chrome://caracol/ask` puts them together: ask a question about the pages you read, get an
answer with its sources (from the local model or your own endpoint), and explore the memory
as a graph of sites, pages and related pages.

![The memory graph on chrome://caracol/ask](docs/img/graph-explorer-answer.png)

Each addition is **off by default**. Turn it on at `chrome://caracol`. Start the
app with `--disable-features=Caracol` and no Caracol code runs at all.

This repository holds no Chromium source. It holds a patch series and the
scripts that turn a clean Chromium checkout into `Caracol.app`.

```
chromium.version ──► scripts/fetch-chromium.sh ──► clean Chromium at the tag
patches/*.patch  ──► scripts/apply-patches.sh  ──► branch caracol
deps.conf        ──► scripts/build-deps.sh     ──► librelate_ffi, libcaracol_llm
                     scripts/build.sh          ──► dist/Caracol.app (signed, tested)
```

## Requirements

- A Mac with Apple silicon, macOS 13 or later
- Full Xcode (not only the command line tools): `sudo xcode-select -s /Applications/Xcode.app`
- About 100 GB of free disk (APFS) for the checkout and one build
- [depot_tools](https://chromium.googlesource.com/chromium/tools/depot_tools.git)
  (`scripts/fetch-chromium.sh` clones it when `gclient` is not on `PATH`)
- Rust stable from [rustup](https://rustup.rs) (cargo builds the two libraries)
- 16 GB RAM or more. Use about one compile job per 2.5 GB of RAM (`JOBS`).

## Quick start

```
cp caracol.conf.example caracol.conf   # edit CHROMIUM_SRC, BUNDLE_ID, TEAM_ID
scripts/build.sh
open dist/Caracol.app
```

`scripts/build.sh` does every step:

1. Fetches Chromium when `CHROMIUM_SRC` does not exist (`scripts/fetch-chromium.sh`;
   hours, about 30 GB).
2. Makes branch `caracol` = the tag + `patches/*.patch` (`git am --3way`). When the
   branch already has the patches, nothing changes.
3. Writes `BUNDLE_ID` and `TEAM_ID` into `chrome/app/theme/chromium/BRANDING`
   (only when they differ, so an unchanged build stays incremental).
4. Writes `out/Release/args.gn` when it is missing (arm64, release, proprietary
   codecs, no symbols), then `gn gen`.
5. Builds `librelate_ffi.dylib` (relate at `RELATE_TAG`) and `libcaracol_llm.dylib`
   (`rust/caracol_llm_ffi`) with cargo, and runs their tests
   (`scripts/build-deps.sh`).
6. `autoninja chrome caracol_unittests`. A first build takes many hours; later
   builds are incremental.
7. Packages `dist/Caracol.app`: the two libraries in the framework's
   `Libraries/`, `CaracolFileProvider.appex` in `Contents/PlugIns/`, the licences
   in `Contents/Resources/CaracolLicenses/`, and the FUSE helpers when
   `BUILD_FUSE=1`.
8. Signs the app (`scripts/sign.sh`) and runs `caracol_unittests`.

Options: `--src DIR` (Chromium's `src`), `--skip-deps` (keep the built libraries),
`--no-sign`, `--jobs N`. Run one build at a time.

## Configuration

`caracol.conf` (copy of [caracol.conf.example](caracol.conf.example), not committed):

| Key | Default | Meaning |
|---|---|---|
| `CHROMIUM_SRC` | `$HOME/chromium/src` | Chromium checkout (gclient's `src` folder) |
| `DEPOT_TOOLS` | next to the checkout | Used when `gclient` is not on `PATH` |
| `BUNDLE_ID` | `com.example.Caracol` | Bundle ID; use one that you own. The extension is `<BUNDLE_ID>.FileProvider`. |
| `TEAM_ID` | empty | Apple team ID. Empty means an ad-hoc signature. |
| `SIGN_PROFILE` | newest wildcard profile from Xcode | Provisioning profile |
| `JOBS` | `6` | Compile jobs |
| `BUILD_FUSE` | `0` | `1` builds the optional FUSE-T/macFUSE TabFS helpers (`helpers/tabfs`) |
| `DEPS_DIR` | `.deps` | relate clone and cargo target folder |

[deps.conf](deps.conf) pins the sources that are fetched at build time: relate
`v1.5.0` and rullama-framework at a reviewed commit.

## Signing

| Signature | Browser, memory, local model | Touch ID passkeys | TabFS (File Provider) |
|---|---|---|---|
| Ad-hoc (`TEAM_ID` empty) | work | no | shows "File Provider needs a signed build" |
| Apple team + wildcard profile | work | yes | works |

The File Provider extension and the browser check each other's code signature
on their XPC connection (same team, exact identifier). So TabFS needs a real
Apple team signature. You need:

1. An Apple Development (or Developer ID) certificate in your login keychain.
   Xcode → Settings → Accounts makes one.
2. A **wildcard** provisioning profile (App ID `<TEAM_ID>.*`, Xcode's "Team
   Provisioning Profile"), because the extension has its own App ID
   `<TEAM_ID>.<BUNDLE_ID>.FileProvider`. The profile must include this Mac.
   `scripts/sign.sh` takes the newest one that Xcode downloaded, or `SIGN_PROFILE`.
3. `TEAM_ID` and `BUNDLE_ID` in `caracol.conf` **before** the build: Chromium
   compiles the keychain group `<TEAM_ID>.<BUNDLE_ID>.webauthn` and the app group
   into the app.

A development signature runs on the Macs in the profile only. To give the app to
other people you also need a Developer ID signature and notarization.

## Maintaining the patches

The patches are the source of truth. Branch `caracol` in the Chromium checkout
is made from them.

| Task | Command |
|---|---|
| Change Caracol's code | Edit and commit on branch `caracol` (amend or fix up the right commit), then `scripts/export-patches.sh` |
| Move to a new Chromium version | `scripts/rebase.sh 160.0.1234.56` |
| Make the branch again from `patches/` | `scripts/apply-patches.sh` |

`scripts/rebase.sh NEW_TAG` checks out the new tag, runs `gclient sync`, and
applies the patches with `git am --3way`. If a patch does not apply, it stops and
prints the steps: fix the conflicts, `git am --continue`, write the tag to
`chromium.version`, `scripts/export-patches.sh`. On success it does the last two
steps itself.

| Patch | Contents |
|---|---|
| 0001 | Product name Caracol in strings, Info.plist and BRANDING; icons |
| 0002 | Keychain item "Caracol Safe Storage" |
| 0003 | Caracol core: feature flag, prefs, `chrome://caracol`, start-up and tab hooks |
| 0004 | TabFS: File Provider extension, XPC, routes (GPL-3.0-or-later code from TabFS) |
| 0005 | Memory graph: relate in the browser process |
| 0006 | Intelligence: provider profiles, local model utility process |

## Repository layout

| Path | Contents |
|---|---|
| `patches/` | The patch series against the tag (git format-patch) |
| `scripts/` | Fetch, apply, build, sign, rebase, export |
| `rust/caracol_llm_ffi/` | The local model as a C library (rullama engine) |
| `helpers/tabfs/` | Optional FUSE-T/macFUSE TabFS helper (GPL-3.0-or-later) |
| `branding/` | Icon source and `make-icons.sh` |
| `docs/MANUAL.md` | User manual: switches, data locations, limits |
| `docs/contracts/` | Design notes written during development (some refer to lab material that is not published) |
| `tests/` | Live acceptance checks for a built app (`tests/live/README.md`) |
| `tools/` | History export, filter and the Hacker News importer for a memory graph |
| `graph/` | A sample memory graph: 4,721 pages, 23,765 chunks with vectors ([graph/README.md](graph/README.md)) |
| `licenses/` | Licence texts and [NOTICE.md](licenses/NOTICE.md) |

## Licence

- Our patches and sources: **AGPL-3.0-or-later** ([LICENSE](LICENSE)).
- Files derived from [TabFS](https://github.com/osnr/TabFS): GPL-3.0-or-later,
  combined with the AGPL code as section 13 of both licences permits.
- Chromium: BSD-3-Clause and others (`chrome://credits`).
- relate (fetched and built from tag v1.5.0) and rullama-framework (fetched at a
  pinned commit): Apache-2.0.
- FUSE-T and macFUSE are not bundled.
- The page text in the sample graph (`graph/`) belongs to its authors and
  publishers. It is not covered by the AGPL licence ([graph/README.md](graph/README.md)).

Details: [licenses/NOTICE.md](licenses/NOTICE.md).
