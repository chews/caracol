#!/usr/bin/env python3
"""Import Hacker News pages into Caracol's memory graph from the official HN API.

  hn-import.py targets                  which URLs are left to import (and which are skipped)
  hn-import.py fetch  [--limit N | --ids ..]   API -> hn-cache/<id>.json (cached, concurrency 8)
  hn-import.py render ID|URL            print the page text the browser would capture
  hn-import.py plan   [--limit N | --ids ..]   chunks + embeddings -> staging file (resumable)
  hn-import.py write  --store PATH      relate statements of memory_queries.cc, one transaction per batch
  hn-import.py verify --store PATH      pages, chunks, vectors, shape vs a browser-stored HN page
  hn-import.py embed-check              re-embed stored chunks, cosine vs the stored vectors
  hn-import.py compare                  render vs the HN pages the browser stored (hash / chunk diff)

Product code mirrored here (caracol/overlay/chrome/browser/caracol/memory/):
memory_text.cc (normalize, chunk, hash, PageId, embed prompt, PrepareEmbedding),
memory_queries.cc (write statements, BuildBatchParams), memory_indexer.cc (batching,
sessions), memory_limits.h (sizes). Python stdlib only.
"""
import argparse, concurrent.futures as cf, ctypes, hashlib, html, http.client, json, math, os, re
import subprocess, sys, threading, time, uuid
from html.parser import HTMLParser

HOME = os.path.expanduser("~")
HIST = f"{HOME}/caracol-history"
CACHE = f"{HIST}/hn-cache"
STAGING = f"{HIST}/hn-staging.jsonl"
PROFILE = f"{HOME}/caracol-history-profile"
REAL_STORE = f"{PROFILE}/Default/Caracol/memory/graph"
RELATE = f"{HOME}/.local/bin/relate"
LIB = (f"{HOME}/Projects/caracol/dist/Caracol.app/Contents/Frameworks/Caracol Framework.framework"
       "/Versions/Current/Libraries/libcaracol_llm.dylib")
MODELS = f"{HOME}/Library/Application Support/Caracol/Caracol/models"
MODEL = "embeddinggemma:300m-bf16"
# The write statements are read from the product source (memory_queries.cc) so they cannot
# drift: set CARACOL_MEMORY_SRC, or CHROMIUM_SRC of a checkout with the patches applied.
MEMORY_SRC = os.environ.get("CARACOL_MEMORY_SRC") or (
    os.environ.get("CHROMIUM_SRC", f"{HOME}/chromium/src") + "/chrome/browser/caracol/memory")

# memory_limits.h
DIM = 256
CHUNK_TARGET, CHUNK_OVERLAP, MAX_CHUNKS = 1200, 150, 6
MAX_TEXT = CHUNK_TARGET * MAX_CHUNKS
MIN_TEXT = 200
BATCH_PAGES = 16  # kBatchMaxPages
EMBED_BATCH = 8   # kEmbedBatchTexts
HOST = "news.ycombinator.com"
API = "hacker-news.firebaseio.com"
# Fetch comments depth-first until this much raw text is known: the page text is cut at
# MAX_TEXT, so later comments never reach the store. The slack covers the "next" links.
FETCH_BUDGET = int(MAX_TEXT * 1.6)


# ------------------------------------------------------------------ targets

ITEM_RE = re.compile(r"^https?://news\.ycombinator\.com/(item|user)\?id=([A-Za-z0-9_\-]+)$")


def newest_crawl_outcomes():
    last = {}
    for line in open(f"{PROFILE}/13_crawl.jsonl"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        last[d["url"]] = d["outcome"]
    return last


def targets():
    """(todo, stored_by_crawl, skipped): todo = [(kind, id, canonical url)]."""
    crawl = newest_crawl_outcomes()
    todo, stored, skipped = [], [], []
    for line in open(f"{HIST}/hn-urls.jsonl"):
        url = json.loads(line)["url"]
        m = ITEM_RE.match(url)
        if not m:
            skipped.append(url)
        elif crawl.get(url) == "ok":
            stored.append(url)
        else:
            kind, id_ = m.groups()
            todo.append((kind, id_, f"https://{HOST}/{kind}?id={id_}"))
    return todo, stored, skipped


def cmd_targets(a):
    todo, stored, skipped = targets()
    print(f"to import: {len(todo)} ({sum(t[0] == 'item' for t in todo)} items, "
          f"{sum(t[0] == 'user' for t in todo)} users)")
    print(f"already stored by the browser crawl (newest outcome ok): {len(stored)}")
    print(f"skipped, not item/user pages: {len(skipped)}")
    kinds = {}
    for u in skipped:
        k = re.sub(r"^https?://news\.ycombinator\.com", "", u).split("?")[0] or "/"
        kinds[k] = kinds.get(k, 0) + 1
    print("  " + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items(), key=lambda x: -x[1])))


