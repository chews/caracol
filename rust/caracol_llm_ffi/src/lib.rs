//! libcaracol_llm: the local model of Caracol as a C library, for the
//! browser's caracol_llm utility process.
//!
//! The C ABI and its rules are in the one header,
//! `chrome/services/caracol_llm/caracol_llm.h` in the patched Chromium tree
//! (CL_ABI_VERSION 1). The service dlopen()s this library and looks
//! up each `cl_*` symbol by name. Every entry point catches panics and
//! answers with a status code and error JSON instead.

mod api;
mod embed;
mod fix;
mod models;
mod text;
mod workers;

use std::collections::HashMap;
use std::ffi::{CStr, CString, c_char, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::PathBuf;
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex, OnceLock};

use api::ApiError;
use models::{ModelKind, ModelStore};
use workers::{ChatJob, ChatReply, EmbedJob, Msg};

const ABI_VERSION: u32 = 1;

// ---------------------------------------------------------------- Runtime

type Chats = Arc<Mutex<HashMap<i64, Arc<AtomicBool>>>>;

/// Everything behind the C ABI. One per process in production (`RUNTIME`);
/// tests make their own.
struct Runtime {
    dir: PathBuf,
    store: Arc<ModelStore>,
    chat: Sender<Msg<ChatJob>>,
    embed: Sender<Msg<EmbedJob>>,
    chat_loaded: Arc<AtomicBool>,
    embed_loaded: Arc<AtomicBool>,
    /// Running and queued chats by id, with their cancel flags.
    chats: Chats,
    next_id: AtomicI64,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl Runtime {
    fn new(dir: PathBuf) -> Result<Self, ApiError> {
        std::fs::create_dir_all(&dir)
            .map_err(|e| ApiError::internal(format!("create {}: {e}", dir.display())))?;
        let store = Arc::new(ModelStore::new(dir.clone()));
        let chat_loaded = Arc::new(AtomicBool::new(false));
        let embed_loaded = Arc::new(AtomicBool::new(false));
        Ok(Self {
            chat: workers::spawn_chat_thread(store.clone(), chat_loaded.clone()),
            embed: workers::spawn_embed_thread(embed_loaded.clone()),
            dir,
            store,
            chat_loaded,
            embed_loaded,
            chats: Arc::default(),
            next_id: AtomicI64::new(1),
        })
    }

    fn status(&self) -> serde_json::Value {
        let chat = self.chat_loaded.load(Ordering::SeqCst);
        let embed = self.embed_loaded.load(Ordering::SeqCst);
        self.store.status(|kind| match kind {
            ModelKind::Chat => chat,
            ModelKind::Embedding => embed,
        })
    }

    /// Starts a download thread. `progress(done, total, state, error)` as in
    /// cl_progress_fn; the final call comes after the status left "running".
    fn download(
        &self,
        name: &str,
        mut progress: impl FnMut(u64, u64, i32, Option<&ApiError>) + Send + 'static,
    ) -> Result<(), ApiError> {
        let model = models::find(name).ok_or_else(|| ApiError::not_found(format!("model '{name}' not found")))?;
        if !self.store.begin_download(model) {
            return Err(ApiError::conflict(format!("'{name}' is already downloading.")));
        }
        let store = self.store.clone();
        let spawned = std::thread::Builder::new().name("model-download".into()).spawn(move || {
            let total = model.size;
            let result = catch_unwind(AssertUnwindSafe(|| -> Result<(), String> {
                let spec = model.download_spec(store.dir());
                models::download(&spec, &mut |done| progress(done, total, 0, None))?;
                if model.f16_fix {
                    store.serving_path(model, &spec.target)?;
                }
                Ok(())
            }))
            .unwrap_or_else(|_| Err("internal error (panic)".to_owned()));
            if let Err(e) = &result {
                eprintln!("caracol_llm: download of {} failed: {e}", model.name);
            }
            store.end_download(model, result.clone());
            match result {
                Ok(()) => progress(total, total, 1, None),
                Err(e) => {
                    let error = ApiError::unavailable(format!("Download of '{}' failed: {e}", model.name));
                    progress(0, total, 2, Some(&error));
                }
            }
        });
        if let Err(e) = spawned {
            self.store.end_download(model, Err(e.to_string()));
            return Err(ApiError::internal(format!("cannot start the download thread: {e}")));
        }
        Ok(())
    }

    /// Blocking. Returns the row-major floats, the count and the dimension.
    fn embed(&self, body: &[u8]) -> Result<(Vec<f32>, usize, usize), ApiError> {
        let request = api::parse_embed(body)?;
        let (path, _) = self.store.resolve(&request.model, ModelKind::Embedding)?;
        let (reply, wait) = std::sync::mpsc::channel();
        let job = EmbedJob { path, texts: request.input, dimensions: request.dimensions, reply };
        if self.embed.send(Msg::Job(job)).is_err() {
            return Err(ApiError::unavailable("The embedding model thread has stopped."));
        }
        let vectors = wait
            .recv()
            .map_err(|_| ApiError::internal("The embedding model thread dropped the request (internal error)."))??;
        let dims = vectors.first().map_or(0, Vec::len);
        if dims == 0 || vectors.iter().any(|v| v.len() != dims) {
            return Err(ApiError::internal("The embedding model returned vectors of different sizes."));
        }
        Ok((vectors.concat(), vectors.len(), dims))
    }

    /// Queues a chat and returns its id. On Ok, `on_done` runs exactly once,
    /// on the chat thread.
    fn chat(
        &self,
        body: &[u8],
        mut on_text: impl FnMut(i64, &str) + Send + 'static,
        on_done: impl FnOnce(i64, Result<&'static str, ApiError>) + Send + 'static,
    ) -> Result<i64, ApiError> {
        let request = api::parse_chat(body)?;
        let (original, model) = self.store.resolve(&request.model, ModelKind::Chat)?;
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let cancel = Arc::new(AtomicBool::new(false));
        lock(&self.chats).insert(id, cancel.clone());
        let chats = self.chats.clone();
        let reply = ChatReply::new(
            Box::new(move |t| on_text(id, t)),
            Box::new(move |result| {
                lock(&chats).remove(&id);
                on_done(id, result);
            }),
        );
        // A send error drops the job, and its reply reports the error.
        let _ = self.chat.send(Msg::Job(ChatJob { original, model, request, cancel, reply }));
        Ok(id)
    }

    fn cancel(&self, id: i64) -> bool {
        match lock(&self.chats).get(&id) {
            Some(flag) => {
                flag.store(true, Ordering::SeqCst);
                true
            }
            None => false,
        }
    }

    fn unload(&self) -> Result<(), ApiError> {
        for flag in lock(&self.chats).values() {
            flag.store(true, Ordering::SeqCst);
        }
        let (chat_ack, chat_wait) = std::sync::mpsc::channel();
        let (embed_ack, embed_wait) = std::sync::mpsc::channel();
        let sent = self.chat.send(Msg::Unload(chat_ack)).is_ok() && self.embed.send(Msg::Unload(embed_ack)).is_ok();
        if !sent || chat_wait.recv().is_err() || embed_wait.recv().is_err() {
            return Err(ApiError::internal("A model thread has stopped."));
        }
        Ok(())
    }
}

static RUNTIME: OnceLock<Runtime> = OnceLock::new();

fn runtime() -> Result<&'static Runtime, ApiError> {
    RUNTIME.get().ok_or_else(|| ApiError::unavailable("cl_init was not called."))
}

fn init(dir: PathBuf) -> Result<(), ApiError> {
    static INIT: Mutex<()> = Mutex::new(());
    let _guard = lock(&INIT);
    if let Some(rt) = RUNTIME.get() {
        return if rt.dir == dir {
            Ok(())
        } else {
            Err(ApiError::conflict(format!("cl_init was already called with {}.", rt.dir.display())))
        };
    }
    let rt = Runtime::new(dir)?;
    eprintln!(
        "caracol_llm {} (engine {}), models in {}",
        env!("CARGO_PKG_VERSION"),
        env!("CARACOL_ENGINE_COMMIT"),
        rt.dir.display()
    );
    let _ = RUNTIME.set(rt);
    Ok(())
}

// ---------------------------------------------------------------- C helpers

/// A caller's `ctx` pointer. The caller promises it may be used from the
/// library's threads (header: "Threads").
#[derive(Clone, Copy)]
struct Ctx(*mut c_void);
unsafe impl Send for Ctx {}
impl Ctx {
    // A method, so closures capture the whole Send wrapper, not the field.
    fn get(self) -> *mut c_void {
        self.0
    }
}

/// UTF-8 text as a C string; interior NULs are removed.
fn c_string(s: &str) -> CString {
    CString::new(s.replace('\0', "")).expect("NULs removed")
}

fn error_json(e: &ApiError) -> CString {
    c_string(&e.body().to_string())
}

/// # Safety
/// `p` is NULL or a NUL-terminated string that outlives the call.
unsafe fn bytes<'a>(p: *const c_char, what: &str) -> Result<&'a [u8], ApiError> {
    if p.is_null() {
        return Err(ApiError::bad_request(format!("{what} is NULL.")));
    }
    Ok(unsafe { CStr::from_ptr(p) }.to_bytes())
}

/// # Safety
/// `out` is NULL or writable.
unsafe fn put<T>(out: *mut T, value: T) {
    if !out.is_null() {
        unsafe { out.write(value) };
    }
}

/// Runs `f` with panics caught. On error, writes `*err_json` and returns
/// `fail(error)`; on success `*err_json` is NULL.
///
/// # Safety
/// `err_json` is NULL or writable.
unsafe fn guarded<T>(
    name: &str,
    err_json: *mut *mut c_char,
    fail: impl FnOnce(&ApiError) -> T,
    f: impl FnOnce() -> Result<T, ApiError>,
) -> T {
    unsafe { put(err_json, null_mut()) };
    let error = match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(value)) => return value,
        Ok(Err(e)) => e,
        Err(_) => ApiError::internal(format!("internal error (panic) in {name}")),
    };
    unsafe { put(err_json, error_json(&error).into_raw()) };
    fail(&error)
}

