//! C ABI round trips without a model. The `cl_*` tests share the one
//! process-wide runtime; the `*_on` tests use runtimes of their own, with
//! sparse files of the right size standing in for models (they fail to load,
//! which exercises the lazy-load error paths).

use super::*;
use serde_json::Value;
use std::sync::mpsc::{Receiver, channel};
use std::time::Duration;

// The header is in the patched Chromium tree; scripts/build-deps.sh sets this.
fn header_path() -> String {
    std::env::var("CARACOL_LLM_HEADER").expect(
        "set CARACOL_LLM_HEADER to <chromium src>/chrome/services/caracol_llm/caracol_llm.h",
    )
}

fn global() {
    static DIR: OnceLock<PathBuf> = OnceLock::new();
    let dir = DIR.get_or_init(|| tempfile::tempdir().unwrap().keep().join("models"));
    let path = c_string(dir.to_str().unwrap());
    let mut err = null_mut();
    assert_eq!(unsafe { cl_init(path.as_ptr(), &mut err) }, 0);
    assert!(err.is_null());
}

/// Parses and frees a string from the library.
fn take(p: *mut c_char) -> Value {
    assert!(!p.is_null());
    let v = serde_json::from_str(unsafe { CStr::from_ptr(p) }.to_str().unwrap()).unwrap();
    unsafe { cl_free_string(p) };
    v
}

fn cs(s: &str) -> CString {
    CString::new(s).unwrap()
}

// ---------------------------------------------------------------- Callbacks

/// What the callbacks saw; `ends` gets one line per final callback.
struct Recorder {
    events: Mutex<Vec<String>>,
    ends: Mutex<Sender<String>>,
}

fn recorder() -> (Arc<Recorder>, Receiver<String>) {
    let (tx, rx) = channel();
    (Arc::new(Recorder { events: Mutex::default(), ends: Mutex::new(tx) }), rx)
}

fn ctx(r: &Arc<Recorder>) -> *mut c_void {
    Arc::as_ptr(r) as *mut c_void
}

unsafe fn text(p: *const c_char) -> String {
    if p.is_null() { "NULL".into() } else { unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned() }
}

unsafe extern "C" fn on_token(ctx: *mut c_void, id: i64, t: *const c_char) {
    let r = unsafe { &*(ctx as *const Recorder) };
    r.events.lock().unwrap().push(format!("token {id} {}", unsafe { text(t) }));
}

unsafe extern "C" fn on_done(ctx: *mut c_void, id: i64, finish: *const c_char, err: *const c_char) {
    let r = unsafe { &*(ctx as *const Recorder) };
    let line = format!("done {id} {} {}", unsafe { text(finish) }, unsafe { text(err) });
    r.events.lock().unwrap().push(line.clone());
    r.ends.lock().unwrap().send(line).unwrap();
}

unsafe extern "C" fn on_progress(ctx: *mut c_void, done: u64, total: u64, state: i32, err: *const c_char) {
    let r = unsafe { &*(ctx as *const Recorder) };
    let line = format!("progress {done}/{total} {state} {}", unsafe { text(err) });
    r.events.lock().unwrap().push(line.clone());
    if state != 0 {
        r.ends.lock().unwrap().send(line).unwrap();
    }
}

fn wait(rx: &Receiver<String>) -> String {
    rx.recv_timeout(Duration::from_secs(120)).expect("final callback")
}

// ---------------------------------------------------------------- Header

const EXPORTS: [&str; 10] = [
    "cl_abi_version", "cl_cancel", "cl_chat", "cl_download", "cl_embed",
    "cl_free_floats", "cl_free_string", "cl_init", "cl_status_json", "cl_unload",
];

