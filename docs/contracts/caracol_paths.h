// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_CARACOL_PATHS_H_
#define CHROME_BROWSER_CARACOL_CARACOL_PATHS_H_

#include "base/files/file_path.h"

class Profile;

namespace caracol {

// "<profile dir>/Caracol". Per-profile Caracol data. Each component uses its
// own subfolder: "tabfs", "memory" (relate store: "memory/graph"),
// "intelligence". Does not create the folder; create it on a MayBlock()
// sequence. Returns the original profile's folder for an OTR profile.
base::FilePath GetProfileDataDir(Profile* profile);

// "<user data dir>/Caracol". Browser-wide data: "models", "logs".
// The user data dir is "~/Library/Application Support/<Product>" (patch 0001).
base::FilePath GetBrowserDataDir();

}  // namespace caracol

#endif  // CHROME_BROWSER_CARACOL_CARACOL_PATHS_H_
