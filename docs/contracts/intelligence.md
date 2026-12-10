# Contract: IntelligenceService (owner: `intel`)

Status: **published 2026-12-07**, v1.4 (v1.1: SaveProfile returns the id; v1.2: `ProviderProfile::loopback`, `GetEmbeddingProfile()`, review fixes T1-S11/S12, C4, C9, C10; v1.3: the local helper — built-in `local-embed`, lazy start, `GetLocalModelStatus`/`DownloadLocalModel`, `local_model.h`; v1.4: the local model is a utility process over Mojo, not a helper: no endpoint, no token, no "starting" error). Headers (also [intelligence_local_model.h](intelligence_local_model.h)):
[intelligence_service.h](intelligence_service.h) and [intelligence_chat_types.h](intelligence_chat_types.h)
(copies of the overlay's `intelligence_service.h` and `chat_types.h`; include the overlay paths).
Changes go through `lead`. Pref names are `platform`'s (`pref_names.h`, `caracol::prefs::kIntelligence*`);
feature `caracol::kCaracol` (`caracol_features.h`).

## 1. What callers get

| Call | Use | Result |
|---|---|---|
| `Chat(ChatRequest, on_text, on_done)` | Chat with the selected chat profile (or `request.profile_id`) | `on_text` per text delta; then `on_done(ChatResult or Error)` once |
| `Embed(texts, on_done)` | Embeddings with the selected embedding profile | `on_done(EmbedResult or Error)` once |
| `GetEmbeddingModel()` | Which model the next `Embed` uses, no network | model id string |
| `GetProfiles / SaveProfile / RemoveProfile / SetChatProfile / SetEmbedProfile / SetApiKey / ListModels / TestConnection` | Settings page only (`chrome://caracol`) | |

- **Async.** UI thread in, UI thread out. Nothing blocks the UI thread.
- **Cancellable.** Each call returns `std::unique_ptr<Request>`. Destroy it to cancel; after that
  no callback runs. Keep it until `on_done`.
- **One done call.** `on_done` runs exactly once unless the `Request` is destroyed first.
- **Tool calls are whole.** Streaming assembles them; `ChatResult.tool_calls` has parsed
  `input` objects. Partial tool JSON never reaches the caller. Unparseable arguments = `kProtocol`.
- **Errors carry the endpoint's own text.** `Error.message` = `error.message` from the JSON error
  body, else the raw body (first 4 KB). The key is replaced by `[key]` in any message.
- **Getting the service:** `IntelligenceService::GetForProfile(profile)`; null when `kCaracol` is
  off or the profile is off-the-record. If `caracol.intelligence.enabled` is false, every call
  ends with `kDisabled`.

### Embedding facts (for `memory`; agreed with `memory`, review C4)

- The service reports facts only and makes no "changed" judgement.
  - `EmbedResult.profile_id`: the profile used.
  - `EmbedResult.model`: the model name the endpoint reported (information only; may be a
    deployment name or an alias), else the profile's model id.
  - `EmbedResult.dimension`: the native vector length (the service checks that all vectors have
    the same length, else `kProtocol`). The service never truncates.
  - `GetEmbeddingModel()`: the selected profile's configured model id.
  - `GetEmbeddingProfile()`: that profile, with `has_key` and `loopback` (true for the local
    model or a `localhost` / `127.0.0.0/8` / `[::1]` base URL).
- The identity rule and what to store (profile_id + configured model id; vectors stored at
  `kStoredEmbeddingDim` = 256, truncated; a native dimension < 256 is not stored: memory falls
  back to full-text search and says so) is defined only in `memory_store.md`.
- A bulk re-embed on a profile with `loopback = false` needs the owner's go-ahead (each call may
  be paid).
- Only OpenAI-style profiles can be the embedder. `SetEmbedProfile` on an Anthropic profile is
  refused; `Embed` with one returns `kNotSupported`.
- Batch size: the caller decides; keep a batch under ~64 texts / ~256 KB. Response cap 32 MB.

## 2. Profiles

`{id, name, base_url, wire_format, model, key_header, extra_headers, builtin}`; the API key is
referenced by `id` and stored apart from the profile (section 4).

| id | Built in | base_url | Format | Key |
|---|---|---|---|---|
| `anthropic` | yes, default chat | `https://api.anthropic.com` | anthropic | user enters; model picked from `GET /v1/models` |
| `local` | yes | empty: served by the local model process (Mojo), never HTTP | openai-style body, model `gemma4:e2b` | none |
| `local-embed` | yes, **default embedder** | same | openai-style body, model `embeddinggemma:300m-bf16` | none |
| `custom-<uuid>` | no | user enters | user picks `openai` or `anthropic` | user enters (optional for loopback) |