def pick(a):
    if a.ids:  # explicit ids (item ids are numeric, anything else is a user), regardless of the crawl
        todo = [("item" if i.isdigit() else "user", i, f"https://{HOST}/{'item' if i.isdigit() else 'user'}?id={i}")
                for i in a.ids]
    else:
        todo = targets()[0]
    return todo[: a.limit] if a.limit else todo


# ------------------------------------------------------------------ fetch

_tls = threading.local()


def api_get(path):
    """JSON of an API path; retries with backoff. None for a JSON null (missing item)."""
    delay = 1.0
    for attempt in range(8):
        try:
            conn = getattr(_tls, "conn", None)
            if conn is None:
                conn = _tls.conn = http.client.HTTPSConnection(API, timeout=20)
            conn.request("GET", path, headers={"User-Agent": "caracol-hn-import/1"})
            r = conn.getresponse()
            body = r.read()
            if r.status == 200:
                return json.loads(body)
            err = f"HTTP {r.status}"
            if r.status in (429, 503):
                delay = max(delay, 10)
        except (OSError, http.client.HTTPException, ValueError) as e:
            _tls.conn = None
            err = repr(e)
        if attempt == 7:
            raise RuntimeError(f"{path}: {err}")
        time.sleep(delay)
        delay = min(delay * 2, 60)


def raw_len(item):
    return len(re.sub(r"<[^>]*>", "", item.get("text") or "")) + 90


def fetch_item(id_):
    """cache file hn-cache/<id>.json: {"item", "comments": {id: item}, "complete"}."""
    path = f"{CACHE}/{id_}.json"
    if os.path.exists(path):
        return "cached"
    item = api_get(f"/v0/item/{id_}.json")
    comments, budget, complete = {}, 0, True
    if item:
        stack = list(reversed(item.get("kids", [])))
        while stack:
            if budget >= FETCH_BUDGET:
                complete = False
                break
            cid = stack.pop()
            c = api_get(f"/v0/item/{cid}.json")
            comments[str(cid)] = c
            if c:
                budget += raw_len(c)
                if not c.get("dead"):
                    stack.extend(reversed(c.get("kids", [])))
    save_json(path, {"id": id_, "fetchedAt": time.time(), "item": item, "comments": comments,
                     "complete": complete})
    return "fetched"


def fetch_user(id_):
    path = f"{CACHE}/user-{id_}.json"
    if os.path.exists(path):
        return "cached"
    save_json(path, {"id": id_, "fetchedAt": time.time(), "user": api_get(f"/v0/user/{id_}.json")})
    return "fetched"


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def cmd_fetch(a):
    todo = pick(a)
    done, counts, t0 = 0, {"cached": 0, "fetched": 0, "error": 0}, time.time()
    with cf.ThreadPoolExecutor(8) as pool:
        futs = {pool.submit(fetch_item if k == "item" else fetch_user, i): (k, i) for k, i, _ in todo}
        for f in cf.as_completed(futs):
            try:
                counts[f.result()] += 1
            except Exception as e:  # keep going; a rerun retries what is not cached
                counts["error"] += 1
                print(f"error {futs[f]}: {e}", file=sys.stderr)
            done += 1
            if done % 100 == 0 or done == len(todo):
                print(f"{done}/{len(todo)} {counts} {time.time() - t0:.0f}s", flush=True)
    print(json.dumps(counts))
    return 1 if counts["error"] else 0


# ------------------------------------------------------------------ render (innerText of the HN page)

