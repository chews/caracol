# Graph explorer on chrome://caracol/ask (contract, v1.1, lead 2026-12-11)

Owner request: "a graph explorer for the history that is visible and a prominent feature of
the page". One page: ask on the left, the explorer large on the right (stacked on a narrow
window). Read with `platform.md` §4c (ask page) and `memory_store.md`.

## 1. What the user sees and does

- **Start:** the sites of the history as nodes (size = number of pages), largest 200.
- **Open a site:** its pages appear around it (up to 100, newest first).
- **Open a page:** pages **related by meaning** (vector neighbours, up to 12) and pages reached
  from it or before it (visit chains, up to 12) appear, with edges.
- **Find:** a search box (the existing memory search) puts the hits in the graph and selects
  the first.
- **Ask:** when an answer arrives, a question node and its numbered source pages are added,
  highlighted and brought into view. A click on a previous question shows its sources the same way.
- **Select a node:** a side panel shows title, link (http/https only, new tab), site, last seen,
  visits; buttons "Show related", "Open site", "Ask about this page" (puts a question stub in
  the box), "Remove from view".
- Pan (drag background), zoom (wheel/pinch, buttons + − fit), drag a node (pins it), double
  click = open. Keyboard: Tab into the node list (a real list mirrors the visible nodes),
  arrows move, Enter opens, Delete removes from view. No animation when
  `prefers-reduced-motion`. Light and dark colours.
- At most 600 nodes in view; opening more drops the oldest nodes that are not pinned, selected
  or highlighted. "Clear view" returns to the sites.

Nothing leaves the Mac: no remote script, font or image. Not available off the record (the page
is not). All titles, hosts and URLs are untrusted text: canvas text or `textContent`, never HTML.

## 2. Messages (cr.js `sendWithPromise`), handler `ui/caracol_graph_handler.{h,cc}`

Each rejects with one line of text when memory is off or not ready, or the input is invalid.

| Message | Result |
|---|---|
| `caracolGraphOverview()` | `{totals:{pages,sites,chunks}, sites:[{host,pages,lastSeen}]}`; at most 200 sites, most pages first |
| `caracolGraphSite(host)` | `{host, pages:[{url,title,lastSeen,visits}], more}`; at most 100, newest first; `more` = pages not returned |
| `caracolGraphRelated(url)` | `{page:{url,title,host,lastSeen,visits,textLen}, related:[{url,title,host,score}], linked:[{url,title,host,dir}]}`; `score` 0..1 (higher = closer), at most 12; `dir` is `"next"` or `"prev"`, at most 12; an unknown url rejects "not in memory" |

`lastSeen` = milliseconds since the Unix epoch (as stored). `host` as in `Site.host`.
Find uses the existing `caracolSearchMemory`; ask uses the existing `caracolAsk` result.
Input checks (in `settings_input`): `host` 1..253 chars, host characters only; `url` http/https,
at most 2,048 chars, parsed with GURL.

## 3. Browser side

`MemoryService` (owner: gx-queries) gets three methods that deliver the result already in the
message shape, so the handler only validates and forwards:

```cpp
using GraphCallback =
    base::OnceCallback<void(base::expected<base::DictValue, std::string>)>;
void GraphOverview(GraphCallback done);
void GraphSite(std::string host, GraphCallback done);
void GraphRelated(GURL url, GraphCallback done);
```

The error string is the one line the page shows. Statements go through the memory-lab generator
(`helpers/memory-lab/memory_queries.cc.in`, `gen_queries.py`, `contract_check.py`) and
`memory_store.md` gets a new section. Budgets on the full history graph (8,740 pages, 39,648
chunks): overview and site under 150 ms, related under 400 ms, each one statement or a fixed
small number; every statement bounded by LIMIT and the 15 s store timeout.

## 4. Page modules (each a raw string in its own .cc, served by the same data source)

| Path | File | Owner | Exports |
|---|---|---|---|
| `graph_model.js` | `ui/graph_model_js.cc` | gx-model | `GraphModel` |
| `graph_view.js` | `ui/graph_view_js.cc` | gx-view | `GraphView` |
| `ask.js`, `ask` html, CSS | `ui/ask_page.cc`, CSS in `ui/caracol_page.cc` | gx-page | the page |

