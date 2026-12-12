# Contract: memory store (owner: `memory`)

Status: published 2026-12-07. Changes go through `lead`. `python3 helpers/memory-lab/contract_check.py` runs every statement below against a fresh store and asserts its effect (47 checks, all pass; §11 added 2026-12-11). Every statement and every HTTP shape
below was run against `relate 1.5.0` (`~/.local/bin/relate --version`) in
`helpers/memory-lab/` on 2026-12-07. Limits marked *(lab)* are replaced by measured values
when the lab reports (see §9).

Revised 2026-12-07 23:45 (`mem-lead`, approved by `lead`): §1 and §2 now describe the store inside
the browser (relate's C library); the HTTP API and `relate serve` launch are gone. The Cypher
of §4–§9 is unchanged.

## 1. The store inside the browser (unified plan, 2026-12-07; owner: `mem-lead`)

No relate process. `MemoryService` opens the store with relate's C library
(`librelate_ffi.dylib`, relate v1.5.0, C ABI v2, header `overlay/…/memory/relate/relate.h`) in
`memory_store_ffi.{h,cc}`, only when `kCaracol` is on **and** pref `caracol.memory.enabled` is
true; never for an off-the-record profile.

| Fact | Consequence |
|---|---|
| Store: `<GetProfileDataDir(profile)>/memory/graph`, opened writable with `relate_database_open`; created on first open. `<profile>/Caracol/memory/` is created 0700 first. | Same directory and format as the `relate serve` 1.5.0 stores of earlier builds: they open unchanged (checked 2026-12-07 on a copy of the 406-page live store: 407 pages, 1,805 chunks, full-text search OK). |
| One `relate_database` + one `relate_connection`, both owned by a `base::SequenceBound` core on MemoryService's MayBlock, SKIP_ON_SHUTDOWN sequence; they never leave it. Calls run one at a time in call order. | No parallel reads (the old HTTP client had them); a search waits behind a running write batch. |
| `relate_abi_version() == 2` checked at open; `relate_conn_set_statement_timeout(15000)`. | A slower statement is an error result; the connection stays usable. |
| Parameters through the typed `relate_params_*` builder (no JSON). Integral doubles ≤ 2^53 go in as integers (epoch ms), as the HTTP JSON did. | Statements and parameter shapes of §4–§9 are unchanged. |
| A writable open takes relate's exclusive flock on `.relate.writer`; `.relate.lock` is the store's identity marker (flock-shared). The OS frees both when the process dies. **Never delete them.** | A second writer fails to open; the browser then probes the flock and reports "the store is in use by another process". |
| Every commit is WAL-fsynced (durability `full`); relate checkpoints every 300 s on its own thread. Close does not checkpoint. | A browser crash or a skipped close at exit loses no commit; the next open replays the WAL. |
| The FFI has no open options. `RELATE_LOGICAL_GRAPH_SIZE_LIMIT` (env) is not set by the browser (setenv is unsafe in a threaded process). | No size backstop: the count caps of §9 are the bound (lead decision 2026-12-07). |

**Errors** (ADR-0502 shape `{code, gql_status, stage, retryable, message}`): a statement failure is
an error result (`relate_result_is_error`, read before any cell) → `StoreError{code, message}`. A
failed status call (open, connect, begin, commit, rollback, query outside the statement) fills the
caller-owned `error_json`. A failure outside `stage` compile/runtime (a poisoned handle, a caught
panic, or an error result with stage `internal`: relate's IO/storage failures; timeouts and write
conflicts are `runtime`) sets `StoreError::lost`: the service closes the store and opens it again with back-off
(1 s doubling to 60 s), state `failed` with the reason and "retry in N s" on chrome://caracol. A
failed open retries the same way. A store error never crashes the browser; nothing is deleted.

**Stale writer (upgrade from builds with `relate serve`).** Before each open, on the store
sequence: if `<profile>/Caracol/memory/relate.pid` names a live process whose executable is the
old bundled `Helpers/relate` and whose start time matches, it gets SIGTERM, up to 10 s, then
SIGKILL; the file is then deleted. relate's own lock files are not touched.

## 2. Calls (what `MemoryStoreFfi` offers)

| Call | relate C ABI |
|---|---|
| `Open(done)` | `relate_abi_version`, `relate_database_open`, `relate_connect_namespace(NULL)` (= `neo4j`), `relate_conn_set_statement_timeout` |
| `Run(statement, params, done)` (auto-commit) | `relate_params_*`, `relate_query_params`, value walker → `QueryResult{fields, rows}` |
| `RunTx(statements, params, done)` | `relate_conn_begin`, `relate_query_params` per statement with the same params, `relate_conn_commit` (bookmark freed); `relate_conn_rollback` on the first error |

Rows are positional `base::Value` lists like the HTTP API's `values`: strings, ints (doubles
beyond int range), doubles, bools, null, lists (vectors as lists), maps. Nodes, relationships,
paths, temporals and points come back as null: statements return scalars and maps only.
One statement per call. Every statement is an idempotent `MERGE`, so a failed batch is retried
whole.