class TextOf(HTMLParser):
    """HN comment HTML -> innerText: <p> is a blank line, <pre> keeps its lines."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.pre = [], False

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self.pre = True
        elif tag == "p":
            self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag == "pre":
            self.pre = False
            self.out.append("\n\n")

    def handle_data(self, data):
        self.out.append(data if self.pre else re.sub(r"[ \t\r\n\f]+", " ", data))  # HTML collapses whitespace


def html_text(s):
    p = TextOf()
    p.feed(s or "")
    return "".join(p.out).strip()


def age_str(t, now):
    """HN's relative time, fitted to the pages the browser stored: minutes, hours, days up to 89,
    then months (days // 30), then "on Month D, YYYY" from one year on (shown in UTC)."""
    d = now - t
    if d < 3600:
        n, unit = max(int(d // 60), 0), "minute"
    elif d < 86400:
        n, unit = int(d // 3600), "hour"
    elif d < 86400 * 90:
        n, unit = int(d // 86400), "day"
    elif d < 86400 * 365:
        n, unit = int(d // (86400 * 30)), "month"
    else:
        return "on " + time.strftime("%B %-d, %Y", time.gmtime(t))
    return f"{n} {unit}{'' if n == 1 else 's'} ago"


HOSTED = {"wordpress.com", "blogspot.com", "github.io", "gitlab.io", "netlify.app", "herokuapp.com",
          "appspot.com", "pages.dev", "vercel.app", "substack.com", "tumblr.com", "typepad.com"}


def registrable(host):
    """HN shows the registrable domain: blog.janestreet.com -> janestreet.com (co.uk style kept)."""
    parts = host.split(".")
    keep = 3 if len(parts) >= 3 and (".".join(parts[-2:]) in HOSTED or (
        len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "edu"))) else 2
    return ".".join(parts[-keep:])


def site_bit(url):
    """The '(domain)' after a story title."""
    m = re.match(r"https?://([^/?#]+)([^?#]*)", url or "")
    if not m:
        return ""
    host = registrable(m.group(1).lower().split(":")[0])
    segs = [s for s in m.group(2).split("/") if s]
    if host in PATH_SITES and segs:
        return f" ({host}/{segs[0].lower()})"
    return f" ({host})"


PATH_SITES = {"github.com", "twitter.com", "x.com", "medium.com", "youtube.com", "reddit.com", "gitlab.com",
              "substack.com", "linkedin.com", "bsky.app", "mastodon.social"}

HEADER = "Hacker Newsnew | past | comments | ask | show | jobs | submit login"
FOOTER = "Guidelines | FAQ | Lists | API | Security | Legal | Apply to YC | Contact\n\nSearch:"


REPLY_WINDOW = 14 * 86400  # the comment form and the "reply" links go away after 14 days


def visible_tree(cache):
    """Comments in page order: [(item, depth, has_prev, has_next)] from the cached DFS.
    A kid that was not fetched (past the fetch budget) counts as visible but is not rendered."""
    comments = cache["comments"]

    def shown(c):  # dead comments are hidden; a deleted one only shows while a reply shows
        if c is None:
            return True  # not fetched: assume visible
        if c.get("dead"):
            return False
        return not c.get("deleted") or any(shown(comments.get(str(k), None)) for k in c.get("kids", []))

    def kids(item):
        out = []
        for k in item.get("kids", []):
            c = comments.get(str(k), None) if str(k) in comments else None
            if c is None and str(k) in comments:
                continue  # the API returned null
            if shown(c):
                out.append(c)
        return out

    rows = []

    def walk(item, depth, outer_next):
        ks = kids(item)
        for i, c in enumerate(ks):
            if c is None:
                return
            more = i + 1 < len(ks) or outer_next
            rows.append((c, depth, i > 0, more))
            walk(c, depth + 1, more)

    walk(cache["item"], 0, False)
    return rows


def render_item(cache, now):
    item = cache["item"]
    if not item:
        return None
    t = item.get("type")
    lines = [HEADER, ""]
    if t not in ("story", "job", "poll"):
        return None  # comment/pollopt pages: not rendered, see report
    flag = "[flagged] " if item.get("flagged") else ("[dead] " if item.get("dead") else "")
    lines.append(f"{flag}{item.get('title', '')}{site_bit(item.get('url'))}")
    if t == "job":
        lines.append(age_str(item["time"], now))
    else:
        n, pts = item.get("descendants", 0), item.get("score", 0)
        tail = (f"{n}\u00a0comment{'' if n == 1 else 's'}" if n else
                "discuss" if now - item["time"] < REPLY_WINDOW else "")
        lines.append((f"{pts} point{'' if pts == 1 else 's'} by {item.get('by', '')} "
                      f"{age_str(item['time'], now)} | past | favorite | {tail}").rstrip(" |"))
    if item.get("text"):
        lines += ["", html_text(item["text"])]
    if now - item["time"] < REPLY_WINDOW:
        lines += ["", "\u00a0help"]
    for c, depth, has_prev, has_next in visible_tree(cache):
        links = (["root"] if depth >= 2 else []) + (["parent"] if depth >= 1 else []) \
            + (["prev"] if has_prev else []) + (["next"] if has_next else [])
        head = f"{c.get('by', '[deleted]')} {age_str(c['time'], now)}" + "".join(f" | {x}" for x in links) + " [–]"
        lines += ["", head]
        if c.get("deleted"):
            continue
        lines += ["", html_text(c.get("text"))]
        if now - c["time"] < REPLY_WINDOW:
            lines += ["", "reply"]
    lines += ["", FOOTER]
    return "\n".join(lines)


def render_user(cache, now):
    u = cache["user"]
    if not u:
        return None
    created = time.strftime("%B %-d, %Y", time.gmtime(u["created"]))
    lines = [HEADER, "", f"user: {u['id']}", f"created: {created}", f"karma: {u.get('karma', 0)}"]
    if u.get("about"):
        lines.append(f"about: {html_text(u['about'])}")
    lines += ["", "submissions", "comments", "favorites"]  # the browser's innerText has no footer here
    return "\n".join(lines)


def title_of(kind, cache):
    if kind == "user":
        return f"Profile: {cache['user']['id']} | Hacker News"
    item = cache["item"]
    t = item.get("title") or ""
    if item.get("flagged"):
        pass
    return f"{t} | Hacker News" if t else "Hacker News"


def load_cache(kind, id_):
    p = f"{CACHE}/{'user-' if kind == 'user' else ''}{id_}.json"
    return json.load(open(p)) if os.path.exists(p) else None


def render(kind, id_, now):
    cache = load_cache(kind, id_)
    if not cache:
        return None
    return (render_item if kind == "item" else render_user)(cache, now)


def cmd_render(a):
    m = ITEM_RE.match(a.target)
    kind, id_ = m.groups() if m else ("item", a.target)
    text = render(kind, id_, time.time())
    print(text if text is not None else "(nothing to render)")


# ------------------------------------------------------------------ memory_text.cc

def normalize_page_text(text, max_bytes):
    out, newlines, space = bytearray(), 0, False
    for ch in text:
        b = ch.encode()
        if len(out) >= max_bytes + 4:
            break
        if ch in "\r\n":
            newlines += 1
            space = False
        elif ch in " \t\f\v":
            space = not newlines
        else:
            if out:
                if newlines:
                    out += b"\n\n" if newlines > 1 else b"\n"
                elif space:
                    out += b" "
            newlines, space = 0, False
            out += b
    if len(out) > max_bytes:
        out = out[:max_bytes]
        while out and (out[-1] & 0xC0) == 0x80 or (out and out[-1] >= 0xC0):  # cut on a UTF-8 boundary
            out.pop()
        out = bytearray(bytes(out).decode("utf-8", "ignore").rstrip(" \t\r\n\f\v").encode())
    return bytes(out)  # bytes: all offsets in this file are byte offsets, like the C++


def content_hash(b):
    return hashlib.sha256(b).hexdigest()[:32]


def page_id(url):
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def _chunk_end(t, start, target):
    hard = start + target
    if hard >= len(t):
        return len(t)
    window = t[start:start + target]
    min_len = target // 2
    para = window.rfind(b"\n\n")
    if para != -1 and para >= min_len:
        return start + para
    for i in range(len(window), min_len, -1):
        c = window[i - 1:i]
        if c in (b".", b"!", b"?", b"\n") and (i == len(window) or window[i:i + 1] in (b" ", b"\n")):
            return start + i
    sp = window.rfind(b" ")
    if sp != -1 and sp >= min_len:
        return start + sp
    pos = hard
    while pos > start + 1 and pos < len(t) and (t[pos] & 0xC0) == 0x80:
        pos -= 1
    return pos


def chunk_text(t, target=CHUNK_TARGET, overlap=CHUNK_OVERLAP, max_chunks=MAX_CHUNKS):
    chunks, start = [], 0
    while start < len(t) and len(chunks) < max_chunks:
        end = _chunk_end(t, start, target)
        piece = t[start:end].strip(b" \t\n\r\f\v")
        if piece:
            chunks.append(piece.decode())
        if end >= len(t):
            break
        nxt = max(end - overlap if end > overlap else 0, start + 1)
        ws = [p for p in (t.find(b" ", nxt), t.find(b"\n", nxt)) if p != -1]
        word = min(ws) if ws else -1
        if word != -1 and word < end:
            nxt = word + 1
        while nxt < len(t) and (t[nxt] & 0xC0) == 0x80:
            nxt += 1
        start = nxt
    return chunks


def embed_document_text(title, chunk):  # PromptStyle::kEmbeddingGemma
    return f"title: {title or 'none'} | text: {chunk}"


def prepare_embedding(v, dim=DIM):
    s = sum(float(x) * float(x) for x in v[:dim])
    if len(v) < dim or not math.isfinite(s) or s <= 0:
        return None
    n = math.sqrt(s)
    return [x / n for x in v[:dim]]


def vector_param(v):  # VectorParam(): rounded to 6 decimals like the JSON the browser sends
    return [round(float(x) * 1e6) / 1e6 for x in v]


# ------------------------------------------------------------------ embedder (C ABI)

class Embedder:
    def __init__(self):
        self.lib = lib = ctypes.CDLL(LIB)
        F = ctypes.POINTER(ctypes.c_float)
        lib.cl_init.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p)]
        lib.cl_embed.argtypes = [ctypes.c_char_p, ctypes.POINTER(F), ctypes.POINTER(ctypes.c_size_t),
                                 ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_char_p)]
        lib.cl_free_floats.argtypes = [F, ctypes.c_size_t]
        err = ctypes.c_char_p()
        if lib.cl_init(MODELS.encode(), ctypes.byref(err)) != 0:
            raise RuntimeError(f"cl_init: {err.value}")

    def embed(self, texts):
        body = json.dumps({"model": MODEL, "input": texts}).encode()
        p = ctypes.POINTER(ctypes.c_float)()
        n, d, e = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_char_p()
        rc = self.lib.cl_embed(body, ctypes.byref(p), ctypes.byref(n), ctypes.byref(d), ctypes.byref(e))
        if rc != 0:
            raise RuntimeError(f"cl_embed {rc}: {e.value}")
        out = [p[i * d.value:(i + 1) * d.value] for i in range(n.value)]
        self.lib.cl_free_floats(p, n.value * d.value)
        return out


# ------------------------------------------------------------------ plan (chunks + embeddings)

def load_staging(path):
    rows = {}
    if os.path.exists(path):
        for line in open(path):
            d = json.loads(line)
            rows[d["url"]] = d
    return rows


def cmd_plan(a):
    todo = pick(a)
    now = time.time()
    done = load_staging(a.staging)
    emb = None
    n_new = n_skip = n_chunks = 0
    t0 = time.time()
    with open(a.staging, "a") as out:
        for kind, id_, url in todo:
            if url in done:
                continue
            cache = load_cache(kind, id_)
            text = render(kind, id_, now) if cache else None
            if text is None:
                n_skip += 1
                print(f"skip {url}: no cache or nothing to render", file=sys.stderr)
                continue
            title = title_of(kind, cache)
            norm = normalize_page_text(text, MAX_TEXT)
            row = {"url": url, "host": HOST, "title": title, "textLen": len(norm), "hash": None, "chunks": []}
            if len(norm) >= MIN_TEXT:
                row["hash"] = content_hash(norm)
                pieces = chunk_text(norm)
                emb = emb or Embedder()
                vecs = []
                for i in range(0, len(pieces), EMBED_BATCH):
                    vecs += emb.embed([embed_document_text(title, p) for p in pieces[i:i + EMBED_BATCH]])
                for n, (p, v) in enumerate(zip(pieces, vecs)):
                    e = prepare_embedding(v)
                    row["chunks"].append({"n": n, "text": p, "e": vector_param(e) if e else None})
                n_chunks += len(pieces)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            n_new += 1
            if n_new % 25 == 0:
                print(f"planned {n_new} pages, {n_chunks} chunks, {time.time() - t0:.0f}s", flush=True)
    print(f"plan: {n_new} new pages, {n_chunks} chunks, {n_skip} skipped, staging has "
          f"{len(load_staging(a.staging))} pages -> {a.staging}")


# ------------------------------------------------------------------ write

def write_statements():
    """kWriteBatch, read from memory_queries.cc when present (single source of truth)."""
    src = open(f"{MEMORY_SRC}/memory_queries.cc").read()
    block = re.search(r"kWriteBatch\[\] = \{(.*?)\n\};", src, re.S).group(1)
    stmts = []
    for entry in re.findall(r"\((\s*\".*?\")\),|(\"[^\"\n]*\"),", block, re.S):
        lits = re.findall(r'"((?:[^"\\]|\\.)*)"', entry[0] or entry[1])
        stmts.append("".join(lits))
    return stmts


def session_id(run):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"caracol-hn-import:session:{run}"))


