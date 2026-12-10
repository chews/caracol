// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_CARACOL_PREFS_H_
#define CHROME_BROWSER_CARACOL_CARACOL_PREFS_H_

namespace user_prefs {
class PrefRegistrySyncable;
}

namespace caracol {

// Registers every pref in pref_names.h. Called from RegisterProfilePrefs() in
// chrome/browser/prefs/browser_prefs.cc (patch 0002), whatever the state of
// kCaracol: a registered default changes nothing and is never written.
void RegisterProfilePrefs(user_prefs::PrefRegistrySyncable* registry);

}  // namespace caracol

#endif  // CHROME_BROWSER_CARACOL_CARACOL_PREFS_H_
