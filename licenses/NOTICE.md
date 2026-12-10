# Caracol: licences and third-party notices

Caracol is Chromium with the changes in this repository. build.sh copies this
folder into the app (`Contents/Resources/CaracolLicenses/`), with `LICENSE` as
`AGPL-3.0.txt`. Chromium's own licences are in `chrome://credits`.

| Part | Licence | Text |
|---|---|---|
| This repository: the patches in `patches/`, the scripts, `rust/caracol_llm_ffi`, the docs and tests (except as listed below) | GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later) | `../LICENSE` (`AGPL-3.0.txt` in the app) |
| Files derived from TabFS (`helpers/tabfs/`, and the TabFS route code in `chrome/browser/caracol/tabfs/` that patch 0004 adds) | GNU General Public License v3.0 or later (GPL-3.0-or-later) | `GPL-3.0.txt` |
| Chromium, the code that the patches change | BSD-3-Clause and others | `chrome://credits` |
| relate (`librelate_ffi.dylib`) | Apache-2.0 | `relate-LICENSE.txt`, `relate-THIRDPARTY-NOTICES.md` |
| rullama-framework (`rullama-engine`, in `libcaracol_llm.dylib`) | Apache-2.0 (published as MIT OR Apache-2.0) | `Apache-2.0.txt` |
| Frozen JSON (`helpers/tabfs/vendor/`) | Apache-2.0 | `Apache-2.0.txt` |
| FUSE-T, macFUSE | not bundled (see below) | `FUSE-T.txt`, `LGPL-2.1.txt` |
| Model weights | not bundled (see below) | `gemma4-e2b-LICENSE.txt`, `embeddinggemma-GEMMA-TERMS-OF-USE.txt` |

## AGPL and GPL together

The TabFS-derived files are GPL-3.0-or-later. They are combined with the
AGPL-3.0-or-later code in one program as section 13 of both licences permits:
each part keeps its own licence, and the AGPL's section 13 (network
interaction) applies to the combination.

## TabFS

`helpers/tabfs/caracol_tabfs.c` is derived from `fs/tabfs.c` of TabFS,
https://github.com/osnr/TabFS. Copyright (c) Omar Rizwan and the TabFS
contributors. Changes copyright 2026 The Caracol Authors. The C++ route table in
`chrome/browser/caracol/tabfs/` is a port of TabFS's routes and is also
GPL-3.0-or-later.

Frozen JSON (`helpers/tabfs/vendor/frozen.c`, `frozen.h`): Copyright (c)
2004-2013 Sergey Lyubka; Copyright (c) 2018 Cesanta Software Limited. Apache-2.0.

## relate

`librelate_ffi.dylib` (in the framework's `Libraries/`) is built from source by
`scripts/build-deps.sh`: https://github.com/relatedb/relate at tag v1.5.0 (the
`relate-ffi` crate, C ABI v2). Copyright 2026 Neo4j, Inc. Apache-2.0. The Rust
crates compiled into it are listed in `relate-THIRDPARTY-NOTICES.md`, as
published by relate.

## rullama-framework

`libcaracol_llm.dylib` (in the framework's `Libraries/`) is built from
`rust/caracol_llm_ffi`. It links `rullama-engine` 0.6.0 from
https://github.com/Brainwires/rullama-framework at commit
30458c1cd77e7252407f8aba03e7b0c8094d843d, fetched by cargo and used unchanged.
Copyright Brainwires. Used under Apache-2.0. The other crates it is built from
are listed in `rust/caracol_llm_ffi/Cargo.lock`; their licence texts are not
reproduced here yet.

## FUSE-T and macFUSE (not bundled)

The default TabFS backend is Apple's File Provider; it needs no extra software.
The optional FUSE helpers are built only with `BUILD_FUSE=1`:

- `caracol_tabfs` links FUSE-T (https://www.fuse-t.org/) statically. The FUSE-T
  binary distribution is free for non-commercial use only (`FUSE-T.txt`). Its
  libfuse part is LGPL-2.1 (`LGPL-2.1.txt`): recipients of a static link must be
  able to relink it. FUSE-T must be installed by the user.
- `caracol_tabfs_macfuse` links macFUSE's `libfuse` dynamically. macFUSE is never
  bundled; its licence forbids bundling with commercial software without
  permission.

## Model weights (not bundled)

The local model downloads its weights only when the user asks, into
`~/Library/Application Support/Caracol/Caracol/models/`:

- gemma4:e2b (chat), from registry.ollama.ai: Apache-2.0, as published with the
  model (`gemma4-e2b-LICENSE.txt`). Caracol stores a copy with its one BF16
  tensor converted to F16; that copy is a modified file.
- embeddinggemma:300m-bf16 (embeddings): Gemma is provided under and subject to
  the Gemma Terms of Use found at ai.google.dev/gemma/terms
  (`embeddinggemma-GEMMA-TERMS-OF-USE.txt`). Use is subject to the restrictions
  in its section 3.2 and the Gemma Prohibited Use Policy
  (ai.google.dev/gemma/prohibited_use_policy).