def visit_id(url):  # deterministic: a rerun updates the visit instead of adding one
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"caracol-hn-import:visit:{url}"))


def relate(store, script, params=None, check=True):
    """Run a script on stdin; .begin/.commit make it one transaction (rolled back on error)."""
    cmd = [RELATE, "query", "-d", store, "--mode", "jsonl", "--max-rows", "0"]
    for k, path in (params or {}).items():
        cmd += ["--fetch-params", f"{k}={path}"]
    r = subprocess.run(cmd, input=script, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"relate exit {r.returncode}: {r.stdout.strip()[:600]} {r.stderr.strip()[:300]}")
    return r


def rows(store, cypher, **params):
    cmd = [RELATE, "query", "-d", store, "--mode", "jsonl", "--max-rows", "0"]
    if store == REAL_STORE:
        cmd.insert(2, "--read-only=live")
    for k, v in params.items():
        cmd += ["--param", f"{k}={json.dumps(v)}"]
    r = subprocess.run(cmd + [cypher], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"relate exit {r.returncode}: {r.stdout.strip()[:400]} {r.stderr.strip()[:300]}")
    return [json.loads(l) for l in r.stdout.splitlines() if l.strip()]


def cmd_write(a):
    stmts = write_statements()
    assert len(stmts) == 11, f"expected 11 write statements, got {len(stmts)}"
    staged = list(load_staging(a.staging).values())
    if a.ids or a.limit:
        keep = {u for _, _, u in pick(a)}
        staged = [r for r in staged if r["url"] in keep]
    if a.store == REAL_STORE and not a.i_am_sure:
        sys.exit("refusing to write the real store without --i-am-sure (the browser must be closed)")
    # idempotent: a page with the stored hash is already there; hashless pages go through MERGE again
    have = {}
    for i in range(0, len(staged), 200):
        urls = [r["url"] for r in staged[i:i + 200]]
        for r in rows(a.store, "UNWIND $urls AS u OPTIONAL MATCH (p:Page {url: u}) RETURN u AS url, p.hash AS hash",
                      urls=urls):
            have[r["url"]] = r["hash"]
    todo = [r for r in staged if not (r["hash"] and have.get(r["url"]) == r["hash"])]
    print(f"{len(staged)} staged, {len(staged) - len(todo)} already stored with the same hash, {len(todo)} to write")
    run = a.run or time.strftime("%Y%m%dT%H%M%S")
    sid = session_id(run)
    tmpdir = os.path.dirname(a.staging)
    for i in range(0, len(todo), BATCH_PAGES):
        batch = todo[i:i + BATCH_PAGES]
        at = time.time() * 1000
        pages, chunks, visits = [], [], []
        for j, r in enumerate(batch):
            page_at = round(at + j)  # ms; the browser stamps each visit with its own time
            pages.append({"url": r["url"], "host": r["host"], "title": r["title"], "at": page_at,
                          "hash": r["hash"], "textLen": r["textLen"]})
            if r["hash"]:
                for c in r["chunks"]:
                    chunks.append({"id": f"{page_id(r['url'])}:{c['n']}", "url": r["url"], "n": c["n"],
                                   "text": c["text"], "hash": r["hash"], "e": c["e"]})
            visits.append({"id": visit_id(r["url"]), "url": r["url"], "session": sid, "at": page_at,
                           "dwellMs": 0, "transition": "typed", "prev": None, "from": None})
        b = {"sessions": [{"id": sid, "at": round(at)}], "pages": pages, "chunks": chunks, "visits": visits}
        pf = f"{tmpdir}/.hn-batch-params.json"
        json.dump(b, open(pf, "w"), ensure_ascii=False)
        dimf = f"{tmpdir}/.hn-batch-dim.json"
        open(dimf, "w").write(str(DIM))
        script = ".begin\n" + "".join(s + ";\n" for s in stmts) + ".commit\n"
        relate(a.store, script, {"b": pf, "dim": dimf})
        print(f"wrote {min(i + BATCH_PAGES, len(todo))}/{len(todo)} pages", flush=True)
    for f in (".hn-batch-params.json", ".hn-batch-dim.json"):
        if os.path.exists(f"{tmpdir}/{f}"):
            os.remove(f"{tmpdir}/{f}")
    print(f"done: session {sid}")


