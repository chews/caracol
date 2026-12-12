#!/usr/bin/env python3
"""Check 3, settings: every message of chrome://caracol rejects bad input, and
after all of them the state is the state of a fresh profile.

The messages are sent with the page's own sendWithPromise (Runtime.evaluate on
the chrome://caracol tab), so this is the C++ validation, not the page's.
"""
import json

from cdp import Browser, CdpError, Report, Settings

OK_PROFILE = {"name": "n", "base_url": "https://a.example/v1",
              "wire_format": "openai", "model": "m"}


def profile(**changes):
    return dict(OK_PROFILE, **changes)


NOT_BOOL = [[], ["true"], [1], [None], [{}]]

# message -> argument lists that must be rejected.
BAD = {
    "caracolSetTabFsMode": [[], [1], [None], ["rw"], ["READ_WRITE"], ["read_write "],
                            [["read_write"]], ["off\u0000"]],
    "caracolSetTabFsAllowScripts": NOT_BOOL,
    "caracolSetTabFsBackend": [[], [1], [None], [True], ["FileProvider"], ["fuse_t"],
                               ["macfuse "], ["MACFUSE"], ["kext"], [["macfuse"]],
                               ["fileprovider\u0000"], [{"id": "macfuse"}]],
    "caracolSetIntelligenceEnabled": NOT_BOOL,
    "caracolSetMemoryEnabled": NOT_BOOL,
    "caracolSetMemoryPaused": NOT_BOOL,
    "caracolSaveProvider": [
        [], ["x"], [{}], [[OK_PROFILE]],
        [profile(name="")],
        [profile(name="a\nb")],
        [profile(name="x" * 5000)],
        [profile(wire_format="grpc")],
        [profile(base_url="http://example.com/v1")],          # http, not loopback
        [profile(base_url="http://127.0.0.1.evil.example/v1")],
        [profile(base_url="http://0.0.0.0:1/v1")],
        [profile(base_url="https://user:pw@a.example/v1")],
        [profile(base_url="https://a.example/v1?x=1")],
        [profile(base_url="javascript:alert(1)")],
        [profile(base_url="file:///etc/passwd")],
        [profile(base_url="https://a b.example/v1")],
        [profile(base_url="")],
        [profile(id="nope")],
        [profile(id="custom-../x")],
        [profile(id="custom-doesnotexist")],
        [profile(model="m\u0001")],
    ],
    "caracolSetApiKey": [[], ["anthropic"], ["anthropic", ""], ["anthropic", "a b"],
                         ["anthropic", "a\nb"], ["anthropic", 5], [1, "sk-x"],
                         ["nope", "sk-x"], ["custom-../x", "sk-x"],
                         ["local", "sk-x"], ["anthropic", "k" * 100000]],
    "caracolRemoveApiKey": [[], [1], ["nope"], ["custom-../x"], ["local"]],
    "caracolRemoveProvider": [[], [1], ["nope!"], ["custom-../x"]],
    "caracolSetChatProvider": [[], [1], ["nope"], ["custom-doesnotexist"]],
    "caracolSetEmbedProvider": [[], [1], ["nope"], ["custom-doesnotexist"],
                                ["anthropic"]],              # no embeddings there
    "caracolTestConnection": [[], [1], ["nope!"], ["custom-../x"]],
    "caracolListModels": [[], [1], ["bad id"], ["custom-../x"]],
    "caracolSetDenylist": [[], ["example.com"], [[1]], [["bad host!"]], [["a..b"]],
                           [["-a.example"]], [["exa mple.com"]],
                           [["https://example.com/x"]], [["e" * 300]],
                           [["h%d.example" % i for i in range(20000)]]],
    "caracolForgetSite": [[], [1], [""], ["bad host!"], ["a/b"], ["*"]],
    "caracolForgetRange": [[], [1], [5, 5], [10, 5], [None, 5], [5, None],
                           ["a", "b"], [-1, 5]],
    "caracolSearchMemory": [[], [1], ["x\u0001y"], ["q", "a"], ["q", -5],
                            ["q", None, "z"], ["q" * 100000]],
    "caracolAsk": [[], [1], [None], [""], [" \n\t "], ["a\u0001b"], ["a\rb"],
                   ["q" * 2001], [["q"]]],
    "caracolAskRemove": [[], ["1"], [-1], [None], [[1]], [{}]],
    "caracolGraphSite": [[], [1], [None], [""], [" a.com"], ["exa mple.com"], ["a.com/x"],
                         ["https://a.com"], ["e" * 254], ["a\u0001b.com"], ["a.com\n"],
                         ["b\u00fccher.de"], ["*.a.com"], [["a.com"]], [{}]],
    "caracolGraphRelated": [[], [1], [None], [""], ["not a url"], ["https://"],
                            ["ftp://a.com/x"], ["file:///etc/passwd"],
                            ["javascript:alert(1)"], ["chrome://caracol/ask"],
                            ["https://user:pw@a.com/"], ["https://user@a.com/"],
                            ["https://a.com/" + "p" * 2040], [["https://a.com/"]]],
}
# These take no input. They must answer (not hang) and change nothing.
NO_INPUT = ["caracolGetState", "caracolStartReembed", "caracolAskCancel",
            "caracolAskHistory", "caracolAskClearHistory", "caracolGraphOverview"]


