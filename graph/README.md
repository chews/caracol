# Sample memory graph

This folder holds a real Caracol memory graph, as an example and as test data.
It is a [relate](https://github.com/relatedb/relate) v1.5.0 directory store, the
same store that Caracol writes for a profile.

| Item | Count |
|---|---|
| Pages (`:Page`) | 4,721 |
| Text chunks (`:Chunk`), each with a vector | 23,765 |
| Sites (`:Site`) | 805 |
| Visits (`:Visit`) | 5,607 |
| Size | 113 MB restored, 89 MB as two archive parts |

## Restore it

```bash
scripts/restore-graph.sh                 # into graph/store/graph
relate query --read-only=live --database graph/store/graph \
  'MATCH (p:Page) RETURN p.title, p.url LIMIT 10'
```

To use it in Caracol, restore it into a profile while Caracol is closed, then
turn on Memory at `chrome://caracol` and search:

```bash
scripts/restore-graph.sh "<user data dir>/Default/Caracol/memory"
```

Search by meaning needs the embedder that made the vectors (below). Full-text
search works without it.

## What is in it

```
(:Visit)-[:OF]->(:Page)-[:ON_SITE]->(:Site)
(:Visit)-[:IN_SESSION]->(:Session)
(:Page)-[:HAS_CHUNK]->(:Chunk)
```

| Label | Properties |
|---|---|
| `Page` | `url`, `title`, `hash`, `textLen`, `firstSeen`, `lastSeen`, `capturedAt` |
| `Chunk` | `id`, `n`, `text`, `at`, `hash`, `embedding` (256 float32 values) |
| `Site` | `host` |
| `Visit` | `id`, `at`, `transition`, `dwellMs` |

Indexes: full-text on `Chunk.text` and `Page.title`, a vector index on
`Chunk.embedding`, range indexes on the keys. `docs/contracts/memory_store.md`
has the full contract.

- **Text:** up to 6 chunks of about 1,200 characters for each page.
- **Vectors:** EmbeddingGemma 300M (`embeddinggemma:300m-bf16`) through Caracol's
  built-in embedder, with the prompt `title: <title> | text: <chunk>`. The first
  256 of the 768 values are kept and normalised.
- **Times:** `at`, `firstSeen` and `lastSeen` are the times of the crawl or the
  import (December 2026). They are not the times of the original visits.

## How it was made

1. The page list came from one person's browser history (Chromium and Safari).
2. Caracol visited each public page again in a new profile, with no cookies and
   no logins, and its memory indexed the text. So the text is what any visitor
   sees. `tests/live/13_history_crawl.py` is the crawler.
3. Hacker News items came from the official Hacker News API
   (`tools/hn-import.py`), written in the same shape as browser pages.

## What is published, and what was removed

The list of pages shows what one person read. To limit that, the published copy
keeps only technical reading:

- Hacker News items and their comment threads.
- GitHub repositories and gists.
- Pages on sites that a Hacker News story in the history links to (news, blogs,
  documentation). For large platforms (YouTube, X, Reddit, Wikipedia and similar),
  only the exact pages that a Hacker News story links to.

All other pages were removed, among them: sites that need a login, private apps,
account and order pages, maps and travel, wallets and transactions, health,
legal, government, jobs, banking, shopping, adult sites, phone-number and
domain-owner lookups, and URLs with tracking parameters. Any chunk of text that
contains an email address, a phone number or a wallet address was removed too.
The store was then rebuilt (`relate clone`), so the removed data is not in the
files.

A pattern scan of every string in the files finds no email address, phone number
or wallet address, and no secret key (one documentation page shows the header of a
key with the key itself left out). The scan cannot prove that no personal data is left.
If you find something that must not be here, open an issue.

## Rights in the content

- The **page text and titles** belong to their authors and publishers. They are
  here as short extracts for research, testing and demonstration of the memory
  feature. They are **not** covered by this repository's AGPL licence, and this
  repository gives you no right to republish them.
- Hacker News content comes from the public Hacker News API.
- The **vectors** were made with EmbeddingGemma; the Gemma terms of use apply to
  the model (`licenses/`).
- A rights holder who wants a page removed can open an issue.
