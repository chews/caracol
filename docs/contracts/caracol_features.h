// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_CARACOL_FEATURES_H_
#define CHROME_BROWSER_CARACOL_CARACOL_FEATURES_H_

#include "base/feature_list.h"

namespace caracol {

// The one switch for all Caracol behaviour. On by default; every capability
// is still off until its own pref is on. --disable-features=Caracol turns
// all of Caracol off (stock behaviour). Defined in caracol_features.cc.
BASE_DECLARE_FEATURE(kCaracol);

// Shorthand for base::FeatureList::IsEnabled(kCaracol). Any thread.
bool IsCaracolEnabled();

}  // namespace caracol

#endif  // CHROME_BROWSER_CARACOL_CARACOL_FEATURES_H_