def stable(state):
    """The state without the parts that change by themselves."""
    state = json.loads(json.dumps(state))
    for helper in state.get("helpers", []):
        helper.pop("age_s", None)
    state.pop("sections", None)
    return state


report = Report("03 settings")
with Browser() as browser:
    settings = Settings(browser)
    if not report.check("chrome://caracol loads", settings.title() == "Caracol",
                        settings.title()):
        report.finish()
    before = stable(settings.state())

    for message, cases in BAD.items():
        wrong = []
        for args in cases:
            shown = json.dumps(args)[:70]
            try:
                # The key messages wait for the key store (up to 30 s if the
                # keychain does not answer); everything else answers at once.
                limit = 45 if "ApiKey" in message else 10
                answer = settings.call(message, *args, timeout=limit)
            except CdpError as error:
                wrong.append(f"{shown}: no answer ({error})")
                # The page may be stuck on that promise: use a new tab.
                settings = Settings(browser)
                continue
            if answer["ok"]:
                wrong.append(f"{shown}: accepted -> {json.dumps(answer['value'])[:60]}")
        report.check(f"{message} rejects {len(cases)} bad inputs", not wrong,
                     "; ".join(wrong)[:600])

    for message in NO_INPUT:
        try:
            settings.call(message, "junk", 1, None, timeout=10)
            report.check(f"{message} answers with junk arguments", True)
        except CdpError as error:
            report.check(f"{message} answers with junk arguments", False, str(error))

    # TabFS backend: the default, the list, and a round trip of each value. Mode
    # stays off, so no backend starts (FUSE stop rule in docs/MANUAL.md, "The FUSE warning").
    tabfs = settings.state().get("tabfs", {})
    report.check("tabfs.backend defaults to fileprovider",
                 tabfs.get("backend") == "fileprovider", str(tabfs.get("backend")))
    report.check("tabfs.backends lists the three backends",
                 [b.get("id") for b in tabfs.get("backends", [])]
                 == ["fileprovider", "fuse-t", "macfuse"],
                 json.dumps(tabfs.get("backends"))[:300])
    report.check("tabfs.path is a string", isinstance(tabfs.get("path"), str),
                 repr(tabfs.get("path")))
    for value in ("fuse-t", "macfuse", "fileprovider"):
        answer = settings.call("caracolSetTabFsBackend", value, timeout=10)
        got = settings.state().get("tabfs", {})
        report.check(f"caracolSetTabFsBackend {value} round-trips",
                     answer["ok"] and got.get("backend") == value
                     and got.get("mode") == "off",
                     f"{answer} backend={got.get('backend')} mode={got.get('mode')}")

    # A built-in profile cannot be removed.
    settings.call("caracolRemoveProvider", "anthropic", timeout=10)
    after = stable(settings.state())
    report.check("the state is unchanged after all of that", before == after,
                 json.dumps(after)[:400])
    report.check("no helper was started", not after.get("helpers"),
                 str(after.get("helpers")))
    for helper in ("caracol_tabfs", "caracol_tabfs_macfuse", "relate"):
        report.check(f"no {helper} process", not browser.children(helper))

report.check("the browser did not crash", browser.process.returncode == 0,
             f"exit code {browser.process.returncode}")
browser.remove_profile()
report.finish()
