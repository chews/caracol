//! OpenAI-style request parsing and the error type. Pure: no I/O, no engine.
//! Taken from caracol_llm/src/api.rs without the HTTP response bodies.

use serde_json::{Map, Value, json};

/// An error the C ABI returns as its status and
/// `{"error": {"message", "type", "status"}}`.
#[derive(Debug, Clone, PartialEq)]
pub struct ApiError {
    pub status: u16,
    pub kind: &'static str,
    pub message: String,
}

impl ApiError {
    pub fn bad_request(message: impl Into<String>) -> Self {
        Self { status: 400, kind: "invalid_request_error", message: message.into() }
    }
    pub fn not_found(message: impl Into<String>) -> Self {
        Self { status: 404, kind: "not_found_error", message: message.into() }
    }
    pub fn conflict(message: impl Into<String>) -> Self {
        Self { status: 409, kind: "conflict_error", message: message.into() }
    }
    pub fn unavailable(message: impl Into<String>) -> Self {
        Self { status: 503, kind: "api_error", message: message.into() }
    }
    pub fn internal(message: impl Into<String>) -> Self {
        Self { status: 500, kind: "api_error", message: message.into() }
    }
    pub fn body(&self) -> Value {
        json!({"error": {"message": self.message, "type": self.kind, "status": self.status}})
    }
}

pub const TOOLS_UNSUPPORTED: &str =
    "The local model does not support tools. Use a cloud profile for tool use.";

/// The reply budget when the request names none.
pub const DEFAULT_MAX_TOKENS: u32 = 1024;
/// Most inputs in one embeddings request.
pub const MAX_EMBED_INPUTS: usize = 256;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    System,
    User,
    Assistant,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub role: Role,
    pub content: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<Message>,
    pub max_tokens: u32,
    pub temperature: f32,
    pub top_p: f32,
    pub top_k: u32,
    pub stop: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct EmbedRequest {
    pub model: String,
    pub input: Vec<String>,
    /// Matryoshka truncation; `None` = the model's full dimension.
    pub dimensions: Option<usize>,
}

fn object(body: &[u8]) -> Result<Map<String, Value>, ApiError> {
    match serde_json::from_slice::<Value>(body) {
        Ok(Value::Object(map)) => Ok(map),
        Ok(_) => Err(ApiError::bad_request("The request body must be a JSON object.")),
        Err(e) => Err(ApiError::bad_request(format!("The request body is not valid JSON: {e}"))),
    }
}

fn model_name(obj: &Map<String, Value>) -> Result<String, ApiError> {
    match obj.get("model").and_then(Value::as_str) {
        Some(name) if !name.is_empty() => Ok(name.to_owned()),
        _ => Err(ApiError::bad_request("\"model\" is required.")),
    }
}

fn is_present(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Array(items)) => !items.is_empty(),
        Some(_) => true,
    }
}

/// `content` as a string, null, or an array of `{"type": "text", "text"}`.
fn content_text(value: Option<&Value>, index: usize) -> Result<String, ApiError> {
    match value {
        None | Some(Value::Null) => Ok(String::new()),
        Some(Value::String(text)) => Ok(text.clone()),
        Some(Value::Array(parts)) => {
            let mut text = String::new();
            for part in parts {
                match (part.get("type").and_then(Value::as_str), part.get("text").and_then(Value::as_str)) {
                    (Some("text"), Some(t)) => text.push_str(t),
                    _ => {
                        return Err(ApiError::bad_request(format!(
                            "messages[{index}]: the local model takes text parts only."
                        )));
                    }
                }
            }
            Ok(text)
        }
        Some(_) => Err(ApiError::bad_request(format!(
            "messages[{index}].content must be a string or an array of text parts."
        ))),
    }
}

fn number_u32(obj: &Map<String, Value>, key: &str) -> Result<Option<u32>, ApiError> {
    match obj.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(v) => match v.as_u64() {
            Some(n) if n >= 1 => Ok(Some(n.min(u32::MAX as u64) as u32)),
            _ => Err(ApiError::bad_request(format!("\"{key}\" must be a positive integer."))),
        },
    }
}

