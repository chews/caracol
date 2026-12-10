// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_STATUS_SECTIONS_H_
#define CHROME_BROWSER_CARACOL_STATUS_SECTIONS_H_

#include <string>
#include <vector>

#include "base/functional/callback.h"
#include "base/values.h"

class Profile;

namespace caracol {

// Returns the rows of one chrome://caracol section for `profile`, as
// {"label": value}. The page shows each value as text (strings, numbers and
// bools; nested values as JSON). Runs on the UI thread at each page refresh
// (every 2 s while the page is open), so it must be cheap and must not block.
using StatusSectionProvider =
    base::RepeatingCallback<base::DictValue(Profile*)>;

struct StatusSection {
  std::string id;     // "tabfs", "memory", "intelligence".
  std::string title;  // English; the page is not localized.
  StatusSectionProvider provider;
};

// Adds a section to chrome://caracol. UI thread. Call it once, from your
// keyed-service factory's constructor (factories are built before the first
// profile, only when kCaracol is on). Sections show in registration order.
void RegisterStatusSection(std::string id,
                           std::string title,
                           StatusSectionProvider provider);

// For the chrome://caracol page.
const std::vector<StatusSection>& GetStatusSections();

}  // namespace caracol

#endif  // CHROME_BROWSER_CARACOL_STATUS_SECTIONS_H_
