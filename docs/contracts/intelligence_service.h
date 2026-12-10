// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

// The IntelligenceService contract (docs/contracts/intelligence_service.h,
// intelligence.md). Value types are in chat_types.h.

#ifndef CHROME_BROWSER_CARACOL_INTELLIGENCE_INTELLIGENCE_SERVICE_H_
#define CHROME_BROWSER_CARACOL_INTELLIGENCE_INTELLIGENCE_SERVICE_H_

#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "base/functional/callback.h"
#include "base/types/expected.h"
#include "chrome/browser/caracol/intelligence/chat_types.h"
#include "chrome/browser/caracol/intelligence/local_model.h"
#include "components/keyed_service/core/keyed_service.h"

class Profile;

namespace caracol::intelligence {

struct ConnectionTestResult {
  bool ok = false;
  std::string model;           // Endpoint-reported model.
  size_t embed_dimension = 0;  // Set when the profile was tested as embedder.
  int latency_ms = 0;
  std::string message;         // Endpoint's own error text when !ok.
};

using ModelListCallback = base::OnceCallback<void(
    base::expected<std::vector<std::string>, Error>)>;
using ConnectionTestCallback = base::OnceCallback<void(ConnectionTestResult)>;
using LocalModelStatusCallback = base::OnceCallback<void(
    base::expected<std::vector<LocalModelInfo>, Error>)>;
using LocalModelDownloadCallback =
    base::OnceCallback<void(base::expected<void, Error>)>;

// One per regular profile (none for off-the-record). UI thread only. All
// callbacks run on the UI thread, never before the call returns. Every
// request ends with kDisabled when the feature or the pref is off.
class IntelligenceService : public KeyedService {
 public:
  // Null when kCaracol is off or `profile` is off-the-record.
  static IntelligenceService* GetForProfile(Profile* profile);

  // Streams text through `on_text` (may be null), then calls `on_done` once.
  // Tool calls are delivered whole in ChatResult, never partially.
  [[nodiscard]] virtual std::unique_ptr<Request> Chat(
      ChatRequest request,
      TextDeltaCallback on_text,
      ChatDoneCallback on_done) = 0;

  // Embeds with the selected embedding profile (OpenAI style only).
  [[nodiscard]] virtual std::unique_ptr<Request> Embed(
      std::vector<std::string> texts,
      EmbedDoneCallback on_done) = 0;

  // The selected embedding profile's configured model id (no network). The
  // native dimension is known only from an EmbedResult. The service reports
  // facts; whether "the embedder changed" is decided by memory_store.md.
  virtual std::string GetEmbeddingModel() const = 0;
  // The selected embedding profile (with has_key and loopback), if any.
  virtual std::optional<ProviderProfile> GetEmbeddingProfile() const = 0;

  // ---- Settings (chrome://caracol). Keys are write-only from here on.
  virtual std::vector<ProviderProfile> GetProfiles() const = 0;
  // Adds or replaces by id; an empty id makes a new "custom-<uuid>". Returns
  // the id. Built-ins keep their URL and format; only model, key_header and
  // extra_headers change.
  virtual base::expected<std::string, Error> SaveProfile(
      ProviderProfile profile) = 0;
  virtual void RemoveProfile(const std::string& id) = 0;
  virtual void SetChatProfile(const std::string& id) = 0;
  virtual void SetEmbedProfile(const std::string& id) = 0;
  virtual void SetApiKey(const std::string& id,
                         const std::string& key,
                         base::OnceCallback<void(bool ok)> done) = 0;
  [[nodiscard]] virtual std::unique_ptr<Request> ListModels(
      const std::string& id,
      ModelListCallback done) = 0;
  [[nodiscard]] virtual std::unique_ptr<Request> TestConnection(
      const std::string& id,
      ConnectionTestCallback done) = 0;

  // ---- Local models (chrome://caracol "Local models" block). Both launch
  // the local model process if it is not running.
  // The models it knows: on disk, download progress, licence.
  [[nodiscard]] virtual std::unique_ptr<Request> GetLocalModelStatus(
      LocalModelStatusCallback done) = 0;
  // Starts a resumable, digest-checked download in that process; `done` runs
  // when it has started (progress: GetLocalModelStatus). Show the model's
  // licence before calling this.
  [[nodiscard]] virtual std::unique_ptr<Request> DownloadLocalModel(
      const std::string& model,
      LocalModelDownloadCallback done) = 0;
};

}  // namespace caracol::intelligence

#endif  // CHROME_BROWSER_CARACOL_INTELLIGENCE_INTELLIGENCE_SERVICE_H_