## 3. Graph model

```
(Session)<-[:IN_SESSION]-(Visit)-[:OF]->(Page)-[:ON_SITE]->(Site)
                         │  ▲                │
                 [:NEXT] │  │ [:CAME_FROM]   └-[:HAS_CHUNK]->(Chunk)
                         ▼  │
                        (Visit)
(Meta {id:'memory'})   one node: schema and embedding facts
```

| Label | Key (unique) | Properties (types) |
|---|---|---|
| `Meta` | `id` = `'memory'` | `schemaVersion` int (=1), `embedModel` string, `embedDim` int, `createdAt` int |
| `Site` | `host` | host as in the URL, lower case, no port (`en.wikipedia.org`) |
| `Page` | `url` | `url` normalized (§3.1), `title`, `firstSeen`, `lastSeen` (visit times), `hash` (content hash of the stored chunks, absent = no chunks), `capturedAt` (time the chunks were made), `textLen` |
| `Visit` | `id` | `at` (start), `dwellMs` (visible time), `transition` (`link`,`typed`,`bookmark`,`generated`,`reload`,`form`,`back_forward`,`other`), `prevId`, `fromId` (ids behind NEXT / CAME_FROM, kept so edges form in any write order) |
| `Session` | `id` | `startedAt`, `lastAt`. One session = one browser window in one browser launch. |
| `Chunk` | `id` = `<pageId>:<n>` | `n` (0-based), `text`, `hash` (= page hash when made), `at` (= its page's `lastSeen`, copied for the vector filter), `embedding` (`VECTOR<FLOAT32>(embedDim)`) |

| Relationship | Meaning |
|---|---|
| `(Visit)-[:OF]->(Page)` | visit of page |
| `(Visit)-[:NEXT]->(Visit)` | the next visit in the same tab, in time order |
| `(Visit)-[:CAME_FROM]->(Visit)` | the visit of the page the user really came from (below) |
| `(Visit)-[:IN_SESSION]->(Session)` | |
| `(Page)-[:ON_SITE]->(Site)` | |
| `(Page)-[:HAS_CHUNK]->(Chunk)` | |

All times are epoch **milliseconds** (int). `Topic` nodes are out of scope until chunk search works.

**Which visits are stored** (lead decision 2026-12-07, after the real-site run). Every committed
primary-main-frame navigation that passes the exclusions (§10) is a Visit:
- visible for `kMinDwell` (8 s): its text is captured → Page with chunks, as before;
- left earlier (a **short visit**): stored when it ends → Visit + Page with URL and title, no
  chunks (an existing Page keeps its chunks and title). A short visit to an excluded page stores
  nothing, as before.

**CAME_FROM** (`CameFrom()` in `memory_policy.h`, unit-tested): the current visit of the tab whose
frame started the navigation (`NavigationHandle::GetInitiatorFrameToken`): the page in the same
tab for a link click, the opener tab for a link opened in a new tab (also with `noopener`). A
browser-started `link`/`form` navigation without an initiator (DevTools, a frame that is gone)
falls back to the page the tab showed. `typed`, `bookmark`, `generated`, `reload` and
`back_forward` have no CAME_FROM. An excluded page has no visit, so nothing comes from it.
**NEXT** links the stored visits of one tab in time order (it skips excluded pages).

### 3.1 Keys computed in the browser (pure code, unit-tested)

- `url`: `GURL` spec with ref (fragment), username and password removed. Only `http`/`https`.
  The query string is kept (video ids, item ids, searches identify pages) but cleaned
  (`CleanQuery`, lead decision C13 2026-12-07): tracking parameters are dropped (`utm_*`, `gclid`,
  `fbclid`, `mc_eid`, `mc_cid`, `msclkid`, `dclid`, `yclid`, `gbraid`, `wbraid`, `igshid`, `_ga`,
  `_gl`, `_hsenc`, `_hsmi`, `mkt_tok`, `oly_anon_id`, `oly_enc_id`), and so is every parameter whose
  name, or a part of the name split at `_` or `-`, is one of `access apikey auth code credential
  id_token jwt key magic otp password pwd secret session sid sig signature ticket token`, or whose
  name contains `token`, `secret`, `password`, `passwd`, `signature`, `credential` or `session`
  (case-insensitive; `X-Amz-Signature`, `session_id`, `api_key`, `accessToken`, `sessionId` go;
  `keyword`, `decode`, `monkey` stay). Side effect: pages that differ only in a dropped parameter
  (`?code=en` vs `?code=fr`) become one Page.
- `pageId`: first 16 hex chars of SHA-256(url).
- `hash`: first 32 hex chars of SHA-256 of the extracted text after whitespace collapse.
- `Visit.id`, `Session.id`: `base::Uuid::GenerateRandomV4()`.
- Embedding text (`PromptStyleFor`, lead decisions 2026-12-07), by the embedding profile's model
  id, case-insensitive:

  | Model id contains | Style | Document chunk | Query |
  |---|---|---|---|
  | `embeddinggemma` | `gemma` | `"title: " + (title or "none") + " | text: " + chunk` | `"task: search result | query: " + q` |
  | `nomic-embed` | `nomic` | `"search_document: " + chunk` | `"search_query: " + q` |
  | anything else | `plain` | `title + "\n" + chunk` (chunk alone without a title) | `q` |

  The nomic prefixes are those of the nomic-embed-text-v1.5 model card (checked 2026-12-07). The
  style is part of the embedder identity (§4): a change of style re-embeds.

## 4. Schema (run at first start, every statement idempotent; one auto-commit request each)

`$dim` cannot be a parameter inside `OPTIONS`; the service substitutes `<kStoredEmbeddingDim>` with
the integer constant (§9, 256) — an integer from code, never from data. relate does not check
vector length, so the start-up compares `Meta.embedDim` with the constant; a difference counts as
an embedder change (below).

```cypher
CREATE CONSTRAINT meta_id IF NOT EXISTS FOR (n:Meta) REQUIRE n.id IS UNIQUE
CREATE CONSTRAINT site_host IF NOT EXISTS FOR (n:Site) REQUIRE n.host IS UNIQUE
CREATE CONSTRAINT page_url IF NOT EXISTS FOR (n:Page) REQUIRE n.url IS UNIQUE
CREATE CONSTRAINT visit_id IF NOT EXISTS FOR (n:Visit) REQUIRE n.id IS UNIQUE
CREATE CONSTRAINT session_id IF NOT EXISTS FOR (n:Session) REQUIRE n.id IS UNIQUE
CREATE CONSTRAINT chunk_id IF NOT EXISTS FOR (n:Chunk) REQUIRE n.id IS UNIQUE
CREATE INDEX visit_at IF NOT EXISTS FOR (n:Visit) ON (n.at)
CREATE INDEX page_last_seen IF NOT EXISTS FOR (n:Page) ON (n.lastSeen)
CREATE INDEX chunk_at IF NOT EXISTS FOR (n:Chunk) ON (n.at)
CREATE INDEX visit_prev_id IF NOT EXISTS FOR (n:Visit) ON (n.prevId)
CREATE INDEX visit_from_id IF NOT EXISTS FOR (n:Visit) ON (n.fromId)
CREATE FULLTEXT INDEX chunk_text IF NOT EXISTS FOR (n:Chunk) ON EACH [n.text]
CREATE FULLTEXT INDEX page_title IF NOT EXISTS FOR (n:Page) ON EACH [n.title, n.url]
CREATE VECTOR INDEX chunk_embedding IF NOT EXISTS FOR (n:Chunk) ON (n.embedding) WITH [n.at] OPTIONS {indexConfig: {`vector.dimensions`: <kStoredEmbeddingDim>, `vector.similarity_function`: 'cosine'}}
MERGE (m:Meta {id: 'memory'}) ON CREATE SET m.schemaVersion = 1, m.embedModel = $model, m.embedDim = $dim, m.createdAt = $now RETURN m.schemaVersion, m.embedModel, m.embedDim
```

The `WITH [n.at]` clause is what lets the vector SEARCH filter by time (§6). Without it a filter
fails with `WrongPropertyForVectorSearchFilter`.

**Embedder identity (C4, agreed with `intel`).** Identity = the selected embedding profile's
`profile_id` + its **configured** model id (`IntelligenceService::GetEmbeddingProfile()`) + the
prompt style (§3.1), stored as `Meta.embedModel` = `"<profile_id>|<model id>|<gemma, nomic or plain>"`, plus `Meta.embedDim` = `kStoredEmbeddingDim` (256).
`EmbedResult.model` (what the endpoint reports) is information only. A native dimension ≥ 256 is
truncated to 256 and is **not** a change (768 vs 256 is the normal case). A native dimension < 256
is not stored: chunks are written without vectors and the status says "full-text search only".
An identity different from Meta (or `Meta.embedDim` ≠ 256) is an **embedder change**: at the first
`EmbedResult` of the new identity, in one tx
```cypher
DROP INDEX chunk_embedding
MATCH (c:Chunk) WHERE c.embedding IS NOT NULL REMOVE c.embedding
MATCH (m:Meta {id: 'memory'}) SET m.embedModel = $model, m.embedDim = $dim
```
then re-run the `CREATE VECTOR INDEX` line. Old vectors are dropped, so vector search sees only
chunks of the current identity; full-text search sees all. Re-embedding the old chunks runs in the
background (32 texts per call, 1 s pause) **only if the embedding profile is loopback**
(`ProviderProfile::loopback`); otherwise it waits until the owner presses "Re-embed" on
chrome://caracol (`MemoryService::StartReembed()`; it may cost money), and the status shows
"embedder changed: N pages need re-embedding" (N from the count below). The same queue holds chunks
written without vectors because the embedder failed (e.g. the local model answers "starting" for
its first seconds, intel contract v1.3): after such a write, and after a failed re-embed call, the
loop runs again after 5 s, doubling to at most 5 min. Newest first:
```cypher
MATCH (c:Chunk)<-[:HAS_CHUNK]-(p:Page) WHERE c.embedding IS NULL AND c.text IS NOT NULL RETURN c.id, c.text, p.title ORDER BY c.at DESC, c.id LIMIT $n
UNWIND $rows AS r MATCH (c:Chunk {id: r.id}) SET c.embedding = vector(r.e, $dim, FLOAT32)
MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE c.embedding IS NULL AND c.text IS NOT NULL RETURN count(DISTINCT p) AS pages
```
Vectors are never mixed: a chunk without an embedding is invisible to vector search and still
found by full text.

**relate does not check vector length.** A vector of the wrong length is stored and silently
skipped by SEARCH (verified). The browser checks every vector length equals `$dim` before writing.

## 5. Writes: one batch = one transaction

The indexer sends batches of up to 16 pages (*lab*). Parameters: `$b` (below) and `$dim`
(int). Statements run in this order inside one tx (`RunTx`).

```json
{"b": {
  "sessions": [{"id": "uuid", "at": 1765000000000}],
  "pages":    [{"url": "https://…", "host": "en.wikipedia.org", "title": "…", "at": 1765000000000,
                "hash": "32 hex or null", "textLen": 12345}],
  "chunks":   [{"id": "pageId:0", "url": "https://…", "n": 0, "text": "…", "hash": "…",
                "e": [0.01, …]}],
  "visits":   [{"id": "uuid", "url": "https://…", "session": "uuid", "at": 1765000000000,
                "dwellMs": 42000, "transition": "link", "prev": "uuid or null", "from": "uuid or null"}]
}}
```
- `pages[].hash` is null when the content hash equals the stored one (the indexer asked, §6.5)
  or the page was not extracted: then no chunks are sent and the old chunks stay.
- A visit may be sent again later with a larger `dwellMs` (tab closed or left); it is a MERGE.
- `chunks[].e` may be `null` (no embedder, or Embed failed): `vector(null, …)` is null (verified),
  so the chunk is stored without a vector and the §4 re-embed loop adds it later.
- Every list may be empty; every statement handles an empty list.

```cypher
// W1 sessions
UNWIND $b.sessions AS s MERGE (n:Session {id: s.id}) ON CREATE SET n.startedAt = s.at SET n.lastAt = CASE WHEN n.lastAt IS NULL OR n.lastAt < s.at THEN s.at ELSE n.lastAt END
// W2 pages and sites
UNWIND $b.pages AS p MERGE (s:Site {host: p.host}) MERGE (n:Page {url: p.url}) ON CREATE SET n.firstSeen = p.at SET n.title = CASE WHEN p.title IS NULL OR p.title = '' THEN coalesce(n.title, '') ELSE p.title END, n.lastSeen = CASE WHEN n.lastSeen IS NULL OR n.lastSeen < p.at THEN p.at ELSE n.lastSeen END MERGE (n)-[:ON_SITE]->(s)
// W3 drop chunks of changed pages
UNWIND $b.pages AS p WITH p WHERE p.hash IS NOT NULL MATCH (n:Page {url: p.url})-[:HAS_CHUNK]->(c:Chunk) WHERE c.hash <> p.hash OR c.n >= size([x IN $b.chunks WHERE x.url = p.url]) DETACH DELETE c
// W4 record the new hash
UNWIND $b.pages AS p WITH p WHERE p.hash IS NOT NULL MATCH (n:Page {url: p.url}) SET n.hash = p.hash, n.capturedAt = p.at, n.textLen = p.textLen
// W5 chunks
UNWIND $b.chunks AS c MATCH (n:Page {url: c.url}) MERGE (k:Chunk {id: c.id}) SET k.n = c.n, k.text = c.text, k.hash = c.hash, k.at = n.lastSeen, k.embedding = vector(c.e, $dim, FLOAT32) MERGE (n)-[:HAS_CHUNK]->(k)
// W6 keep chunk.at = page.lastSeen for the vector time filter
UNWIND $b.pages AS p MATCH (n:Page {url: p.url})-[:HAS_CHUNK]->(k:Chunk) SET k.at = n.lastSeen
// W7 visits
UNWIND $b.visits AS v MATCH (n:Page {url: v.url}) MATCH (s:Session {id: v.session}) MERGE (x:Visit {id: v.id}) SET x.at = v.at, x.dwellMs = v.dwellMs, x.transition = v.transition, x.prevId = v.prev, x.fromId = v.from MERGE (x)-[:OF]->(n) MERGE (x)-[:IN_SESSION]->(s)
// W8 next-visit and came-from to visits stored before (or in this batch)
UNWIND $b.visits AS v WITH v WHERE v.prev IS NOT NULL MATCH (a:Visit {id: v.prev}) MATCH (x:Visit {id: v.id}) MERGE (a)-[:NEXT]->(x)
UNWIND $b.visits AS v WITH v WHERE v.from IS NOT NULL MATCH (a:Visit {id: v.from}) MATCH (x:Visit {id: v.id}) MERGE (x)-[:CAME_FROM]->(a)
// W9 the same edges from visits stored EARLIER that name a visit of this batch (an opener tab's
// visit is often written after the visit it opened): the edges do not depend on write order
UNWIND $b.visits AS v MATCH (x:Visit {prevId: v.id}) MATCH (a:Visit {id: v.id}) MERGE (a)-[:NEXT]->(x)
UNWIND $b.visits AS v MATCH (x:Visit {fromId: v.id}) MATCH (a:Visit {id: v.id}) MERGE (x)-[:CAME_FROM]->(a)
```
A visit is written in the same batch as its page or a later one (W7 needs the page and session).
NEXT and CAME_FROM form whichever of the two visits is written first (W8 forward, W9 backward,
through `prevId`/`fromId`).

## 6. Reads

All reads are auto-commit requests. Every `ORDER BY … LIMIT` has a second key (relate 1.5.0 can
misorder a limited sort on one key; seen in the Conch graph plugin). `$since`/`$until` are epoch
ms; no time filter = `since 0`, `until 9007199254740991`.

### 6.1 Vector (`$v` = query embedding truncated to `$dim` and L2-normalized; `$k` int)
```cypher
MATCH (c:Chunk) SEARCH c IN (VECTOR INDEX chunk_embedding FOR $v WHERE c.at >= $since LIMIT $k) SCORE AS s MATCH (p:Page)-[:HAS_CHUNK]->(c) WHERE EXISTS { MATCH (x:Visit)-[:OF]->(p) WHERE x.at >= $since AND x.at < $until } RETURN p.url AS url, c.id AS chunk, s ORDER BY s DESC, chunk LIMIT $k
```
The index filter takes the lower bound (only `c.at` is in the index); the `EXISTS` checks that a
visit really falls in `[since, until)`. Scores are relate's rebounded cosine in `[0,1]`.

### 6.2 Full text (`$q` = plain words: the browser drops everything but letters, digits, space, `.-_/`, then drops English stop words (list in `memory_text.cc` = `STOPWORDS` in `memory-lab/relate_lab.py`); ≤ 200 chars; empty → skip both text searches)
Full-text SEARCH accepts no `WHERE`, so it over-fetches and filters after:
```cypher
MATCH (c:Chunk) SEARCH c IN (FULLTEXT INDEX chunk_text FOR $q LIMIT $k4) SCORE AS s WITH c, s WHERE c.at >= $since MATCH (p:Page)-[:HAS_CHUNK]->(c) WHERE EXISTS { MATCH (x:Visit)-[:OF]->(p) WHERE x.at >= $since AND x.at < $until } RETURN p.url AS url, c.id AS chunk, s ORDER BY s DESC, chunk LIMIT $k
MATCH (p:Page) SEARCH p IN (FULLTEXT INDEX page_title FOR $q LIMIT $k4) SCORE AS s WITH p, s WHERE p.lastSeen >= $since AND EXISTS { MATCH (x:Visit)-[:OF]->(p) WHERE x.at >= $since AND x.at < $until } RETURN p.url AS url, s ORDER BY s DESC, url LIMIT $k
```
`$k4` = 4 × `$k`.

### 6.3 Fusion (browser, pure function `FuseByPage`)
`hybrid-search` is a **preview** feature in relate 1.5.0 (listed under `RELATE_PREVIEW`; the
SEARCH grammar accepts only `VECTOR` and `FULLTEXT` without it). So the browser fuses **two**
ranked lists by reciprocal rank, k = 60, equal weights:
1. the vector list (6.1), in its order;
2. one text list: the chunk hits and the title hits of 6.2 together, sorted by full-text score
   (descending, ties by url).

A page's rank in a list is the rank of its first row (1-based); `score = Σ 1 / (60 + rank)`;
ties by url. The best chunk of a page is its first chunk in the vector list, else in the text
list. Measured on 40 pages / 10 questions (`memory-lab/recall.py`): this gives 10/10 at 256 and
768 dims; three lists (title separate) 9/10; without stop-word removal 5–6/10; vector alone 9/10
at 256 (misses a rare literal token) and 10/10 at 768.

### 6.4 Hydrate results (one request)
```cypher
UNWIND $urls AS u MATCH (p:Page {url: u}) OPTIONAL MATCH (c:Chunk {id: $best[u]}) RETURN p.url AS url, p.title AS title, p.firstSeen AS firstSeen, p.lastSeen AS lastSeen, COUNT { MATCH (x:Visit)-[:OF]->(p) } AS visits, substring(coalesce(c.text, ''), 0, 280) AS snippet
```
(`$best` = map url → best chunk id; snippet empty when the chunk has no text after retention.)

### 6.5 Indexer lookups
```cypher
UNWIND $urls AS u OPTIONAL MATCH (p:Page {url: u}) RETURN u AS url, p.hash AS hash
```

### 6.6 Recent pages (TabFS `/memory/recent`, UI)
```cypher
MATCH (p:Page) WHERE p.lastSeen >= $since RETURN p.url AS url, p.title AS title, p.lastSeen AS lastSeen ORDER BY lastSeen DESC, url LIMIT $n
```

### 6.7 Hydrate with the whole chunk (`chrome://caracol/ask`, 2026-12-11)
Same as 6.4, but `snippet` is the whole best chunk (≤ `kChunkTargetChars`), because the chat
model needs real text. Used when `SearchQuery::whole_chunk` is true; every other caller keeps 6.4.
```cypher
UNWIND $urls AS u MATCH (p:Page {url: u}) OPTIONAL MATCH (c:Chunk {id: $best[u]}) RETURN p.url AS url, p.title AS title, p.firstSeen AS firstSeen, p.lastSeen AS lastSeen, COUNT { MATCH (x:Visit)-[:OF]->(p) } AS visits, coalesce(c.text, '') AS snippet
```

## 7. Forget and retention (one tx each)

Forget a site (`$host` = `example.com`, `$dotHost` = `.example.com`; removes subdomains too):
```cypher
MATCH (s:Site)<-[:ON_SITE]-(p:Page) WHERE s.host = $host OR s.host ENDS WITH $dotHost OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c
MATCH (s:Site)<-[:ON_SITE]-(p:Page)<-[:OF]-(x:Visit) WHERE s.host = $host OR s.host ENDS WITH $dotHost DETACH DELETE x
MATCH (s:Site) WHERE s.host = $host OR s.host ENDS WITH $dotHost OPTIONAL MATCH (s)<-[:ON_SITE]-(p:Page) DETACH DELETE p, s
MATCH (n:Session) WHERE NOT EXISTS { MATCH (n)<-[:IN_SESSION]-(:Visit) } DETACH DELETE n
```

Forget a time range `[$from, $to)`:
```cypher
MATCH (x:Visit) WHERE x.at >= $from AND x.at < $to DETACH DELETE x
MATCH (p:Page) WHERE p.capturedAt >= $from AND p.capturedAt < $to OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c
MATCH (p:Page) WHERE p.capturedAt >= $from AND p.capturedAt < $to REMOVE p.hash, p.capturedAt, p.textLen
MATCH (p:Page) WHERE NOT EXISTS { MATCH (p)<-[:OF]-(:Visit) } OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c, p
MATCH (p:Page) WHERE p.lastSeen >= $from OR p.firstSeen < $to MATCH (x:Visit)-[:OF]->(p) WITH p, min(x.at) AS first, max(x.at) AS last SET p.firstSeen = first, p.lastSeen = last
MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) SET c.at = p.lastSeen
MATCH (s:Site) WHERE NOT EXISTS { MATCH (s)<-[:ON_SITE]-(:Page) } DETACH DELETE s
MATCH (n:Session) WHERE NOT EXISTS { MATCH (n)<-[:IN_SESSION]-(:Visit) } DETACH DELETE n
```

Forget everything: close the store, delete `<profile>/Caracol/memory/graph` on the same store sequence (after the close), open again.

Retention by age (daily timer and after a capacity error; cutoffs from §9), then the count caps of §9:
```cypher
MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE c.at < $chunkCutoff DETACH DELETE c
MATCH (p:Page) WHERE p.lastSeen < $chunkCutoff AND p.hash IS NOT NULL REMOVE p.hash
```
After the chunk cutoff the page stays findable by title and url (page_title index) with its
visits. Removing `hash` makes a later visit index the page again. (Dropping only chunk text was
measured: it saves no RAM, so there is no separate text retention.)

## 8. Readers beside the browser (Phase 8)

The browser is the only writer. Other processes read the same directory:
```
relate query --database <profile>/Caracol/memory/graph --read-only=live --mode jsonl "<statement>"            # CLI, no credential
RELATE_AUTH=reader:<pw> relate serve --database <profile>/Caracol/memory/graph --read-only=live --http <p> --mcp <p2>  # or --mcp stdio
```
Exposure (C13): any process of the user can read the store without a credential, like Chromium's
own History file. `Page.url` keeps a cleaned query string (§3.1: no tracking or secret-named
parameters; login and OAuth pages are not indexed, §10).

Verified: a `--read-only=live` server follows the writer's commits within 0.5 s, survives a
writer restart, and answers writes with `42N18`. A writable open beside the browser fails with
exit 5. Readers never block the writer. Each reader holds its own copy of the graph in RAM.
With the in-process writer (checked 2026-12-07 on a store copy, librelate_ffi v1.5.0): while it
holds the store, `relate query --read-only=live` reads it, sees a transaction committed through
`relate_conn_commit` (2 nodes) about 1 s later, and a writable `relate query` fails with exit 5
`storage locked: …/.relate.writer`.

## 9. Limits (constants in `memory_limits.h`)

Measured 2026-12-07 with `helpers/memory-lab/sizing.py` (1,000–3,000 synthetic pages
through the §5 batches, 2 visits per page, Zipf vocabulary, RSS of `relate serve` after reopen
from disk, `ps -o rss`). Details: `helpers/memory-lab/RESULTS.md`.

| Per 1,000 pages | dim 768 | dim 256 | dim 128 |
|---|---|---|---|
| 7 chunks × 1,200 chars | 254 MB RAM, 94 MB disk | 155 MB, 35 MB | 108 MB, 20 MB |
| 4 chunks × 1,200 chars | — | 76 MB, 20 MB | — |
| 27 chunks × 1,200 chars | 528 MB (883 MB peak while loading), 364 MB | — | — |
| no chunks (page + site + 2 visits) | 14 MB | 14 MB | 14 MB |

So a chunk costs ≈ 6 KB + 28 bytes × dim of RAM, a page with its visits ≈ 14 KB. Dropping chunk
text does not lower RAM measurably (vectors dominate). `VECTOR<FLOAT32>` uses ~25 % less RAM
than a plain list. Exact vector search over 7,000 chunks: 3–7 ms; over 27,000: 20 ms. Full-text
search: 70–470 ms (grows with chunk count; the slower list in a query).

Budget: **≤ ~500 MB RSS** for the store on this 16 GB Mac.

| Constant | Value | Why |
|---|---|---|
| `kStoredEmbeddingDim` | 256 *(lab: confirm recall vs 768 with real pages)* | 40 % less RAM than 768; EmbeddingGemma is Matryoshka-truncatable (truncate, then L2-normalize) |
| `kChunkTargetChars` / `kChunkOverlapChars` | 1,200 / 150 | |
| `kMaxChunksPerPage` | 6 | first ~6,300 distinct chars of a page |
| `kMaxTextCharsPerPage` | 7,200 | = chunks × target |
| `kMaxChunksTotal` | 50,000 (≈ 1 GB) | retention deletes oldest chunks over it |
| `kMaxPagesTotal` | 15,000 (≈ 210 MB) | retention deletes oldest pages (and visits) over it |
| `kChunkRetention` | 90 days | then the page keeps title/url/visits only |
| `kPageRetention` | 365 days | then page, visits and orphan sites go |
| `kMinDwell` | 8 s | index only pages the user stayed on |
| `kQueueMaxPages` | 64; oldest dropped | bounded queue |
| `kBatchMaxPages` / `kEmbedBatchTexts` | 16 / 8 (local EmbeddingGemma: ~0.44 chunks/s, 60 s embed timeout) | intel: keep a batch < 64 texts / 256 KB |

Short visits make text-less pages (about 14 KB RSS each with two visits, measured), and they
count toward `kMaxPagesTotal`. The page cap removes text-less pages first, then the oldest
(below), so link-through pages do not push out pages with text. At 15,000 pages a store holds
at most about 210 MB of pages and visits besides the chunks; a user who opens N pages a day for
under 8 s fills the cap with them after about 15,000 / N days, and from then on the oldest of
them go first.

Retention by count (added to §7's daily run; `$n` = number over the cap):
```cypher
MATCH (c:Chunk) WITH c ORDER BY c.at ASC, c.id LIMIT $n DETACH DELETE c
MATCH (p:Page) WITH p, EXISTS { MATCH (p)-[:HAS_CHUNK]->(:Chunk) } AS hasText ORDER BY hasText ASC, p.lastSeen ASC, p.url LIMIT $n OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) OPTIONAL MATCH (x:Visit)-[:OF]->(p) DETACH DELETE c, x, p
MATCH (p:Page) WHERE p.hash IS NOT NULL AND NOT EXISTS { MATCH (p)-[:HAS_CHUNK]->(:Chunk) } REMOVE p.hash
MATCH (x:Visit) WHERE x.at < $pageCutoff DETACH DELETE x
MATCH (p:Page) WHERE NOT EXISTS { MATCH (p)<-[:OF]-(:Visit) } OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c, p
MATCH (s:Site) WHERE NOT EXISTS { MATCH (s)<-[:ON_SITE]-(:Page) } DETACH DELETE s
MATCH (n:Session) WHERE NOT EXISTS { MATCH (n)<-[:IN_SESSION]-(:Visit) } DETACH DELETE n
MATCH (c:Chunk) RETURN count(c) AS chunks
MATCH (p:Page) RETURN count(p) AS pages
```

## 10. Prefs and exclusions (names published by `platform`)

`caracol.memory.enabled` (bool, default false), `caracol.memory.paused` (bool: no indexing, and
the TabFS `/memory` tree is empty), `caracol.memory.denylist` (list of strings). A denylist entry is
a host name and also covers its subdomains: `example.com` blocks `example.com` and
`mail.example.com`, not `notexample.com`. Case is ignored. A leading `*.` or `.` is ignored
(`*.example.com` = `example.com`). A scheme, port, path or query is ignored
(`https://Example.com:8080/x` = `example.com`). Not indexed by default: pages whose URL path has a segment `activate`, `auth`, `authorize`,
`callback`, `confirm`, `invite`, `login`, `logon`, `magic`, `oauth`, `oauth2`, `reset`,
`reset-password`, `saml`, `sign-in`, `sign_in`, `signin`, `sso`, `unsubscribe` or `verify`
(case-insensitive; `IndexPolicy::skipped_path_segments`, next to the denylist).
Not stored, ever: off-the-record profiles
(no service exists for them), non-http(s) URLs, denylisted hosts (host or any subdomain), pages
loaded while paused, pages with HTTP error status, and main frames only (no subframes).

## 11. Graph explorer reads (`chrome://caracol/ask`, 2026-12-11; owner `gx-queries`)

`MemoryService::GraphOverview/GraphSite/GraphRelated` (contract `graph_explorer.md` §2–§3) run
these as auto-commit reads, in this order, and shape the rows in pure functions
(`memory_graph.{h,cc}`, tests in `memory_graph_unittest.cc`) into the message results. Limits are literals (contract: 200 sites,
100 pages, 12 related, 12 linked). No new index: every statement starts at an index seek
(`site_host`, `page_url`) or a label scan; `EXPLAIN` gives no notification (relate 1.5.0).

Overview (two statements: totals, then sites by page count; `lastSeen` = newest page of the site):
```cypher
RETURN COUNT { MATCH (p:Page) } AS pages, COUNT { MATCH (s:Site) } AS sites, COUNT { MATCH (c:Chunk) } AS chunks
MATCH (s:Site)<-[:ON_SITE]-(p:Page) WITH s, count(p) AS pages, max(p.lastSeen) AS lastSeen RETURN s.host AS host, pages, lastSeen ORDER BY pages DESC, host LIMIT 200
```
Pages of one site (`$host` exactly as `Site.host`), newest first; `total` (on every row) gives
`more = total - rows`. An unknown host gives no rows (an empty site, not an error):
```cypher
MATCH (s:Site {host: $host}) WITH s, COUNT { MATCH (s)<-[:ON_SITE]-(:Page) } AS total MATCH (s)<-[:ON_SITE]-(p:Page) WITH p, total ORDER BY p.lastSeen DESC, p.url LIMIT 100 RETURN p.url AS url, p.title AS title, p.lastSeen AS lastSeen, COUNT { MATCH (x:Visit)-[:OF]->(p) } AS visits, total
```
Related to one page (`$url` = `NormalizePageUrl` of the request): (1) the page itself, no row =
"not in memory" and (2), (3) do not run; (2) vector neighbours: each stored chunk vector of the
page is a query (40 hits each), hits are grouped by page with the best score, the page itself
is left out; the score is relate's rebounded cosine in `[0,1]` as it is; a page without vectors
gets no rows; (3) visit-chain neighbours: pages of the visits one `NEXT` step after (`next`) or
before (`prev`) any visit of the page, the page itself left out, one row per page (`next` when
the page is both), newest link first:
```cypher
MATCH (p:Page {url: $url}) OPTIONAL MATCH (p)-[:ON_SITE]->(s:Site) RETURN p.url AS url, p.title AS title, s.host AS host, p.lastSeen AS lastSeen, COUNT { MATCH (x:Visit)-[:OF]->(p) } AS visits, p.textLen AS textLen
MATCH (p:Page {url: $url})-[:HAS_CHUNK]->(q:Chunk) WHERE q.embedding IS NOT NULL MATCH (c:Chunk) SEARCH c IN (VECTOR INDEX chunk_embedding FOR q.embedding LIMIT 40) SCORE AS s MATCH (o:Page)-[:HAS_CHUNK]->(c) WHERE o <> p WITH o, max(s) AS score OPTIONAL MATCH (o)-[:ON_SITE]->(t:Site) RETURN o.url AS url, o.title AS title, t.host AS host, score ORDER BY score DESC, url LIMIT 12
MATCH (p:Page {url: $url})<-[:OF]-(v:Visit)-[r:NEXT]-(w:Visit)-[:OF]->(o:Page) WHERE o <> p WITH o, max(w.at) AS at, collect(DISTINCT CASE WHEN startNode(r) = v THEN 'next' ELSE 'prev' END) AS dirs OPTIONAL MATCH (o)-[:ON_SITE]->(t:Site) RETURN o.url AS url, o.title AS title, t.host AS host, CASE WHEN 'next' IN dirs THEN 'next' ELSE 'prev' END AS dir ORDER BY at DESC, url LIMIT 12
```
Measured 2026-12-11 with `relate query --read-only=live` and `.timer on`, 5 runs each, on the
full history store (8,740 pages, 2,543 sites, 39,648 chunks, 11,410 visits, 9,336 NEXT) with the
largest site (2,443 pages) and the pages with the most visits (22) and the most chunks (6):
overview 18–45 ms (totals 11–33 + sites 5–22), site 3–11 ms (100 rows), related 19–84 ms
(page 0.0–0.3, vector 19–83, linked 0.0–1.1). Budgets (`graph_explorer.md` §3): 150 / 150 /
400 ms. Every statement is also bounded by the 15 s store timeout.
