#!/usr/bin/env python3
"""Check 4, intelligence: a custom OpenAI-style profile on Ollama: model list,
one streamed chat round trip (phi4-mini), one embedding (nomic-embed-text),
and the key appears nowhere but in the encrypted key file.

Plan: Phase 5 "Verify" (custom base URL profile, key absent from prefs files),
acceptance item 4 (the custom URL + key profile in the OpenAI format).
Needs Ollama on 127.0.0.1:11434 with both models; else the network checks SKIP.

The local model (unified plan, "Local model in a utility process"): one utility
process, started on the first local request and ended after 5 minutes without use
(the idle rule; a running download keeps it). Checked here: no process before the
first request, exactly one after it, the model list, one embedding (dimension 768)
and one chat on the local models, the process gone after the idle time, a new one on
the next request.

Environment: OLLAMA (default http://127.0.0.1:11434), CHAT_MODEL, EMBED_MODEL.
  CARACOL_LLM_MODELS  A folder with the sha256-<hex> model files (for example
                      ~/.ollama/models/blobs); they are linked into the new profile's
                      models folder. Without it the embed and chat checks SKIP.
  CARACOL_LIVE_SKIP_IDLE=1  Skip the 5 minute idle wait.
  CARACOL_LIVE_DOWNLOAD=1   Also: a download keeps the process past the idle time
                            (needs the network; downloads 620 MB into the temp profile;
                            do not combine with CARACOL_LLM_MODELS).
  ANTHROPIC_KEY             Also: the Anthropic model pull-down of chrome://caracol with
                            the owner's key (listed without a click, a pick saves it, a
                            test connection works); the key is only a message argument,
                            never printed or written, removed at the end and scanned for.
"""
import json
import os
import secrets
import subprocess
import time
import urllib.request

from cdp import Browser, CdpError, Report, Settings, tree_files, wait_for

OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "phi4-mini")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
KEY = "sk-live-" + secrets.token_hex(16)   # A dummy: Ollama ignores it.
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_KEY", "")
SLOW = 90                                   # Endpoint calls: up to 60 s by design.
LOCAL_SLOW = 240                            # A cold local model loads GBs into the GPU.
IDLE_SECONDS = 300                          # kLocalModelIdleTimeout.
LOCAL_CHAT, LOCAL_EMBED = "gemma4:e2b", "embeddinggemma:300m-bf16"


def ollama_models():
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
            return [m["name"] for m in json.load(r)["models"]]
    except OSError:
        return None


def has(models, name):
    return any(m == name or m.startswith(name + ":") for m in models)