#[test]
fn rust_signatures_match_the_frozen_abi() {
    let _: extern "C" fn() -> u32 = cl_abi_version;
    let _: unsafe extern "C" fn(*const c_char, *mut *mut c_char) -> i32 = cl_init;
    let _: extern "C" fn() -> *mut c_char = cl_status_json;
    let _: unsafe extern "C" fn(*const c_char, ProgressFn, *mut c_void, *mut *mut c_char) -> i32 = cl_download;
    let _: unsafe extern "C" fn(*const c_char, *mut *mut f32, *mut usize, *mut usize, *mut *mut c_char) -> i32 = cl_embed;
    let _: unsafe extern "C" fn(*const c_char, TokenFn, DoneFn, *mut c_void, *mut *mut c_char) -> i64 = cl_chat;
    let _: extern "C" fn(i64) -> i32 = cl_cancel;
    let _: extern "C" fn() -> i32 = cl_unload;
    let _: unsafe extern "C" fn(*mut c_char) = cl_free_string;
    let _: unsafe extern "C" fn(*mut f32, usize) = cl_free_floats;
}

#[test]
fn header_names_and_version_match() {
    let header = std::fs::read_to_string(header_path()).expect("caracol_llm.h");
    let code: String = header.lines().map(|l| l.split("//").next().unwrap()).collect::<Vec<_>>().join("\n");
    let mut names: Vec<&str> = Vec::new();
    for (i, _) in code.match_indices("cl_") {
        let rest = &code[i..];
        let end = rest.find(|c: char| !(c.is_ascii_alphanumeric() || c == '_')).unwrap_or(rest.len());
        let word_start = i == 0 || !code.as_bytes()[i - 1].is_ascii_alphanumeric() && code.as_bytes()[i - 1] != b'_';
        if word_start && rest[end..].starts_with('(') {
            names.push(&rest[..end]);
        }
    }
    names.sort();
    assert_eq!(names, EXPORTS);
    assert!(code.contains(&format!("#define CL_ABI_VERSION {ABI_VERSION}\n")));
    assert_eq!(cl_abi_version(), ABI_VERSION);
}

#[test]
fn header_compiles_as_c_and_cpp() {
    let header = header_path();
    for lang in ["c", "c++"] {
        let out = std::process::Command::new("/usr/bin/cc")
            .args(["-fsyntax-only", "-Wall", "-Werror", "-x", lang, &header])
            .output()
            .unwrap();
        assert!(out.status.success(), "{lang}: {}", String::from_utf8_lossy(&out.stderr));
    }
}

// ---------------------------------------------------------------- cl_* (shared runtime)

#[test]
fn init_is_idempotent_and_refuses_another_folder() {
    global();
    global();
    let mut err = null_mut();
    assert_eq!(unsafe { cl_init(cs("/tmp/some-other-models").as_ptr(), &mut err) }, 409);
    assert_eq!(take(err)["error"]["status"], 409);
    assert_eq!(unsafe { cl_init(std::ptr::null(), &mut err) }, 400);
    assert!(take(err)["error"]["message"].as_str().unwrap().contains("models_dir"));
    assert_eq!(unsafe { cl_init(cs("").as_ptr(), std::ptr::null_mut()) }, 400); // NULL err_json is fine
}

#[test]
fn status_lists_the_models_without_loading() {
    global();
    let status = take(cl_status_json());
    let models = status["models"].as_array().unwrap();
    assert_eq!(models.len(), 2);
    assert_eq!(models[0]["name"], "gemma4:e2b");
    assert_eq!(models[1]["kind"], "embedding");
    for m in models {
        assert_eq!(m["present"], false);
        assert_eq!(m["loaded"], false);
        assert_eq!(m["download"], "idle");
        assert_eq!(m["bytes_downloaded"], 0);
    }
}

#[test]
fn status_before_init_is_error_json() {
    let body = take(status_json_on(Err(ApiError::unavailable("cl_init was not called."))));
    assert_eq!(body["error"]["status"], 503);
}

