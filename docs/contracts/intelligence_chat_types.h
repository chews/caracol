// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

// Value types of the IntelligenceService contract
// (docs/contracts/intelligence_service.h). Kept apart from the service so
// the format parsers and their tests need only base/.

#ifndef CHROME_BROWSER_CARACOL_INTELLIGENCE_CHAT_TYPES_H_
#define CHROME_BROWSER_CARACOL_INTELLIGENCE_CHAT_TYPES_H_

#include <string>
#include <vector>

#include "base/containers/flat_map.h"
#include "base/functional/callback.h"
#include "base/types/expected.h"
#include "base/values.h"

namespace caracol::intelligence {

enum class WireFormat {
  kOpenAI,     // POST {base}/chat/completions, POST {base}/embeddings
  kAnthropic,  // POST {base}/v1/messages. No embeddings.
};

// Profile metadata (prefs). Holds no secret; the key is stored by `id`.
struct ProviderProfile {
  ProviderProfile();
  ProviderProfile(const ProviderProfile&);
  ProviderProfile(ProviderProfile&&);
  ProviderProfile& operator=(const ProviderProfile&);
  ProviderProfile& operator=(ProviderProfile&&);
  ~ProviderProfile();

  std::string id;
  std::string name;
  std::string base_url;
  WireFormat wire_format = WireFormat::kOpenAI;
  std::string model;
  std::string key_header;
  base::flat_map<std::string, std::string> extra_headers;
  bool builtin = false;
  bool has_key = false;   // Output only: a key is stored for `id`.
  // Output only: the endpoint is on this Mac (the local helper, or a
  // localhost / 127.0.0.0/8 / [::1] base URL). Off-Mac endpoints may cost
  // money per call: a bulk re-embed there needs the owner's go-ahead.
  bool loopback = false;
};

enum class ErrorKind {
  kDisabled,
  kNoProfile,
  kNoKey,
  kInsecureUrl,
  kNotSupported,
  kNetwork,
  kHttp,
  kEndpoint,
  kProtocol,
};

struct Error {
  ErrorKind kind;
  int http_status = 0;
  int net_error = 0;
  std::string message;
};

enum class Role { kUser, kAssistant, kTool };

struct ToolCall {
  ToolCall();
  ToolCall(ToolCall&&);
  ToolCall& operator=(ToolCall&&);
  ~ToolCall();
  ToolCall Clone() const;

  std::string id;
  std::string name;
  base::DictValue input;
};

struct Message {
  Message();
  Message(Message&&);
  Message& operator=(Message&&);
  ~Message();

  Role role = Role::kUser;
  std::string text;
  std::vector<ToolCall> tool_calls;
  std::string tool_call_id;
  bool is_error = false;
};

struct ToolSpec {
  ToolSpec();
  ToolSpec(ToolSpec&&);
  ToolSpec& operator=(ToolSpec&&);
  ~ToolSpec();

  std::string name;
  std::string description;
  base::DictValue input_schema;
};

struct ChatRequest {
  ChatRequest();
  ChatRequest(ChatRequest&&);
  ChatRequest& operator=(ChatRequest&&);
  ~ChatRequest();

  std::string system;
  std::vector<Message> messages;
  std::vector<ToolSpec> tools;
  int max_tokens = 1024;
  std::string profile_id;
};

enum class StopReason { kEndTurn, kToolUse, kMaxTokens, kOther };

struct ChatResult {
  ChatResult();
  ChatResult(ChatResult&&);
  ChatResult& operator=(ChatResult&&);
  ~ChatResult();

  std::string text;
  std::vector<ToolCall> tool_calls;
  StopReason stop_reason = StopReason::kOther;
  std::string model;
};

struct EmbedResult {
  EmbedResult();
  EmbedResult(EmbedResult&&);
  EmbedResult& operator=(EmbedResult&&);
  ~EmbedResult();

  std::vector<std::vector<float>> vectors;
  std::string profile_id;
  std::string model;
  size_t dimension = 0;
};

using ChatDoneCallback =
    base::OnceCallback<void(base::expected<ChatResult, Error>)>;
using TextDeltaCallback = base::RepeatingCallback<void(const std::string&)>;
using EmbedDoneCallback =
    base::OnceCallback<void(base::expected<EmbedResult, Error>)>;

// Returned by Chat()/Embed()/ListModels()/TestConnection(). Destroying it
// cancels the request; after that no callback runs.
class Request {
 public:
  virtual ~Request() = default;
};

}  // namespace caracol::intelligence

#endif  // CHROME_BROWSER_CARACOL_INTELLIGENCE_CHAT_TYPES_H_