fn number_f32(obj: &Map<String, Value>, key: &str, default: f32) -> Result<f32, ApiError> {
    match obj.get(key) {
        None | Some(Value::Null) => Ok(default),
        Some(v) => v
            .as_f64()
            .filter(|f| f.is_finite() && *f >= 0.0)
            .map(|f| f as f32)
            .ok_or_else(|| ApiError::bad_request(format!("\"{key}\" must be a number >= 0."))),
    }
}

pub fn parse_chat(body: &[u8]) -> Result<ChatRequest, ApiError> {
    let obj = object(body)?;
    if is_present(obj.get("tools")) || is_present(obj.get("functions")) {
        return Err(ApiError::bad_request(TOOLS_UNSUPPORTED));
    }
    let model = model_name(&obj)?;
    let Some(raw_messages) = obj.get("messages").and_then(Value::as_array) else {
        return Err(ApiError::bad_request("\"messages\" must be a non-empty array."));
    };
    if raw_messages.is_empty() {
        return Err(ApiError::bad_request("\"messages\" must be a non-empty array."));
    }
    let mut messages = Vec::with_capacity(raw_messages.len());
    for (index, raw) in raw_messages.iter().enumerate() {
        let role = match raw.get("role").and_then(Value::as_str) {
            Some("system") | Some("developer") => Role::System,
            Some("user") => Role::User,
            Some("assistant") => Role::Assistant,
            Some("tool") | Some("function") => {
                return Err(ApiError::bad_request(TOOLS_UNSUPPORTED));
            }
            _ => {
                return Err(ApiError::bad_request(format!(
                    "messages[{index}].role must be system, user or assistant."
                )));
            }
        };
        if is_present(raw.get("tool_calls")) {
            return Err(ApiError::bad_request(TOOLS_UNSUPPORTED));
        }
        messages.push(Message { role, content: content_text(raw.get("content"), index)? });
    }
    let max_tokens = match number_u32(&obj, "max_completion_tokens")? {
        Some(n) => n,
        None => number_u32(&obj, "max_tokens")?.unwrap_or(DEFAULT_MAX_TOKENS),
    };
    let stop = match obj.get("stop") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::String(s)) => vec![s.clone()],
        Some(Value::Array(items)) => items
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()
            .ok_or_else(|| ApiError::bad_request("\"stop\" must be a string or strings."))?,
        Some(_) => return Err(ApiError::bad_request("\"stop\" must be a string or strings.")),
    };
    Ok(ChatRequest {
        model,
        messages,
        max_tokens,
        temperature: number_f32(&obj, "temperature", 0.7)?,
        top_p: number_f32(&obj, "top_p", 0.95)?,
        top_k: number_u32(&obj, "top_k")?.unwrap_or(40),
        stop,
    })
}