fn status_code(e: &ApiError) -> i32 {
    e.status as i32
}

type ProgressFn = Option<unsafe extern "C" fn(*mut c_void, u64, u64, i32, *const c_char)>;
type TokenFn = Option<unsafe extern "C" fn(*mut c_void, i64, *const c_char)>;
type DoneFn = Option<unsafe extern "C" fn(*mut c_void, i64, *const c_char, *const c_char)>;

// The `*_on` functions take the runtime as an argument so tests can run the
// C paths, callbacks included, against a runtime of their own.

unsafe fn download_on(
    rt: Result<&Runtime, ApiError>,
    name: *const c_char,
    progress: ProgressFn,
    ctx: *mut c_void,
    err_json: *mut *mut c_char,
) -> i32 {
    let ctx = Ctx(ctx);
    unsafe {
        guarded("cl_download", err_json, status_code, || {
            let name = String::from_utf8_lossy(bytes(name, "name")?).into_owned();
            rt?.download(&name, move |done, total, state, error| {
                if let Some(cb) = progress {
                    let error = error.map(error_json);
                    let error_ptr = error.as_ref().map_or(std::ptr::null(), |c| c.as_ptr());
                    cb(ctx.get(), done, total, state, error_ptr);
                }
            })?;
            Ok(0)
        })
    }
}

