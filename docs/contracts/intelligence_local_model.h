// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_INTELLIGENCE_LOCAL_MODEL_H_
#define CHROME_BROWSER_CARACOL_INTELLIGENCE_LOCAL_MODEL_H_

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "base/functional/callback.h"
#include "base/time/time.h"
#include "base/types/expected.h"
#include "chrome/browser/caracol/intelligence/chat_types.h"
#include "chrome/services/caracol_llm/public/mojom/local_model.mojom.h"
#include "mojo/public/cpp/bindings/pending_receiver.h"

namespace caracol::intelligence {

// The local model runs in one browser-wide utility process
// (chrome/services/caracol_llm). It serves the "local" and "local-embed"
// profiles of every profile.

// Starts the utility process for `receiver`. Installed once by
// IntelligenceServiceFactory (which may depend on content; this target may
// not). UI thread.
using LocalModelLauncher = base::RepeatingCallback<void(
    mojo::PendingReceiver<caracol_llm::mojom::LocalModel>)>;
void SetLocalModelLauncher(LocalModelLauncher launcher);

// Idle rule: after this long without a pending reply the process is ended
// (and its GPU memory freed), unless a model download is running or the
// status is unreadable.
inline constexpr base::TimeDelta kLocalModelIdleTimeout = base::Minutes(5);

// The local model, launched on first use. Null if no launcher is installed.
// The process ends when idle or crashes; the next call launches it again.
// UI thread.
caracol_llm::mojom::LocalModel* GetLocalModel();
bool IsLocalModelRunning();

// The error JSON the process passes on when it stops, as the local model's
// own error shape; LocalModelError() turns it into kNetwork.
std::string LocalModelStoppedJson();

// {"error": {"message", "type", "status"}} from the library → kHttp with
// that status (status 0: kNetwork). kProtocol if not that shape.
Error LocalModelError(std::string_view error_json);

// One model the local model knows, from its Status().
struct LocalModelInfo {
  std::string name;     // e.g. "gemma4:e2b".
  std::string kind;     // "chat" or "embedding".
  int64_t size = 0;     // Bytes of the full file.
  bool present = false;  // On disk, right size, digest checked on download.
  int64_t bytes_downloaded = 0;
  std::string download;  // "idle", "running", "done" or "failed".
  std::string error;     // When download == "failed".
  bool loaded = false;   // In memory now.
  std::string license;  // "Apache-2.0", "Gemma Terms of Use".
};

// Parses Status(). An error body gives LocalModelError; any other bad body
// kProtocol.
base::expected<std::vector<LocalModelInfo>, Error> ParseLocalModelStatus(
    std::string_view body);

// Embed()'s reply as an EmbedResult for `count` texts: count * dims floats,
// row-major. kProtocol if the shape does not match.
base::expected<EmbedResult, Error> LocalEmbedResult(
    const std::vector<float>& floats,
    uint32_t dims,
    const std::optional<std::string>& error_json,
    size_t count);

}  // namespace caracol::intelligence

#endif  // CHROME_BROWSER_CARACOL_INTELLIGENCE_LOCAL_MODEL_H_