#[test]
fn embed_refuses_cleanly() {
    global();
    let (mut floats, mut count, mut dims, mut err) = (1 as *mut f32, 7usize, 7usize, null_mut());
    let missing = cs(r#"{"model":"embeddinggemma:300m-bf16","input":["hello"]}"#);
    assert_eq!(unsafe { cl_embed(missing.as_ptr(), &mut floats, &mut count, &mut dims, &mut err) }, 404);
    assert!(floats.is_null());
    assert_eq!((count, dims), (0, 0));
    assert!(take(err)["error"]["message"].as_str().unwrap().contains("not downloaded"));
    for (body, status) in [
        (r#"{"model":"gemma4:e2b","input":"x"}"#, 400),
        (r#"{"model":"nope","input":"x"}"#, 404),
        ("not json", 400),
    ] {
        let body = cs(body);
        assert_eq!(unsafe { cl_embed(body.as_ptr(), &mut floats, &mut count, &mut dims, &mut err) }, status);
        assert_eq!(take(err)["error"]["status"], status);
    }
    let all_null = unsafe { cl_embed(std::ptr::null(), null_mut(), null_mut(), null_mut(), null_mut()) };
    assert_eq!(all_null, 400);
}

#[test]
fn chat_refuses_cleanly_without_callbacks() {
    global();
    let (r, rx) = recorder();
    let mut err = null_mut();
    for (body, status) in [
        (r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"x"}],"tools":[{"type":"function"}]}"#, 400),
        (r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"hi"}]}"#, 404),
        (r#"{"model":"embeddinggemma:300m-bf16","messages":[{"role":"user","content":"hi"}]}"#, 400),
        ("{", 400),
    ] {
        let body = cs(body);
        let id = unsafe { cl_chat(body.as_ptr(), Some(on_token), Some(on_done), ctx(&r), &mut err) };
        assert_eq!(id, 0);
        assert_eq!(take(err)["error"]["status"], status);
    }
    let body = cs(r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"hi"}]}"#);
    assert_eq!(unsafe { cl_chat(body.as_ptr(), None, None, ctx(&r), &mut err) }, 0);
    assert!(take(err)["error"]["message"].as_str().unwrap().contains("NULL"));
    assert!(rx.recv_timeout(Duration::from_millis(200)).is_err());
    assert!(r.events.lock().unwrap().is_empty());
}

#[test]
fn cancel_of_an_unknown_id_is_404() {
    global();
    for id in [0, -1, 1 << 40] {
        assert_eq!(cl_cancel(id), 404);
    }
}

#[test]
fn unload_without_models_succeeds() {
    global();
    assert_eq!(cl_unload(), 0);
}

#[test]
fn download_refuses_unknown_names() {
    global();
    let mut err = null_mut();
    assert_eq!(unsafe { cl_download(cs("llama:70b").as_ptr(), None, null_mut(), &mut err) }, 404);
    assert_eq!(take(err)["error"]["status"], 404);
    assert_eq!(unsafe { cl_download(std::ptr::null(), None, null_mut(), &mut err) }, 400);
    assert_eq!(take(err)["error"]["status"], 400);
}

#[test]
fn free_functions_accept_null() {
    unsafe {
        cl_free_string(null_mut());
        cl_free_floats(null_mut(), 0);
    }
}

// ---------------------------------------------------------------- *_on (own runtimes)

/// A runtime whose folder holds sparse files of the right size: "present",
/// but not loadable.
fn runtime_with_fake(model: &str) -> (Runtime, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    let m = models::find(model).unwrap();
    let file = std::fs::File::create(dir.path().join(m.file_name())).unwrap();
    file.set_len(m.size).unwrap(); // sparse: no disk used
    if m.f16_fix {
        // A "fixed copy" exists, so the test skips the 3.5 GB hash.
        std::fs::write(fix::fixed_path(dir.path(), &m.file_name()), b"junk").unwrap();
    }
    (Runtime::new(dir.path().to_path_buf()).unwrap(), dir)
}

#[test]
fn embed_load_failure_is_an_error() {
    let (rt, _dir) = runtime_with_fake("embeddinggemma:300m-bf16");
    let (mut floats, mut count, mut dims, mut err) = (null_mut(), 0, 0, null_mut());
    let body = cs(r#"{"model":"embeddinggemma:300m-bf16","input":["hello"]}"#);
    let status = unsafe { embed_on(Ok(&rt), body.as_ptr(), &mut floats, &mut count, &mut dims, &mut err) };
    assert_eq!(status, 503);
    assert!(floats.is_null());
    assert!(take(err)["error"]["message"].as_str().unwrap().contains("could not be loaded"));
    assert_eq!(rt.status()["models"][1]["loaded"], false);
    rt.unload().unwrap();
}

#[test]
fn chat_load_failure_arrives_through_on_done() {
    let (rt, _dir) = runtime_with_fake("gemma4:e2b");
    let (r, rx) = recorder();
    let mut err = null_mut();
    let body = cs(r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"hi"}]}"#);
    let id = unsafe { chat_on(Ok(&rt), body.as_ptr(), Some(on_token), Some(on_done), ctx(&r), &mut err) };
    assert!(id > 0);
    assert!(err.is_null());
    let end = wait(&rx);
    assert!(end.starts_with(&format!("done {id} error {{")), "{end}");
    assert!(end.contains("\"status\":503"), "{end}");
    assert_eq!(r.events.lock().unwrap().len(), 1); // no tokens, one done
    assert!(!rt.cancel(id)); // ended: unknown now
    // A second chat gets the next id and also ends exactly once.
    let id2 = unsafe { chat_on(Ok(&rt), body.as_ptr(), Some(on_token), Some(on_done), ctx(&r), &mut err) };
    assert_eq!(id2, id + 1);
    wait(&rx);
    assert!(rx.recv_timeout(Duration::from_millis(200)).is_err());
}