unsafe fn embed_on(
    rt: Result<&Runtime, ApiError>,
    request_json: *const c_char,
    out_floats: *mut *mut f32,
    out_count: *mut usize,
    out_dims: *mut usize,
    err_json: *mut *mut c_char,
) -> i32 {
    unsafe {
        put(out_floats, null_mut());
        put(out_count, 0);
        put(out_dims, 0);
        guarded("cl_embed", err_json, status_code, || {
            let (floats, count, dims) = rt?.embed(bytes(request_json, "request_json")?)?;
            if !out_floats.is_null() {
                out_floats.write(Box::into_raw(floats.into_boxed_slice()).cast::<f32>());
            }
            put(out_count, count);
            put(out_dims, dims);
            Ok(0)
        })
    }
}

unsafe fn chat_on(
    rt: Result<&Runtime, ApiError>,
    request_json: *const c_char,
    on_token: TokenFn,
    on_done: DoneFn,
    ctx: *mut c_void,
    err_json: *mut *mut c_char,
) -> i64 {
    let ctx = Ctx(ctx);
    unsafe {
        guarded("cl_chat", err_json, |_| 0, || {
            let (Some(on_token), Some(on_done)) = (on_token, on_done) else {
                return Err(ApiError::bad_request("on_token and on_done must not be NULL."));
            };
            rt?.chat(
                bytes(request_json, "request_json")?,
                move |id, text| {
                    let text = c_string(text);
                    if !text.as_bytes().is_empty() {
                        on_token(ctx.get(), id, text.as_ptr());
                    }
                },
                move |id, result| {
                    let (finish, error) = match result {
                        Ok(finish) => (finish, None),
                        Err(e) => ("error", Some(error_json(&e))),
                    };
                    let finish = c_string(finish);
                    let error_ptr = error.as_ref().map_or(std::ptr::null(), |c| c.as_ptr());
                    on_done(ctx.get(), id, finish.as_ptr(), error_ptr);
                },
            )
        })
    }
}