def local_model_pids(browser):
    """Pids of this browser's local model process: the utility process that has
    --caracol-models-dir under this profile's user data dir (as `pgrep -f
    caracol-models-dir`, but not another browser's)."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True,
                         text=True, timeout=10).stdout
    needle = "--caracol-models-dir=" + browser.user_data_dir
    return sorted(int(line.split(None, 1)[0]) for line in out.splitlines()
                  if needle in line)


def link_models(browser, source):
    """Links the sha256-* files of `source` into the profile's models folder;
    returns the links (removed before the key scan, which reads every file)."""
    folder = os.path.join(browser.user_data_dir, "Caracol", "models")
    os.makedirs(folder, exist_ok=True)
    links = []
    for name in os.listdir(source):
        if name.startswith("sha256-"):
            link = os.path.join(folder, name)
            if not os.path.lexists(link):
                os.symlink(os.path.join(source, name), link)
                links.append(link)
    return links


report = Report("04 intelligence")
models = ollama_models()
online = models is not None
if not online:
    report.skip("every endpoint check", f"no Ollama at {OLLAMA}")

with Browser() as browser:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        report.finish()

    # Before the switch: every request ends with "turned off".
    off = settings.call("caracolTestConnection", "anthropic", timeout=SLOW)
    report.check("with intelligence off a test does not reach any endpoint",
                 (not off["ok"]) or off["value"].get("ok") is False, str(off)[:160])

    settings.must("caracolSetIntelligenceEnabled", True)
    saved = settings.must("caracolSaveProvider", {
        "name": "Ollama on this Mac", "base_url": OLLAMA + "/v1",
        "wire_format": "openai", "model": CHAT_MODEL})
    chat_id = saved["id"] if isinstance(saved, dict) else saved
    report.check("the Ollama profile is saved with a custom- id",
                 isinstance(chat_id, str) and chat_id.startswith("custom-"), str(saved))
    stored = settings.call("caracolSetApiKey", chat_id, KEY, timeout=45)
    report.check("the dummy key is stored", stored["ok"],
                 f"{stored}; if macOS shows a keychain dialog for 'Caracol Safe "
                 "Storage', rerun with CARACOL_MOCK_KEYCHAIN=1")
    listed = {p["id"]: p for p in settings.state()["intelligence"]["profiles"]}
    report.check("the profile shows has_key and loopback, never the key",
                 listed.get(chat_id, {}).get("has_key") is True and
                 listed.get(chat_id, {}).get("loopback") is True and
                 KEY not in json.dumps(listed), str(listed.get(chat_id)))

    embed_id = None
    if online:
        answer = settings.call("caracolListModels", chat_id, timeout=SLOW)
        report.check("the model list comes from the endpoint",
                     answer["ok"] and has(answer["value"], CHAT_MODEL), str(answer)[:200])

        if has(models, CHAT_MODEL):
            settings.must("caracolSetChatProvider", chat_id)
            test = settings.call("caracolTestConnection", chat_id, timeout=SLOW)
            value = test.get("value") or {}
            report.check(f"streamed chat round trip with {CHAT_MODEL}",
                         test["ok"] and value.get("ok") is True, str(test)[:300])
            if value.get("ok"):
                report.info(f"model {value.get('model')}, {value.get('latency_ms')} ms")
        else:
            report.skip("streamed chat round trip", f"Ollama has no {CHAT_MODEL}")

        if has(models, EMBED_MODEL):
            saved = settings.must("caracolSaveProvider", {
                "name": "Ollama embeddings", "base_url": OLLAMA + "/v1",
                "wire_format": "openai", "model": EMBED_MODEL})
            embed_id = saved["id"] if isinstance(saved, dict) else saved
            settings.must("caracolSetEmbedProvider", embed_id)
            test = settings.call("caracolTestConnection", embed_id, timeout=SLOW)
            value = test.get("value") or {}
            report.check(f"one embedding with {EMBED_MODEL}",
                         test["ok"] and value.get("ok") is True and
                         value.get("embed_dimension", 0) > 0, str(test)[:300])
            if value.get("ok"):
                report.info(f"dimension {value.get('embed_dimension')}, "
                            f"{value.get('latency_ms')} ms")
        else:
            report.skip("one embedding", f"Ollama has no {EMBED_MODEL}")

        # The endpoint's own error text, for a model that does not exist.
        saved = settings.must("caracolSaveProvider", {
            "name": "Wrong model", "base_url": OLLAMA + "/v1",
            "wire_format": "openai", "model": "no-such-model-caracol"})
        wrong_id = saved["id"] if isinstance(saved, dict) else saved
        test = settings.call("caracolTestConnection", wrong_id, timeout=SLOW)
        value = test.get("value") or {}
        report.check("a wrong model id shows the endpoint's own error text",
                     test["ok"] and value.get("ok") is False and
                     "no-such-model-caracol" in value.get("message", ""),
                     str(test)[:300])

    # The Anthropic model pull-down, with the owner's key.
    if ANTHROPIC_KEY:
        stored = settings.call("caracolSetApiKey", "anthropic", ANTHROPIC_KEY, timeout=45)
        if report.check("anthropic: the key is stored", stored["ok"],
                        stored.get("error", "")[:200]):
            settings.page.navigate("chrome://caracol/")
            options = "[...document.querySelectorAll('#anthropic-model option')]" \
                      ".map(o => o.value).filter(Boolean)"
            listed = wait_for(lambda: (lambda o: o if len(o) > 3 else None)(
                settings.page.evaluate(options)), SLOW, 1) or []
            report.check("anthropic: the model pull-down fills without a click",
                         len(listed) > 3, settings.page.evaluate(
                             "document.getElementById('anthropic-models-note').textContent"))
            if listed:
                pick = (sorted((m for m in listed if "haiku" in m), reverse=True) or listed)[0]
                settings.page.evaluate(
                    "(() => { const s = document.getElementById('anthropic-model');"
                    f" s.value = {json.dumps(pick)}; s.dispatchEvent(new Event('change')); }})()")
                model = lambda: next(p["model"] for p in settings.state()["intelligence"]
                                     ["profiles"] if p["id"] == "anthropic")
                report.check("anthropic: picking a model saves it",
                             wait_for(lambda: model() == pick, 10, 0.5), f"{pick} / {model()}")
                test = settings.call("caracolTestConnection", "anthropic", timeout=SLOW)
                value = test.get("value") or {}
                report.check("anthropic: the test connection works with the picked model",
                             test["ok"] and value.get("ok") is True,
                             str(value.get("message", test.get("error", "")))[:200])
        removed = settings.call("caracolRemoveApiKey", "anthropic", timeout=45)
        report.check("anthropic: the key is removed", removed["ok"],
                     removed.get("error", "")[:200])
    else:
        report.skip("the Anthropic model pull-down", "ANTHROPIC_KEY is not set")

    # A refused connection is an error, not a hang (port 9 is closed).
    saved = settings.must("caracolSaveProvider", {
        "name": "Nobody", "base_url": "http://127.0.0.1:9/v1",
        "wire_format": "openai", "model": "x"})
    dead_id = saved["id"] if isinstance(saved, dict) else saved
    test = settings.call("caracolTestConnection", dead_id, timeout=SLOW)
    report.check("a dead endpoint gives ok:false with a message",
                 test["ok"] and test["value"].get("ok") is False and
                 test["value"].get("message"), str(test)[:200])

    # ---- The local model: a utility process, lazy and idle-ended.
    local_links = link_models(browser, os.environ["CARACOL_LLM_MODELS"]) \
        if os.environ.get("CARACOL_LLM_MODELS") else []
    report.check("no local model process before the first local request",
                 local_model_pids(browser) == [], str(local_model_pids(browser)))
    listed_models = settings.call("caracolGetLocalModels", timeout=LOCAL_SLOW)
    names = [m["name"] for m in listed_models.get("value") or []]
    report.check("the local model list names both models",
                 listed_models["ok"] and sorted(names) == sorted([LOCAL_CHAT, LOCAL_EMBED]),
                 str(listed_models)[:300])
    first = local_model_pids(browser)
    report.check("the first request started exactly one local model process",
                 len(first) == 1, str(first))
    present = {m["name"]: m["present"] for m in listed_models.get("value") or []}
    report.info("status section: " + json.dumps(settings.section("intelligence"))[:160])

    if present.get(LOCAL_EMBED):
        settings.must("caracolSetEmbedProvider", "local-embed")
        test = settings.call("caracolTestConnection", "local-embed", timeout=LOCAL_SLOW)
        value = test.get("value") or {}
        # The page shows the dimension only; that the numbers are finite is
        # checked by cargo test (caracol_llm_ffi).
        report.check("local-embed makes one embedding of 768 numbers",
                     test["ok"] and value.get("ok") is True and
                     value.get("embed_dimension") == 768, str(test)[:300])
    else:
        report.skip("local-embed embedding", f"{LOCAL_EMBED} is not in the models folder")
    if present.get(LOCAL_CHAT):
        test = settings.call("caracolTestConnection", "local", timeout=LOCAL_SLOW)
        value = test.get("value") or {}
        report.check("the local chat answers", test["ok"] and value.get("ok") is True,
                     str(test)[:300])
    else:
        report.skip("local chat", f"{LOCAL_CHAT} is not in the models folder")
    report.check("local requests used the same process",
                 local_model_pids(browser) == first, str(local_model_pids(browser)))

    # The idle rule. The clock starts at the last local request.
    if os.environ.get("CARACOL_LIVE_SKIP_IDLE") == "1":
        report.skip("the process ends after 5 minutes idle", "CARACOL_LIVE_SKIP_IDLE=1")
    else:
        last_use = time.monotonic()
        wait_for(lambda: False, IDLE_SECONDS - 60 - (time.monotonic() - last_use))
        report.check("after 4 minutes the process is still there",
                     local_model_pids(browser) == first, str(local_model_pids(browser)))
        gone = wait_for(lambda: not local_model_pids(browser),
                        IDLE_SECONDS + 90 - (time.monotonic() - last_use), 5)
        report.check("5 minutes after the last use the process is gone", gone,
                     str(local_model_pids(browser)))
        report.info(f"gone after about {int(time.monotonic() - last_use)} s")
        again = settings.call("caracolGetLocalModels", timeout=LOCAL_SLOW)
        second = local_model_pids(browser)
        report.check("the next request starts a new process",
                     again["ok"] and len(second) == 1 and second != first,
                     f"{first} -> {second}")

    # Review L1: a download in progress keeps the process past the idle time.
    if os.environ.get("CARACOL_LIVE_DOWNLOAD") == "1" and not local_links:
        started = settings.call("caracolDownloadLocalModel", LOCAL_EMBED)
        report.check("a download starts", started["ok"], str(started))
        before = local_model_pids(browser)
        time.sleep(IDLE_SECONDS + 60)
        rows = {m["name"]: m for m in settings.must("caracolGetLocalModels", timeout=LOCAL_SLOW)}
        info = rows.get(LOCAL_EMBED, {})
        report.check("the process outlived the idle time while the download ran",
                     bool(before) and local_model_pids(browser) == before and
                     (info.get("download") == "running" or info.get("present")),
                     f"{before} -> {local_model_pids(browser)}; {info}")
        report.check("the download made progress", info.get("bytes_downloaded", 0) > 0,
                     str(info))
    else:
        report.skip("a download keeps the process past the idle time",
                    "set CARACOL_LIVE_DOWNLOAD=1 (network, 620 MB)")
    for link in local_links:
        os.unlink(link)  # The key scan below reads every file of the profile.

    # The key: in no answer of the page.
    state_text = json.dumps(settings.state())
    status_text = json.dumps(settings.status())
    report.check("the key is not in caracolGetState", KEY not in state_text)
    report.check("the key is not in status.json", KEY not in status_text)
    key_file = os.path.join(browser.profile_dir, "Caracol", "intelligence", "keys.json")
    report.check("the encrypted key file exists",
                 wait_for(lambda: os.path.exists(key_file), 5), key_file)
    if os.path.exists(key_file):
        mode = os.stat(key_file).st_mode & 0o777
        report.check("the key file is mode 0600", mode == 0o600, oct(mode))

    # The key follows no URL edit (review item UI1).
    edited = settings.call("caracolSaveProvider", {
        "id": chat_id, "name": "Ollama on this Mac",
        "base_url": "http://127.0.0.1:9/v1", "wire_format": "openai",
        "model": CHAT_MODEL})
    after = {p["id"]: p for p in settings.state()["intelligence"]["profiles"]}
    report.check("editing the base URL of a profile drops its stored key",
                 edited["ok"] and after[chat_id]["has_key"] is False,
                 f"{edited} has_key={after.get(chat_id, {}).get('has_key')}")

    try:
        settings.must("caracolRemoveProvider", dead_id)
        gone = dead_id not in [p["id"] for p in
                               settings.state()["intelligence"]["profiles"]]
        report.check("a custom profile can be removed", gone)
    except CdpError as error:
        report.check("a custom profile can be removed", False, str(error))

report.check("the browser exits cleanly", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")

# After exit every pref file is on disk: the key must be in none of them.
needle = KEY.encode()
leaks = []
for path in tree_files(browser.user_data_dir):
    try:
        with open(path, "rb") as f:
            if needle in f.read():
                leaks.append(os.path.relpath(path, browser.user_data_dir))
    except OSError:
        pass
report.check("no file of the user data dir contains the key", not leaks, str(leaks))
if ANTHROPIC_KEY:
    needle = ANTHROPIC_KEY.encode()
    found = []
    for path in tree_files(browser.user_data_dir):
        try:
            with open(path, "rb") as f:
                if needle in f.read():
                    found.append(os.path.relpath(path, browser.user_data_dir))
        except OSError:
            pass
    report.check("no file of the user data dir contains the Anthropic key", not found,
                 str(found))
prefs_path = os.path.join(browser.profile_dir, "Preferences")
with open(prefs_path) as f:
    prefs = json.load(f)
profiles = prefs.get("caracol", {}).get("intelligence", {}).get("profiles", [])
report.check("Preferences holds the profiles (metadata only)",
             any(p.get("name") == "Ollama on this Mac" for p in profiles) and
             not any("key" in json.dumps(p.get("extra_headers", {})).lower()
                     for p in profiles), json.dumps(profiles)[:300])
browser.remove_profile()
report.finish()