pub fn parse_embed(body: &[u8]) -> Result<EmbedRequest, ApiError> {
    let obj = object(body)?;
    let model = model_name(&obj)?;
    let input = match obj.get("input") {
        Some(Value::String(s)) => vec![s.clone()],
        Some(Value::Array(items)) if !items.is_empty() => items
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()
            .ok_or_else(|| {
                ApiError::bad_request("\"input\" must be a string or an array of strings.")
            })?,
        _ => {
            return Err(ApiError::bad_request(
                "\"input\" must be a string or a non-empty array of strings.",
            ));
        }
    };
    if input.len() > MAX_EMBED_INPUTS {
        return Err(ApiError::bad_request(format!(
            "At most {MAX_EMBED_INPUTS} inputs per request."
        )));
    }
    match obj.get("encoding_format").and_then(Value::as_str) {
        None | Some("float") => {}
        Some(_) => {
            return Err(ApiError::bad_request("Only \"encoding_format\": \"float\" is supported."));
        }
    }
    let dimensions = number_u32(&obj, "dimensions")?.map(|d| d as usize);
    Ok(EmbedRequest { model, input, dimensions })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chat(body: &str) -> Result<ChatRequest, ApiError> {
        parse_chat(body.as_bytes())
    }

    #[test]
    fn parses_the_body_our_openai_client_sends() {
        // Shape of openai_format.cc BuildChatBody (without tools).
        let r = chat(r#"{"model":"gemma4:e2b","stream":true,"max_tokens":99,
            "messages":[{"role":"system","content":"Be brief."},
                        {"role":"user","content":"Hi"},
                        {"role":"assistant","content":"Hello"},
                        {"role":"user","content":[{"type":"text","text":"a"},{"type":"text","text":"b"}]}]}"#)
        .unwrap();
        assert_eq!(r.model, "gemma4:e2b");
        assert_eq!(r.max_tokens, 99);
        assert_eq!(r.messages.len(), 4);
        assert_eq!(r.messages[0].role, Role::System);
        assert_eq!(r.messages[3].content, "ab");
        assert_eq!(r.temperature, 0.7);
    }

    #[test]
    fn defaults_and_stop_forms() {
        let r = chat(r#"{"model":"m","messages":[{"role":"user","content":"x"}],"stop":"END"}"#).unwrap();
        assert_eq!(r.max_tokens, DEFAULT_MAX_TOKENS);
        assert_eq!(r.stop, vec!["END"]);
        let r = chat(r#"{"model":"m","messages":[{"role":"user","content":null}],
                         "stop":["a","b"],"max_completion_tokens":7,"temperature":0}"#)
        .unwrap();
        assert_eq!(r.stop, vec!["a", "b"]);
        assert_eq!(r.max_tokens, 7);
        assert_eq!(r.temperature, 0.0);
        assert_eq!(r.messages[0].content, "");
    }

    #[test]
    fn tools_are_refused_clearly() {
        for body in [
            r#"{"model":"m","messages":[{"role":"user","content":"x"}],"tools":[{"type":"function"}]}"#,
            r#"{"model":"m","messages":[{"role":"tool","tool_call_id":"c","content":"x"}]}"#,
            r#"{"model":"m","messages":[{"role":"assistant","content":null,"tool_calls":[{"id":"c"}]}]}"#,
        ] {
            let e = chat(body).unwrap_err();
            assert_eq!(e.status, 400);
            assert_eq!(e.message, TOOLS_UNSUPPORTED);
        }
        // An empty tools array is not a tool request.
        assert!(chat(r#"{"model":"m","messages":[{"role":"user","content":"x"}],"tools":[]}"#).is_ok());
    }

    #[test]
    fn bad_chat_requests() {
        for body in [
            "not json",
            "[]",
            r#"{"messages":[{"role":"user","content":"x"}]}"#,
            r#"{"model":"m","messages":[]}"#,
            r#"{"model":"m","messages":[{"role":"robot","content":"x"}]}"#,
            r#"{"model":"m","messages":[{"role":"user","content":[{"type":"image_url"}]}]}"#,
            r#"{"model":"m","messages":[{"role":"user","content":"x"}],"max_tokens":0}"#,
            r#"{"model":"m","messages":[{"role":"user","content":"x"}],"temperature":-1}"#,
            r#"{"model":"m","messages":[{"role":"user","content":"x"}],"stop":[1]}"#,
        ] {
            let e = chat(body).unwrap_err();
            assert_eq!(e.status, 400, "{body}");
        }
    }

    #[test]
    fn parses_embeddings() {
        let r = parse_embed(br#"{"model":"e","input":["a","b"],"encoding_format":"float","dimensions":256}"#).unwrap();
        assert_eq!(r.input, vec!["a", "b"]);
        assert_eq!(r.dimensions, Some(256));
        let r = parse_embed(br#"{"model":"e","input":"one"}"#).unwrap();
        assert_eq!(r.input, vec!["one"]);
        assert_eq!(r.dimensions, None);
        for body in [
            r#"{"model":"e","input":[]}"#,
            r#"{"model":"e","input":[1,2]}"#,
            r#"{"model":"e","input":"x","encoding_format":"base64"}"#,
            r#"{"model":"e","input":"x","dimensions":0}"#,
            r#"{"input":"x"}"#,
        ] {
            assert_eq!(parse_embed(body.as_bytes()).unwrap_err().status, 400, "{body}");
        }
        let many = format!(r#"{{"model":"e","input":[{}]}}"#, vec!["\"x\""; MAX_EMBED_INPUTS + 1].join(","));
        assert!(parse_embed(many.as_bytes()).is_err());
    }

    #[test]
    fn error_body_carries_the_status() {
        let body = ApiError::not_found("x").body();
        assert_eq!(body["error"]["message"], "x");
        assert_eq!(body["error"]["status"], 404);
        assert_eq!(body["error"]["type"], "not_found_error");
    }
}