# ------------------------------------------------------------------ verify / checks

def cmd_verify(a):
    staged = load_staging(a.staging)
    if a.ids or a.limit:
        keep = {u for _, _, u in pick(a)}
        staged = {u: r for u, r in staged.items() if u in keep}
    bad = []
    urls = list(staged)
    got = {}
    for i in range(0, len(urls), 100):
        for r in rows(a.store, "UNWIND $urls AS u MATCH (p:Page {url: u}) "
                      "OPTIONAL MATCH (p)-[:HAS_CHUNK]->(c:Chunk) "
                      "RETURN p.url AS url, p.title AS title, p.hash AS hash, p.textLen AS tl, p.firstSeen AS fs, "
                      "p.lastSeen AS ls, p.capturedAt AS ca, c.id AS cid, c.n AS n, c.text AS text, c.hash AS ch, "
                      "c.at AS cat, size(c.embedding) AS dim, c.embedding AS emb, "
                      "COUNT { MATCH (p)-[:ON_SITE]->(:Site {host: 'news.ycombinator.com'}) } AS site, "
                      "COUNT { MATCH (p)<-[:OF]-(:Visit)-[:IN_SESSION]->(:Session) } AS visits",
                      urls=urls[i:i + 100]):
            got.setdefault(r["url"], []).append(r)
    n_chunks = n_vec = 0
    for url, st in staged.items():
        g = got.get(url)
        if not g:
            bad.append(f"{url}: page missing")
            continue
        p = g[0]
        if p["title"] != st["title"]:
            bad.append(f"{url}: title {p['title']!r} != {st['title']!r}")
        if p["hash"] != st["hash"] or p["tl"] != (st["textLen"] if st["hash"] else None):
            bad.append(f"{url}: hash/textLen {p['hash']} {p['tl']} != {st['hash']} {st['textLen']}")
        if p["site"] != 1 or p["visits"] < 1:
            bad.append(f"{url}: site={p['site']} visits={p['visits']}")
        cs = {r["n"]: r for r in g if r["cid"]}
        if set(cs) != {c["n"] for c in st["chunks"]}:
            bad.append(f"{url}: chunk numbers {sorted(cs)} != {[c['n'] for c in st['chunks']]}")
        for c in st["chunks"]:
            r = cs.get(c["n"])
            if not r:
                continue
            n_chunks += 1
            if r["cid"] != f"{page_id(url)}:{c['n']}" or r["text"] != c["text"] or r["ch"] != st["hash"]:
                bad.append(f"{url}:{c['n']}: id/text/hash differ")
            if r["cat"] != p["ls"]:
                bad.append(f"{url}:{c['n']}: chunk.at != page.lastSeen")
            if r["dim"] != DIM or not r["emb"]:
                bad.append(f"{url}:{c['n']}: embedding dim {r['dim']}")
            else:
                n_vec += 1
                cos = sum(x * y for x, y in zip(r["emb"]["values"], c["e"]))
                if cos < 0.99999:
                    bad.append(f"{url}:{c['n']}: stored vector differs from staged (cos {cos})")
    print(f"pages present {len(staged) - sum('page missing' in b for b in bad)}/{len(staged)}; "
          f"chunks {n_chunks}; vectors {n_vec}; problems {len(bad)}")
    for b in bad[:20]:
        print("  " + b)
    shape(a)
    return 1 if bad else 0