ES modules, `import {GraphModel} from './graph_model.js'`. No dependency, no build step.
`graph_model.js` has no DOM use (it runs under node for its tests).

### 4.1 Data in the model

```js
node: {id, kind, label, x, y, vx, vy, pinned, size, data}
//   id:   'site:<host>' | 'page:<url>' | 'q:<ask id>'
//   kind: 'site' | 'page' | 'question'
//   size: sites = pages count, pages = visits, question = 1 (the view maps it to a radius)
//   data: the object from the message (host, url, title, lastSeen, ...)
edge: {source, target, kind, weight}
//   kind: 'on-site' (page -> site) | 'related' (page - page, weight = score)
//       | 'nav' (page -> page, visit order) | 'source' (question -> page)
```

### 4.2 `GraphModel`

```js
new GraphModel({maxNodes = 600})
addNode(node) -> node            // same id: merges data, keeps position
addEdge(edge)                    // same source+target+kind: keeps the larger weight
merge({nodes, edges}, {near})    // new nodes start near node `near` (or the centre);
                                 // returns {added: [node], dropped: [id]} (v1.1)
remove(id); clear()
get(id); nodes; edges            // arrays (stable objects, positions are updated in place)
neighbors(id) -> [node]
pin(id, x, y); unpin(id)
protect(ids)                     // never dropped by the cap (selected, highlighted)
step(dt) -> energy               // one layout step (force directed); 0 when still
settle(maxMs) -> steps           // run until still or the time is up
hitTest(x, y, radiusOf) -> node | null
bounds() -> {minX, minY, maxX, maxY}
```

`export function nodeRadius(node)` (v1.1) gives the world radius the layout keeps free (site
8–40, page 5–14, question 12); the view draws with it, and `hitTest` uses it without `radiusOf`.

Rules (v1.1, as built): `step(dt)` is one fixed tick (`dt` is ignored, for determinism);
`protect(ids)` replaces the protected set; a merge of an existing id changes `size` and `label`
only when given and merges `data` shallowly, and refreshes the node's age for the cap (the
current batch is dropped last); `related` edges have no direction for de-duplication; an edge
with an unknown end or to itself is ignored (`addEdge` returns null); an unknown `near` means
the centre; `pin` warms the neighbours, so `step` returns more than 0 again.

Layout: deterministic for the same input order (seeded positions, no Math.random without a
seed), stable when nodes are added (existing nodes barely move), 600 nodes and 1,500 edges at
one step under 4 ms on this Mac.

### 4.3 `GraphView`

```js
new GraphView(canvas, model, {onSelect(node|null), onOpen(node), onHover(node|null)})
setSelected(id | null); setHighlight(ids /* iterable */, {numbers /* Map id -> n */})
focus(id)        // animate (or jump, reduced motion) so the node is centred
fit()            // all nodes in view
zoomBy(factor); resize(); refresh()   // refresh: the model changed
destroy()
```

Renders with canvas 2D at device pixel ratio; node colour by kind and (pages) by site hue;
labels for sites, selected, highlighted and hovered nodes, others when zoomed in; edge style by
kind (related: thin, opacity by weight; nav: arrow; source: accent). It owns pointer and wheel
input on the canvas, and the animation loop (stops when the model is still and nothing moves).
Accessibility of the node list is the page's (gx-page): the view exposes `setSelected`/`focus`.

## 5. Tests before any Chromium build (owner rule)

- `graph_model.js`: node tests (`harness/ask/graph/model_test.mjs`).
- View + page: headless Chromium 159 with stubbed `sendWithPromise` and a fixture exported from
  the **published** sample graph (`~/caracol-history/publish/graph-clean`, public data only):
  `harness/ask/` (owner: gx-harness). Screenshots are saved for lead.
- C++: unit tests for shaping and input checks; syncheck on every file.
- Live check `tests/live/15_graph.py` after the one build.
