//! Model threads. An engine model is `!Send` (it owns a wgpu device), so each
//! kind lives on one OS thread that loads it on the first job and keeps it
//! until `Unload` (cl_unload) or process exit. Jobs of one kind run one at a
//! time. A panic in the engine fails that job and drops the model.
//!
//! The chat loop follows `rullama-engine/src/bin/serve.rs` (MIT OR
//! Apache-2.0, Copyright Brainwires) with these changes: text-only load,
//! `<bos>`, a context check, byte-token text, "length" when the budget ends,
//! and a stop on cancel. Taken from caracol_llm/src/workers.rs.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};

use rullama_engine::api::{ChatMessage, ChatRole, Model};
use rullama_engine::gguf::{FileFetcher, TensorFetcher};
use rullama_engine::sampling::SamplingOptions;

use crate::api::{ApiError, ChatRequest, Role};
use crate::embed::Embedder;
use crate::models::{KnownModel, ModelStore};
use crate::text::TokenText;

/// KV capacity: the engine's compile-time default (`MAX_CONTEXT`).
const MAX_CONTEXT: u32 = 4096;

pub enum Msg<J> {
    Job(J),
    /// Drop the model, then answer.
    Unload(Sender<()>),
}

pub type DoneFn = Box<dyn FnOnce(Result<&'static str, ApiError>) + Send>;

/// Where a chat's output goes. `done` runs exactly once: by `finish`, or
/// with an error when the reply is dropped unfinished (a panic, a dead
/// thread).
pub struct ChatReply {
    text: Box<dyn FnMut(&str) + Send>,
    done: Option<DoneFn>,
}

impl ChatReply {
    pub fn new(text: Box<dyn FnMut(&str) + Send>, done: DoneFn) -> Self {
        Self { text, done: Some(done) }
    }
    fn text(&mut self, t: &str) {
        (self.text)(t)
    }
    /// `Ok(finish)` with "stop", "length" or "cancelled".
    pub fn finish(mut self, result: Result<&'static str, ApiError>) {
        if let Some(done) = self.done.take() {
            done(result);
        }
    }
}

impl Drop for ChatReply {
    fn drop(&mut self) {
        if let Some(done) = self.done.take() {
            done(Err(ApiError::internal("The chat ended without a result (internal error).")));
        }
    }
}

pub struct ChatJob {
    /// The downloaded file; the F16 copy is made from it on this thread.
    pub original: PathBuf,
    pub model: &'static KnownModel,
    pub request: ChatRequest,
    pub cancel: Arc<AtomicBool>,
    pub reply: ChatReply,
}

pub struct EmbedJob {
    pub path: PathBuf,
    pub texts: Vec<String>,
    pub dimensions: Option<usize>,
    pub reply: Sender<Result<Vec<Vec<f32>>, ApiError>>,
}

/// One model thread: `load` on demand, `run` per job, drop on `Unload`.
#[allow(clippy::too_many_arguments)]
fn model_thread<J, M>(
    name: &'static str,
    loaded: Arc<AtomicBool>,
    jobs: Receiver<Msg<J>>,
    // None: the job was answered already (cancelled), so nothing loads.
    pre: impl Fn(J) -> Option<J>,
    path_of: impl Fn(&J) -> PathBuf,
    load: impl Fn(&J) -> Result<M, String>,
    fail: impl Fn(J, ApiError),
    run: impl Fn(&mut M, J),
) {
    let mut current: Option<(PathBuf, M)> = None;
    while let Ok(msg) = jobs.recv() {
        let job = match msg {
            Msg::Job(job) => match pre(job) {
                Some(job) => job,
                None => continue,
            },
            Msg::Unload(ack) => {
                if current.take().is_some() {
                    eprintln!("caracol_llm: {name} model unloaded");
                }
                loaded.store(false, Ordering::SeqCst);
                let _ = ack.send(());
                continue;
            }
        };
        let wanted = path_of(&job);
        if current.as_ref().map(|(p, _)| p != &wanted).unwrap_or(true) {
            // Free the old model before the new one takes memory.
            current = None;
            loaded.store(false, Ordering::SeqCst);
            eprintln!("caracol_llm: loading {name} model {}", wanted.display());
            match catch_unwind(AssertUnwindSafe(|| load(&job))) {
                Ok(Ok(model)) => {
                    current = Some((wanted, model));
                    loaded.store(true, Ordering::SeqCst);
                }
                Ok(Err(e)) => {
                    fail(job, ApiError::unavailable(format!("The {name} model could not be loaded: {e}")));
                    continue;
                }
                Err(_) => {
                    fail(job, ApiError::unavailable(format!("The {name} model could not be loaded (engine panic).")));
                    continue;
                }
            }
        }
        let (_, model) = current.as_mut().expect("loaded above");
        // The job is dropped during the unwind, so its reply reports the error.
        if catch_unwind(AssertUnwindSafe(|| run(model, job))).is_err() {
            eprintln!("caracol_llm: {name} engine panic; model dropped");
            current = None;
            loaded.store(false, Ordering::SeqCst);
        }
    }
}

fn fetcher(path: &Path) -> Result<Arc<dyn TensorFetcher>, String> {
    FileFetcher::open(path)
        .map(|f| Arc::new(f) as Arc<dyn TensorFetcher>)
        .map_err(|e| e.to_string())
}

// ---------------------------------------------------------------- Chat

pub fn spawn_chat_thread(store: Arc<ModelStore>, loaded: Arc<AtomicBool>) -> Sender<Msg<ChatJob>> {
    let (tx, rx) = std::sync::mpsc::channel::<Msg<ChatJob>>();
    std::thread::Builder::new()
        .name("chat-model".into())
        .spawn(move || {
            model_thread(
                "chat",
                loaded,
                rx,
                |job: ChatJob| {
                    if job.cancel.load(Ordering::SeqCst) {
                        job.reply.finish(Ok("cancelled"));
                        return None;
                    }
                    Some(job)
                },
                |job| job.original.clone(),
                |job| {
                    // First use after a download: make the F16 copy (once, about 15 s).
                    let path = store.serving_path(job.model, &job.original)?;
                    let f = fetcher(&path)?;
                    pollster::block_on(Model::load_streaming_text_only(f, MAX_CONTEXT))
                        .map_err(|e| e.to_string())
                },
                |job, error| job.reply.finish(Err(error)),
                run_chat,
            )
        })
        .expect("spawn chat thread");
    tx
}

fn sampling(request: &ChatRequest) -> SamplingOptions {
    if request.temperature <= 0.0 {
        return SamplingOptions::greedy();
    }
    SamplingOptions {
        temperature: request.temperature,
        top_k: request.top_k,
        top_p: request.top_p,
        repetition_penalty: 1.0,
        seed: 0,
    }
}

fn run_chat(model: &mut Model, job: ChatJob) {
    let ChatJob { request, cancel, mut reply, .. } = job;
    let cancelled = || cancel.load(Ordering::SeqCst);
    if cancelled() {
        return reply.finish(Ok("cancelled"));
    }
    model.reset_native();
    model.set_sampling_native(sampling(&request));
    let messages: Vec<ChatMessage> = request
        .messages
        .iter()
        .map(|m| ChatMessage {
            role: match m.role {
                Role::System => ChatRole::System,
                Role::User => ChatRole::User,
                Role::Assistant => ChatRole::Model,
            },
            content: m.content.clone(),
        })
        .collect();
    let prompt = model.render_chat_native(&messages, true);
    let ids = model.encode_tokens(&prompt);
    let context = model.max_context_native();
    if ids.is_empty() || ids.len() as u32 >= context {
        return reply.finish(Err(ApiError::bad_request(format!(
            "The prompt has {} tokens; the local model takes at most {context} including the reply.",
            ids.len()
        ))));
    }
    let budget = request.max_tokens.min(context - ids.len() as u32);

    // Prefill, one token at a time (the engine has no batched prefill).
    let mut next = 0u32;
    for &id in &ids {
        if cancelled() {
            return reply.finish(Ok("cancelled"));
        }
        match pollster::block_on(model.step_native(id)) {
            Ok(n) => next = n,
            Err(e) => return reply.finish(Err(ApiError::internal(e.to_string()))),
        }
    }

    let mut text = TokenText::default();
    let mut generated = String::new();
    let mut finish = "length";
    for _ in 0..budget {
        if cancelled() {
            return reply.finish(Ok("cancelled"));
        }
        if model.is_eos_native(next) {
            finish = "stop";
            break;
        }
        let piece = model.token_str_native(next).unwrap_or_default();
        if crate::text::is_turn_marker(&piece) {
            finish = "stop";
            break;
        }
        let chunk = text.push(&piece);
        if !chunk.is_empty() {
            generated.push_str(&chunk);
            reply.text(&chunk);
        }
        if request.stop.iter().any(|s| !s.is_empty() && generated.ends_with(s.as_str())) {
            finish = "stop";
            break;
        }
        match pollster::block_on(model.step_native(next)) {
            Ok(n) => next = n,
            Err(e) => return reply.finish(Err(ApiError::internal(e.to_string()))),
        }
    }
    let tail = text.finish();
    if !tail.is_empty() {
        reply.text(&tail);
    }
    reply.finish(Ok(finish));
}

// ---------------------------------------------------------------- Embed

pub fn spawn_embed_thread(loaded: Arc<AtomicBool>) -> Sender<Msg<EmbedJob>> {
    let (tx, rx) = std::sync::mpsc::channel::<Msg<EmbedJob>>();
    std::thread::Builder::new()
        .name("embed-model".into())
        .spawn(move || {
            model_thread(
                "embedding",
                loaded,
                rx,
                Some,
                |job| job.path.clone(),
                |job| Embedder::load(&job.path),
                |job, error| {
                    let _ = job.reply.send(Err(error));
                },
                run_embed,
            )
        })
        .expect("spawn embed thread");
    tx
}

fn run_embed(model: &mut Embedder, job: EmbedJob) {
    let native = model.dim();
    let target = match job.dimensions {
        None => 0, // 0 = full dimension
        Some(d) if (1..=native).contains(&d) => d,
        Some(d) => {
            let _ = job.reply.send(Err(ApiError::bad_request(format!(
                "\"dimensions\" is {d}; this model gives 1 to {native}."
            ))));
            return;
        }
    };
    let reply = match model.embed(&job.texts, target) {
        Ok(vectors) if vectors.iter().all(|v| !v.is_empty() && v.iter().all(|x| x.is_finite())) => Ok(vectors),
        Ok(_) => Err(ApiError::internal("The embedding model returned invalid numbers (NaN or infinity).")),
        Err(e) => Err(ApiError::internal(e)),
    };
    let _ = job.reply.send(reply);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    fn recorder() -> (ChatReply, Arc<Mutex<Vec<String>>>) {
        let log = Arc::new(Mutex::new(Vec::new()));
        let (a, b) = (log.clone(), log.clone());
        let reply = ChatReply::new(
            Box::new(move |t| a.lock().unwrap().push(format!("text:{t}"))),
            Box::new(move |r| b.lock().unwrap().push(match r {
                Ok(f) => format!("done:{f}"),
                Err(e) => format!("error:{}", e.status),
            })),
        );
        (reply, log)
    }

    #[test]
    fn done_runs_once_on_finish() {
        let (mut reply, log) = recorder();
        reply.text("hi");
        reply.finish(Ok("stop"));
        assert_eq!(*log.lock().unwrap(), vec!["text:hi", "done:stop"]);
    }

    #[test]
    fn a_dropped_reply_reports_an_error() {
        let (reply, log) = recorder();
        let _ = std::panic::catch_unwind(AssertUnwindSafe(move || {
            let _owned = reply;
            panic!("engine panic");
        }));
        assert_eq!(*log.lock().unwrap(), vec!["error:500"]);
    }
}