def shape_of(store, url):
    """Labels, property names with value types and relationship shapes around one page."""
    q = lambda c: rows(store, c, u=url)
    props = lambda match, n: sorted(r["k"] for r in q(
        f"{match} UNWIND keys({n}) AS k RETURN DISTINCT k + ': ' + valueType({n}[k]) AS k"))
    p = "MATCH (p:Page {url: $u})"
    out = {
        "Page": props(p, "p"),
        "Chunk": props(p + "-[:HAS_CHUNK]->(c:Chunk)", "c"),
        "Visit": props(p + "<-[:OF]-(v:Visit)", "v"),
        "Session": props(p + "<-[:OF]-(:Visit)-[:IN_SESSION]->(s:Session)", "s"),
        "Site": props(p + "-[:ON_SITE]->(s:Site)", "s"),
    }
    # NEXT / CAME_FROM link a browser tab's visits; imported visits are not in a chain
    out["relationships"] = sorted(x for x in {f"({r['a']})-[:{r['t']}]->({r['b']})" for r in q(
        p + "-[r]-() RETURN labels(startNode(r))[0] AS a, type(r) AS t, labels(endNode(r))[0] AS b")} | {
        f"({r['a']})-[:{r['t']}]->({r['b']})" for r in q(
        p + "<-[:OF]-(v:Visit) MATCH (v)-[r]-() RETURN labels(startNode(r))[0] AS a, type(r) AS t, "
        "labels(endNode(r))[0] AS b")} if "NEXT" not in x and "CAME_FROM" not in x)
    return out


