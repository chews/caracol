// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_PREF_NAMES_H_
#define CHROME_BROWSER_CARACOL_PREF_NAMES_H_

// Every Caracol pref name, in one list. All are per-profile prefs.
// Registration: caracol::RegisterProfilePrefs() (caracol_prefs.cc, owner
// `platform`) registers the tabfs and memory prefs itself and calls
// caracol::intelligence::RegisterProfilePrefs() for the intelligence prefs
// (owner `intel`, because their defaults are data it owns).
// A new pref: ask `platform` to add the name here.

namespace caracol::prefs {

// TabFS. String: "off" | "read_only" | "read_write". Default "off".
inline constexpr char kTabFsMode[] = "caracol.tabfs.mode";
inline constexpr char kTabFsModeOff[] = "off";
inline constexpr char kTabFsModeReadOnly[] = "read_only";
inline constexpr char kTabFsModeReadWrite[] = "read_write";
// Bool. Allow routes that run script in a page. Default false.
inline constexpr char kTabFsAllowScripts[] = "caracol.tabfs.allow_scripts";
// String: "fileprovider" | "fuse-t" | "macfuse" (parsed by
// tabfs/tabfs_backends.h). Default "fileprovider".
inline constexpr char kTabFsBackend[] = "caracol.tabfs.backend";
inline constexpr char kTabFsBackendDefault[] = "fileprovider";

// Memory graph. Bool, default false.
inline constexpr char kMemoryEnabled[] = "caracol.memory.enabled";
// Bool, default false. True: indexing paused, search still works.
inline constexpr char kMemoryPaused[] = "caracol.memory.paused";
// List of strings (host patterns), default empty. Never indexed.
inline constexpr char kMemoryDenylist[] = "caracol.memory.denylist";
// List of dicts {at (JS ms), question, answer, profile, sources: [{n, title,
// url}]}, newest first, at most 50 (memory/ask_history.h). The previous
// questions of chrome://caracol/ask. Not synced. Default empty.
inline constexpr char kAskHistory[] = "caracol.ask.history";

// Intelligence (registered by `intel`; types and defaults in
// contracts/intelligence.md section 3).
// Bool, default false.
inline constexpr char kIntelligenceEnabled[] = "caracol.intelligence.enabled";
// List of dicts, default: the built-in profiles.
inline constexpr char kIntelligenceProfiles[] = "caracol.intelligence.profiles";
// String profile id. Default "anthropic".
inline constexpr char kIntelligenceChatProfile[] =
    "caracol.intelligence.chat_profile";
// String profile id. Default "local".
inline constexpr char kIntelligenceEmbedProfile[] =
    "caracol.intelligence.embed_profile";

}  // namespace caracol::prefs

#endif  // CHROME_BROWSER_CARACOL_PREF_NAMES_H_