- The Anthropic origin appears only in the default value of the profiles pref (data, not logic).
- No Anthropic model list is hard-coded. The picker calls `ListModels` (`GET {base}/v1/models` for
  anthropic, `GET {base}/models` for openai); the user can also type an id. The two local
  model names are the library's fixed models (`helpers/llm/RULLAMA-PLAN.md`).
- A profiles pref saved before a built-in existed gets it added back (`WithBuiltins`).
- **Local model (utility process, `chrome/services/caracol_llm`):** one browser-wide process
  serves both local profiles of every profile. `IntelligenceServiceFactory` installs a launcher
  (`SetLocalModelLauncher`, `content::ServiceProcessHost::Launch<caracol_llm::mojom::LocalModel>`,
  display name "Caracol Local Model", `--caracol-models-dir=<browser data dir>/models`;
  `kNoSandbox`, reason on the mojom). The process starts **lazily**, on the first request that
  resolves to `local` or `local-embed` (also `GetLocalModelStatus`, `DownloadLocalModel`); there is
  no "starting, try again" error any more: the request waits for the process. Requests are Mojo
  calls, not HTTP: `Embed(body)`, `Chat(body, ChatClient)` (text through `OnText`,
  `OnDone(finish, error_json)` ends it; closing the pipe cancels, so destroying the `Request` stops
  the model), `Status()`, `Download(name)`. Bodies are the OpenAI JSON the C library takes
  (`chrome/services/caracol_llm/caracol_llm.h`, loaded with dlopen from the framework's
  `Libraries`).
  - Errors: the library's `{"error":{"message","type","status"}}` becomes `kHttp` with that
    status (status 0: `kNetwork`); an unreadable body is `kProtocol`; a process that stops or
    crashes gives `kNetwork` "The local model stopped." for each pending request; the next
    request starts a new process. No launcher installed: `kNoProfile`. Intelligence off:
    `kDisabled`, and no process is started. Local chat has no time limit except
    `TestConnection`'s 60 s; local embed ends with `kNetwork` after 240 s (0.44 texts/s
    measured: keep local batches under about 64 texts).
  - **Idle rule (review L1):** after 5 minutes with no request in flight the browser asks
    `Status()`; if a model shows `"download": "running"`, or the status cannot be read, it keeps
    the process (and asks again after the next idle period); otherwise it resets the Mojo remote,
    which ends the process and frees the GPU memory. A request that arrives while the idle check
    waits for its answer keeps the process.
  - `GetStatus()["local_model_running"]` is true while the process is connected.
- `GetLocalModelStatus` / `DownloadLocalModel` call `Status()` / `Download()` over Mojo.
  `DownloadLocalModel` replies when the download has started (null error); progress shows in
  `GetLocalModelStatus`. Show the model's licence (`LocalModelInfo::license`) before the first
  download.

### Base URL rule

- Scheme must be `https`, except when the host is loopback (`localhost`, `127.0.0.0/8`, `[::1]`;
  `net::IsLocalhost`), where `http` is allowed. Anything else → `kInsecureUrl` at save time and
  again at request time.
- No user info, query or fragment in the base URL. A trailing `/` is removed.
- Redirects are refused (`redirect_mode = kError`): a key never follows a redirect.
- No cookies are sent (`credentials_mode = kOmit`).

## 3. Prefs (profile metadata only, never a key)

| Pref (`caracol::prefs::`) | Type | Default |
|---|---|---|
| `caracol.intelligence.enabled` | bool | false |
| `caracol.intelligence.profiles` | list of dict `{id, name, base_url, wire_format: "openai"\|"anthropic", model, key_header, extra_headers: dict}` | the two built-ins above, model `""` |
| `caracol.intelligence.chat_profile` | string | `"anthropic"` |
| `caracol.intelligence.embed_profile` | string | `"local-embed"` |

Profile prefs (`Preferences` file, per profile). `caracol::intelligence::RegisterProfilePrefs()`
(`chrome/browser/caracol/intelligence/intelligence_prefs.h`) registers them; `platform`'s
`caracol::RegisterProfilePrefs` calls it.

## 4. Key storage

- One key per profile id. Encrypted with Chromium's `os_crypt_async` (`Encryptor::EncryptString`
  from `g_browser_process->os_crypt_async()->GetInstance(...)`). On macOS its master key is the
  "Safe Storage" item in the login keychain (`KeychainKeyProvider`).
- Ciphertext is stored in its own file, `<profile>/Caracol/intelligence/keys.json`
  (`caracol::GetProfileDataDir(profile)`; JSON `{ "<profile id>": "<base64 ciphertext>" }`, mode 0600), written atomically on a
  thread-pool sequence (`base::ImportantFileWriter::WriteFileAtomically`). Not in prefs, not in Sync, not under the
  TabFS mount, not in this repo.
- Plaintext lives only in memory, only while a request is built. Never logged (no `VLOG` of
  headers or bodies), never in `Error.message` (redacted), never returned by any getter:
  `GetProfiles()` exposes only `has_key`.