fn status_json_on(rt: Result<&Runtime, ApiError>) -> *mut c_char {
    let body = catch_unwind(AssertUnwindSafe(|| match rt {
        Ok(rt) => rt.status(),
        Err(e) => e.body(),
    }))
    .unwrap_or_else(|_| ApiError::internal("internal error (panic) in cl_status_json").body());
    c_string(&body.to_string()).into_raw()
}

// ---------------------------------------------------------------- C ABI

#[unsafe(no_mangle)]
pub extern "C" fn cl_abi_version() -> u32 {
    ABI_VERSION
}

/// # Safety
/// `models_dir` is NULL or a C string; `err_json` is NULL or writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_init(models_dir: *const c_char, err_json: *mut *mut c_char) -> i32 {
    unsafe {
        guarded("cl_init", err_json, status_code, || {
            let dir = std::str::from_utf8(bytes(models_dir, "models_dir")?)
                .map_err(|_| ApiError::bad_request("models_dir is not UTF-8."))?;
            if dir.is_empty() {
                return Err(ApiError::bad_request("models_dir is empty."));
            }
            init(PathBuf::from(dir))?;
            Ok(0)
        })
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn cl_status_json() -> *mut c_char {
    status_json_on(runtime())
}

/// # Safety
/// See caracol_llm.h; pointers are NULL or valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_download(
    name: *const c_char,
    progress: ProgressFn,
    ctx: *mut c_void,
    err_json: *mut *mut c_char,
) -> i32 {
    unsafe { download_on(runtime(), name, progress, ctx, err_json) }
}

/// # Safety
/// See caracol_llm.h; pointers are NULL or valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_embed(
    request_json: *const c_char,
    out_floats: *mut *mut f32,
    out_count: *mut usize,
    out_dims: *mut usize,
    err_json: *mut *mut c_char,
) -> i32 {
    unsafe { embed_on(runtime(), request_json, out_floats, out_count, out_dims, err_json) }
}

/// # Safety
/// See caracol_llm.h; pointers are NULL or valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_chat(
    request_json: *const c_char,
    on_token: TokenFn,
    on_done: DoneFn,
    ctx: *mut c_void,
    err_json: *mut *mut c_char,
) -> i64 {
    unsafe { chat_on(runtime(), request_json, on_token, on_done, ctx, err_json) }
}

#[unsafe(no_mangle)]
pub extern "C" fn cl_cancel(id: i64) -> i32 {
    let found = catch_unwind(|| runtime().map(|rt| rt.cancel(id)).unwrap_or(false));
    if found.unwrap_or(false) { 0 } else { 404 }
}

#[unsafe(no_mangle)]
pub extern "C" fn cl_unload() -> i32 {
    match catch_unwind(|| runtime().and_then(Runtime::unload)) {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => status_code(&e),
        Err(_) => 500,
    }
}

/// # Safety
/// `s` is NULL or a string from this library, freed once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_free_string(s: *mut c_char) {
    if !s.is_null() {
        drop(unsafe { CString::from_raw(s) });
    }
}

/// # Safety
/// `p` is NULL or floats from cl_embed with their `len` (count * dims), freed once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cl_free_floats(p: *mut f32, len: usize) {
    if !p.is_null() {
        drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, len)) });
    }
}

#[cfg(test)]
mod tests;