/// Queues a job that holds the chat thread until the returned sender sends.
fn block_chat_thread(rt: &Runtime) -> Sender<()> {
    let (release, held) = channel::<()>();
    let job = ChatJob {
        original: PathBuf::new(),
        model: models::find("gemma4:e2b").unwrap(),
        request: api::parse_chat(br#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"x"}]}"#).unwrap(),
        cancel: Arc::new(AtomicBool::new(true)), // so the thread answers it at once ...
        reply: ChatReply::new(Box::new(|_| {}), Box::new(move |_| {
            let _ = held.recv(); // ... and waits here
        })),
    };
    rt.chat.send(Msg::Job(job)).unwrap();
    release
}

#[test]
fn cancel_of_a_queued_chat_ends_it_cancelled() {
    let (rt, _dir) = runtime_with_fake("gemma4:e2b");
    let (r, rx) = recorder();
    let release = block_chat_thread(&rt);
    let body = cs(r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"hi"}]}"#);
    let mut err = null_mut();
    let id = unsafe { chat_on(Ok(&rt), body.as_ptr(), Some(on_token), Some(on_done), ctx(&r), &mut err) };
    assert!(id > 0);
    assert!(rt.cancel(id));
    release.send(()).unwrap();
    assert_eq!(wait(&rx), format!("done {id} cancelled NULL"));
    assert!(!rt.cancel(id));
}

#[test]
fn unload_cancels_queued_chats_and_waits() {
    let (rt, _dir) = runtime_with_fake("gemma4:e2b");
    let (r, rx) = recorder();
    let release = block_chat_thread(&rt);
    let body = cs(r#"{"model":"gemma4:e2b","messages":[{"role":"user","content":"hi"}]}"#);
    let mut err = null_mut();
    let id = unsafe { chat_on(Ok(&rt), body.as_ptr(), Some(on_token), Some(on_done), ctx(&r), &mut err) };
    let flag = lock(&rt.chats)[&id].clone();
    std::thread::scope(|s| {
        let unload = s.spawn(|| rt.unload());
        while !flag.load(Ordering::SeqCst) {
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(!unload.is_finished()); // waits for the busy chat thread
        release.send(()).unwrap();
        assert_eq!(unload.join().unwrap(), Ok(()));
    });
    assert_eq!(wait(&rx), format!("done {id} cancelled NULL"));
}

#[test]
fn download_of_a_present_model_reports_done() {
    let (rt, _dir) = runtime_with_fake("embeddinggemma:300m-bf16");
    let (r, rx) = recorder();
    let mut err = null_mut();
    let name = cs("embeddinggemma:300m-bf16");
    assert_eq!(unsafe { download_on(Ok(&rt), name.as_ptr(), Some(on_progress), ctx(&r), &mut err) }, 0);
    assert!(err.is_null());
    assert_eq!(wait(&rx), "progress 621867104/621867104 1 NULL");
    assert_eq!(rt.status()["models"][1]["download"], "done");
    // NULL progress is allowed; the status shows the end.
    assert_eq!(unsafe { download_on(Ok(&rt), name.as_ptr(), None, null_mut(), &mut err) }, 0);
    for _ in 0..100 {
        if rt.status()["models"][1]["download"] == "done" {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("download never ended");
}