- `RemoveProfile` deletes the key. Deleting the profile folder deletes the file.
- `SetApiKey(id, "")` deletes the key (the page's "Remove key").
- `SaveProfile` on a custom profile whose normalized base URL changes origin (scheme, host or
  port) deletes its key at once (`has_key` is false on return), so no request sends a key to a
  host it was not entered for (review UI1). A path-only change keeps the key.

## 5. Wire formats (exact)

`{base}` = the profile's base URL without trailing slash. Chat and embed are `POST` with a JSON
body (`Content-Type: application/json`, `stream: true` for chat); the model list is a `GET`. Profile `extra_headers` are applied
last and override defaults.

### OpenAI style

| Call | Request |
|---|---|
| Chat | `POST {base}/chat/completions` |
| Embed | `POST {base}/embeddings` |
| Models | `GET {base}/models` |
| Auth | `Authorization: Bearer <key>` (or `<key_header>: <key>`); omitted when no key (loopback) |
| Accept | `text/event-stream` for chat |

Chat body:
```json
{"model": "...", "stream": true,
 "messages": [
   {"role": "system", "content": "..."},
   {"role": "user", "content": "..."},
   {"role": "assistant", "content": "..." | null,
    "tool_calls": [{"id": "call_1", "type": "function",
                    "function": {"name": "get_weather", "arguments": "{\"city\":\"Paris\"}"}}]},
   {"role": "tool", "tool_call_id": "call_1", "content": "..."}],
 "tools": [{"type": "function",
            "function": {"name": "...", "description": "...", "parameters": {JSON Schema}}}],
 "max_tokens": 1024}
```
- `tools` omitted when empty. `max_tokens` is sent (Ollama, OpenRouter, most gateways honour it).
  **Known limit (lead's decision):** OpenAI reasoning models want `max_completion_tokens` and
  reject `max_tokens`; there is no switch for it.
- Stream: `data: {chunk}` lines, ends with `data: [DONE]`. Text in
  `choices[0].delta.content`. Tool calls in `choices[0].delta.tool_calls[]`, keyed by `index`:
  the first fragment carries `id` and `function.name`, later ones append `function.arguments`.
  `finish_reason`: `stop`→kEndTurn, `tool_calls`→kToolUse, `length`→kMaxTokens.
- Error: non-2xx with `{"error": {"message": "...", "type": "..."}}`; a `data:` chunk with an
  `error` object mid-stream → `kEndpoint`.
- End of body without `[DONE]` and without a `finish_reason` → `kNetwork` ("stream ended early").

Embed body: `{"model": "...", "input": ["t1", "t2"], "encoding_format": "float"}`.
Response: `{"data": [{"index": 0, "embedding": [floats]}, ...], "model": "..."}`; sorted by `index`.

### Anthropic style

| Call | Request |
|---|---|
| Chat | `POST {base}/v1/messages` |
| Models | `GET {base}/v1/models` |
| Embed | none → `kNotSupported` |
| Auth | `x-api-key: <key>` (or `<key_header>: <key>`) |
| Version | `anthropic-version: 2026-10-21` (current per docs, fetched 2026-12-07; override via `extra_headers` for proxies that need `2023-06-01`) |
| Accept | `text/event-stream` |

Chat body:
```json
{"model": "...", "max_tokens": 1024, "stream": true, "system": "...",
 "messages": [
   {"role": "user", "content": [{"type": "text", "text": "..."}]},
   {"role": "assistant", "content": [{"type": "text", "text": "..."},
     {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Paris"}}]},
   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
     "content": "...", "is_error": false}]}],
 "tools": [{"name": "...", "description": "...", "input_schema": {JSON Schema}}]}
```
- `system` and `tools` omitted when empty. Consecutive `kTool` messages merge into one `user`
  message. No `temperature`/`top_p`/`top_k` (rejected by API version 2026-10-21).
- Stream: named SSE events `message_start` (model id), `content_block_start` (`text` or
  `tool_use` with `id`, `name`), `content_block_delta` (`text_delta.text` or
  `input_json_delta.partial_json`, appended per block `index` and parsed at
  `content_block_stop`), `message_delta` (`delta.stop_reason`: `end_turn`→kEndTurn,
  `tool_use`→kToolUse, `max_tokens`→kMaxTokens), `message_stop` (end), `ping` (ignored),
  `error` (`{"error": {"type", "message"}}` → `kEndpoint`). Unknown events and block types
  (e.g. `thinking`) are ignored.
- Error: non-2xx with `{"type": "error", "error": {"type": "...", "message": "..."}}`.
- End of body without `message_stop` → `kNetwork` ("stream ended early").
- Source: platform.claude.com/docs/en/build-with-claude/streaming, /api/messages,
  /api/versioning, /api/errors (fetched 2026-12-07).

## 6. Network

- `network::SimpleURLLoader` on the profile's browser-process URL loader factory
  (`profile->GetDefaultStoragePartition()->GetURLLoaderFactoryForBrowserProcess()`), traffic
  annotation `caracol_intelligence` (user-configured endpoint, user-initiated or memory indexer,
  setting `caracol.intelligence.enabled`).
- Chat: `DownloadAsStream`, `SetAllowHttpErrorResults(true)` so the error body is read.
- Limits (review T1-S12): an SSE line or the data of one event 1 MB; a chat response 32 MB; an
  error body 64 KB; 64 tool calls per response. Past a limit: `kProtocol`, the request stops.
- Timeouts: a chat stream ends with `kNetwork` after 300 s without a byte (reasoning models can
  be silent for minutes; Anthropic sends pings); 60 s total on embed, models and
  `TestConnection` (both its chat and its embed path).
- `TestConnection` tests the selected embedder with a one-word embed (it may not chat), any
  other profile with a 16-token chat. `SaveProfile` clears the embedder pref when the embedder
  is edited into an Anthropic-style profile.
- Headers (review T1-S11): every header name and value (the key included) is checked with
  `net::HttpUtil::IsValidHeaderName/Value` before a request; a bad one gives `kNoProfile`
  naming the header, never its value, and no request. `SetApiKey` refuses a key that is not a
  valid header value (`done(false)`). Damaged prefs therefore cannot crash the browser.
- Key store: if `os_crypt_async` does not answer in 30 s (e.g. a keychain prompt), requests
  end with `kNoKey` instead of waiting.
- **NetLog (review N6):** `chrome://net-export` elides `Authorization` but not `x-api-key`; a
  capture taken while the Anthropic profile is used contains the key. README item (Phase 9).
- **anthropic-version (review N7):** `2026-10-21` is from platform.claude.com/docs/en/api/versioning
  (fetched 2026-12-07; the page lists `2026-10-21` and `2023-06-01`). Not yet proven against the
  real API: check in the owner's manual round trip before acceptance 4. Override per profile in
  `extra_headers` if needed.
- Every callback, `SetApiKey`'s included, runs after the call returns (review C10).

## 7. Files (`chrome/browser/caracol/intelligence/`)

| GN target | Files | Deps |
|---|---|---|
| `:wire` | `sse_parser` (std only), `chat_types`, `wire_format` (decoder base, error text, model list), `openai_format`, `anthropic_format`, `chat_stream_state` (status, caps, end rules) | `//base` only |
| `:client` | `endpoint_request` (SimpleURLLoader stream/body), `provider_profiles` (pref encoding, URL rule, headers), `key_store` | network, net, url, os_crypt_async |
| `:service` | `intelligence_service.h`, `intelligence_service_impl`, `intelligence_prefs`, `local_model` (Mojo remote, launcher hook, idle rule, error and status parsers) | prefs, `:features`, `//chrome/services/caracol_llm/public/mojom`, mojo bindings |
| `:intelligence` | `intelligence_service_factory` (installs the launcher: `content::ServiceProcessHost`) | profiles, content, `:common`, `//chrome/browser:browser_process` |
| `:unit_tests` | `sse_parser_`, `wire_format_` (fixtures in `testdata/`), `chat_stream_state_`, `provider_profiles_` (incl. KeyStore), `intelligence_service_impl_unittest` (fake `LocalModel` bound in process, mock time for the idle rule) | no Profile, no `:common`; `caracol_unittests` uses `//mojo/core/test:run_all_unittests` |

`testdata/` is a copy of `helpers/llm/fixtures/`; `helpers/llm/stubs/check.sh` fails if
they differ.

## 8. Hooks (agreed with `platform` 2026-12-07)

1. `platform`'s `caracol::RegisterProfilePrefs` calls `caracol::intelligence::RegisterProfilePrefs`.
2. `platform`'s `caracol::EnsureFactoriesBuilt()` (only when `kCaracol` is on) calls
   `caracol::intelligence::IntelligenceServiceFactory::GetInstance()`
   (`intelligence_service_factory.h`). `GetForProfile` returns null before touching the factory
   when `kCaracol` is off.
3. Targets `//chrome/browser/caracol/intelligence` (the factory; deps `:common`) and
   `:unit_tests`. Everything reachable from `:unit_tests` (`:wire`, `:client`, `:service`) uses
   `//chrome/browser/caracol:features`, never `:common` (platform.md §3 link rule).
4. The factory registers the `chrome://caracol` status section `"intelligence"`.
5. The local model is started lazily by this service (section 2), not by `platform`'s start-up
   code. `:intelligence` no longer depends on `supervisor`. Patch
   `0005-caracol-utility-service.patch` registers the service in `chrome/utility/services.cc`.