def shape(a):
    staged = list(load_staging(a.staging))
    ours = next((u for u in staged if rows(a.store, "MATCH (:Visit {id: $v})-[:OF]->(p:Page)-[:HAS_CHUNK]->() "
                                                    "RETURN p.url AS u LIMIT 1", v=visit_id(u))), None)
    # a browser page whose visit is first of its chain (no prev), like ours
    ref = rows(REAL_STORE, "MATCH (p:Page)<-[:OF]-(v:Visit) WHERE p.url STARTS WITH 'https://news.ycombinator.com/item' "
               "AND p.hash IS NOT NULL AND v.prevId IS NULL AND v.fromId IS NULL RETURN p.url AS u "
               "ORDER BY p.lastSeen DESC LIMIT 1") or rows(REAL_STORE, "MATCH (p:Page)<-[:OF]-(:Visit) WHERE p.url "
               "STARTS WITH 'https://news.ycombinator.com/item' AND p.hash IS NOT NULL RETURN p.url AS u LIMIT 1")
    if not (ours and ref):
        print("shape: no imported page with chunks or no browser-stored reference found")
        return
    s_ours, s_ref = shape_of(a.store, ours), shape_of(REAL_STORE, ref[0]["u"])
    print(f"shape compare: imported {ours}  vs  browser-stored {ref[0]['u']}")
    same = True
    for k in s_ref:
        ok = s_ours[k] == s_ref[k]
        same &= ok
        print(f"  {'same' if ok else 'DIFF'}  {k}: {s_ours[k]}" + ("" if ok else f"   (browser: {s_ref[k]})"))
    print("shape equal" if same else "shape DIFFERS")


def cmd_embed_check(a):
    emb = Embedder()
    rs = rows(REAL_STORE, "MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE p.url STARTS WITH 'https://news.ycombinator.com/item' "
              f"RETURN p.title AS title, c.text AS text, c.embedding AS e ORDER BY c.id LIMIT {a.n}")
    worst = 1.0
    for r in rs:
        v = prepare_embedding(emb.embed([embed_document_text(r["title"], r["text"])])[0])
        cos = sum(x * y for x, y in zip(v, r["e"]["values"]))
        worst = min(worst, cos)
        print(f"cosine {cos:.6f}  {r['title'][:50]}")
    print(f"worst cosine {worst:.6f} over {len(rs)} stored chunks")
    return 0 if worst >= 0.999 else 1


def cmd_compare(a):
    """Render the cached items the browser already stored and compare hash / chunks / text."""
    ref = {}
    for d in rows(REAL_STORE, "MATCH (p:Page)-[:HAS_CHUNK]->(c:Chunk) WHERE p.url STARTS WITH 'https://news.ycombinator.com/item' "
                  "RETURN p.url AS url, p.hash AS hash, p.capturedAt AS at, c.n AS n, c.text AS text"):
        r = ref.setdefault(d["url"], {"hash": d["hash"], "at": d["at"], "chunks": {}})
        r["chunks"][d["n"]] = d["text"]
    import difflib
    stats = {"pages": 0, "hash_equal": 0, "chunk_equal": 0, "chunks": 0}
    ratios, worst = [], []
    for url, r in ({} if a.show else ref).items():
        m = ITEM_RE.match(url)
        if not m or m.group(1) != "item" or not os.path.exists(f"{CACHE}/{m.group(2)}.json"):
            continue
        cache = load_cache("item", m.group(2))
        text = render_item(cache, r["at"] / 1000)
        if text is None:
            continue
        norm = normalize_page_text(text, MAX_TEXT)
        ours = chunk_text(norm) if len(norm) >= MIN_TEXT else []
        stats["pages"] += 1
        stats["hash_equal"] += content_hash(norm) == r["hash"]
        theirs = [r["chunks"][k] for k in sorted(r["chunks"])]
        for x, y in zip(ours, theirs):
            stats["chunks"] += 1
            stats["chunk_equal"] += x == y
        sa, sb = "\n".join(ours), "\n".join(theirs)
        ratio = difflib.SequenceMatcher(None, sa, sb, autojunk=False).ratio() if sa != sb else 1.0
        ratios.append(ratio)
        worst.append((ratio, url))
    worst.sort()
    print(json.dumps(stats), f"mean text similarity {sum(ratios) / max(len(ratios), 1):.4f}")
    for ratio, url in worst[: a.worst]:
        print(f"  {ratio:.3f} {url}")
    if a.show:
        url = a.show if a.show.startswith("http") else f"https://{HOST}/item?id={a.show}"
        r = ref[url]
        cache = load_cache("item", url.split("=")[1])
        norm = normalize_page_text(render_item(cache, r["at"] / 1000), MAX_TEXT)
        sb = "\n".join(r["chunks"][k] for k in sorted(r["chunks"]))
        sa = "\n".join(chunk_text(norm))
        sys.stdout.writelines(difflib.unified_diff(sb.splitlines(True), sa.splitlines(True), "browser", "api", n=1))


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, **kw):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        if kw.get("pick"):
            p.add_argument("--limit", type=int)
            p.add_argument("--ids", nargs="*")
        if kw.get("staging"):
            p.add_argument("--staging", default=STAGING)
        if kw.get("store"):
            p.add_argument("--store", required=True)
        return p

    add("targets", cmd_targets)
    add("fetch", cmd_fetch, pick=1)
    p = add("render", cmd_render)
    p.add_argument("target")
    add("plan", cmd_plan, pick=1, staging=1)
    p = add("write", cmd_write, pick=1, staging=1, store=1)
    p.add_argument("--run", help="import run name (session id derives from it); default: now")
    p.add_argument("--i-am-sure", action="store_true", help="allow the real store")
    add("verify", cmd_verify, pick=1, staging=1, store=1)
    p = add("embed-check", cmd_embed_check)
    p.add_argument("-n", type=int, default=5)
    p = add("compare", cmd_compare)
    p.add_argument("--worst", type=int, default=10)
    p.add_argument("--show")
    a = ap.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == "__main__":
    main()
