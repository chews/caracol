//! The models this library serves, where their files are, and their
//! resumable, sha256-checked download from the Ollama registry. Taken from
//! caracol_llm/src/models.rs; the download is blocking (no tokio) and
//! reports progress.
//!
//! A file is named `sha256-<hex>` after its registry digest, the same name
//! Ollama uses in `~/.ollama/models/blobs`.

use std::collections::HashMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::api::ApiError;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ModelKind {
    Chat,
    Embedding,
}

#[derive(Debug)]
pub struct KnownModel {
    /// The model id clients send (Ollama naming).
    pub name: &'static str,
    pub kind: ModelKind,
    /// Repository under registry.ollama.ai/v2/library/.
    pub repo: &'static str,
    pub digest_hex: &'static str,
    pub size: u64,
    pub license: &'static str,
    /// Serve a copy with BF16 tensors as F16 (fix.rs).
    pub f16_fix: bool,
}

/// Registry metadata read 2026-12-07 (RULLAMA-PLAN.md section 3).
pub const KNOWN_MODELS: &[KnownModel] = &[
    KnownModel {
        name: "gemma4:e2b",
        kind: ModelKind::Chat,
        repo: "gemma4",
        digest_hex: "6dd7ac24fe13a238898e16e253ebc7a72fa27fb83f2658c2f6c241df3af5937d",
        size: 3_502_493_472,
        license: "Apache-2.0",
        f16_fix: true,
    },
    // BF16, not the smaller Q8_0 file: the engine's embedding path runs a
    // BF16-only matmul (reference/embed/gpu.rs), so the Q8_0 file gave NaN
    // vectors (measured 2026-12-07, RESULTS.md); embed.rs now dequantizes
    // to f32, and the BF16 file keeps the checked vectors. Registry tag
    // embeddinggemma:latest.
    KnownModel {
        name: "embeddinggemma:300m-bf16",
        kind: ModelKind::Embedding,
        repo: "embeddinggemma",
        digest_hex: "0800cbac9c2064dde519420e75e512a83cb360de3ad5df176185dc69652fc515",
        size: 621_867_104,
        license: "Gemma Terms of Use",
        f16_fix: false,
    },
];

impl KnownModel {
    pub fn file_name(&self) -> String {
        format!("sha256-{}", self.digest_hex)
    }

    pub fn url(&self) -> String {
        format!(
            "https://registry.ollama.ai/v2/library/{}/blobs/sha256:{}",
            self.repo, self.digest_hex
        )
    }

    pub fn download_spec(&self, dir: &Path) -> DownloadSpec {
        DownloadSpec {
            url: self.url(),
            target: dir.join(self.file_name()),
            size: self.size,
            digest_hex: self.digest_hex.to_owned(),
            allow_http: false,
        }
    }
}

pub fn find(name: &str) -> Option<&'static KnownModel> {
    KNOWN_MODELS.iter().find(|m| m.name == name)
}

#[derive(Debug, Clone, PartialEq)]
pub enum DownloadState {
    Running,
    Done,
    Failed(String),
}

pub struct ModelStore {
    dir: PathBuf,
    downloads: Mutex<HashMap<&'static str, DownloadState>>,
}

impl ModelStore {
    pub fn new(dir: PathBuf) -> Self {
        Self { dir, downloads: Mutex::new(HashMap::new()) }
    }

    pub fn dir(&self) -> &Path {
        &self.dir
    }

    /// The file of `model` if one of the right size exists. Digests are
    /// checked when a file is downloaded, not at every start (3.5 GB).
    pub fn path_of(&self, model: &KnownModel) -> Option<PathBuf> {
        let path = self.dir.join(model.file_name());
        (file_len(&path) == model.size).then_some(path)
    }

    /// The file for a request: the model must be known, of `kind`, and on disk.
    pub fn resolve(&self, name: &str, kind: ModelKind) -> Result<(PathBuf, &'static KnownModel), ApiError> {
        let Some(model) = find(name) else {
            return Err(ApiError::not_found(format!("model '{name}' not found")));
        };
        if model.kind != kind {
            return Err(ApiError::bad_request(match model.kind {
                ModelKind::Chat => format!("'{name}' is a chat model; use cl_chat."),
                ModelKind::Embedding => format!("'{name}' is an embedding model; use cl_embed."),
            }));
        }
        match self.path_of(model) {
            Some(path) => Ok((path, model)),
            None => Err(ApiError::not_found(format!(
                "model '{name}' is not downloaded yet (cl_download)"
            ))),
        }
    }

    /// The file the engine loads: the original, or for `f16_fix` models the
    /// fixed copy in our folder, made from the original if missing (blocking:
    /// hashes and copies the file once).
    pub fn serving_path(&self, model: &KnownModel, original: &Path) -> Result<PathBuf, String> {
        if !model.f16_fix {
            return Ok(original.to_path_buf());
        }
        let target = crate::fix::fixed_path(&self.dir, &model.file_name());
        crate::fix::ensure_fixed(original, &target, model.digest_hex)?;
        Ok(target)
    }

    /// Marks a download as started; false if one is already running.
    pub fn begin_download(&self, model: &'static KnownModel) -> bool {
        let mut downloads = self.downloads.lock().unwrap_or_else(|e| e.into_inner());
        if downloads.get(model.name) == Some(&DownloadState::Running) {
            return false;
        }
        downloads.insert(model.name, DownloadState::Running);
        true
    }

    pub fn end_download(&self, model: &'static KnownModel, result: Result<(), String>) {
        let state = match result {
            Ok(()) => DownloadState::Done,
            Err(e) => DownloadState::Failed(e),
        };
        self.downloads.lock().unwrap_or_else(|e| e.into_inner()).insert(model.name, state);
    }

    /// The body of cl_status_json (same shape as caracol_llm's
    /// GET /v1/caracol/status, parsed by ParseLocalModelStatus).
    pub fn status(&self, loaded: impl Fn(ModelKind) -> bool) -> Value {
        let downloads = self.downloads.lock().unwrap_or_else(|e| e.into_inner());
        let models: Vec<Value> = KNOWN_MODELS
            .iter()
            .map(|m| {
                let partial = partial_path(&self.dir.join(m.file_name()));
                let (state, error) = match downloads.get(m.name) {
                    None => ("idle", None),
                    Some(DownloadState::Running) => ("running", None),
                    Some(DownloadState::Done) => ("done", None),
                    Some(DownloadState::Failed(e)) => ("failed", Some(e.clone())),
                };
                let present = self.path_of(m).is_some();
                json!({
                    "name": m.name,
                    "kind": match m.kind { ModelKind::Chat => "chat", ModelKind::Embedding => "embedding" },
                    "size": m.size,
                    "present": present,
                    "bytes_downloaded": if present { m.size } else { file_len(&partial) },
                    "download": state,
                    "error": error,
                    "loaded": present && loaded(m.kind),
                    "license": m.license,
                })
            })
            .collect();
        json!({"models": models})
    }
}

// ---------------------------------------------------------------- Download

#[derive(Debug, Clone)]
pub struct DownloadSpec {
    pub url: String,
    pub target: PathBuf,
    pub size: u64,
    pub digest_hex: String,
    /// Tests only: allow plain http (a local file server).
    pub allow_http: bool,
}

pub fn partial_path(target: &Path) -> PathBuf {
    let mut name = target.file_name().unwrap_or_default().to_os_string();
    name.push(".partial");
    target.with_file_name(name)
}

fn file_len(path: &Path) -> u64 {
    std::fs::metadata(path).map(|m| m.len()).unwrap_or(0)
}

/// sha256 of a file as lower-case hex (blocking).
pub fn sha256_file(path: &Path) -> std::io::Result<String> {
    let mut file = std::fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hasher.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

/// curl exit codes for "the server cannot resume": restart from zero.
const CURL_RANGE_UNSUPPORTED: i32 = 33;
const CURL_BAD_RESUME: i32 = 36;

/// Runs curl to `partial`, calling `progress` with the file size about twice
/// a second.
// shortcut: a SIGKILLed host leaves curl running until it ends; the digest
// check catches a file two curls wrote. Upgrade: an in-process HTTP client.
fn run_curl(
    spec: &DownloadSpec,
    partial: &Path,
    resume: bool,
    progress: &mut dyn FnMut(u64),
) -> Result<(), (Option<i32>, String)> {
    let proto = if spec.allow_http { "=http,https" } else { "=https" };
    let mut cmd = Command::new("/usr/bin/curl");
    cmd.args(["--fail", "--location", "--silent", "--show-error", "--max-redirs", "5"])
        .args(["--retry", "3", "--retry-delay", "5", "--proto", proto, "--proto-redir", proto])
        .arg("--output")
        .arg(partial);
    if resume {
        cmd.args(["--continue-at", "-"]);
    }
    // Data goes as one argument; no shell is involved.
    cmd.arg(&spec.url).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| (None, format!("cannot run curl: {e}")))?;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                progress(file_len(partial));
                std::thread::sleep(Duration::from_millis(500));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err((None, format!("wait for curl: {e}")));
            }
        }
    };
    if status.success() {
        return Ok(());
    }
    let mut stderr = String::new();
    if let Some(mut pipe) = child.stderr.take() {
        let _ = pipe.read_to_string(&mut stderr);
    }
    Err((status.code(), stderr.trim().to_owned()))
}

/// Downloads `spec.url` to `spec.target`: resumes a `.partial` file, checks
/// the size and the sha256, then renames. A bad file is deleted. Blocking.
pub fn download(spec: &DownloadSpec, progress: &mut dyn FnMut(u64)) -> Result<(), String> {
    if file_len(&spec.target) == spec.size {
        return Ok(());
    }
    let dir = spec.target.parent().ok_or("target has no folder")?;
    std::fs::create_dir_all(dir).map_err(|e| format!("create {}: {e}", dir.display()))?;
    let partial = partial_path(&spec.target);
    if file_len(&partial) > spec.size {
        let _ = std::fs::remove_file(&partial);
    }
    if file_len(&partial) < spec.size {
        let resume = file_len(&partial) > 0;
        match run_curl(spec, &partial, resume, progress) {
            Ok(()) => {}
            Err((Some(code), _)) if resume && (code == CURL_RANGE_UNSUPPORTED || code == CURL_BAD_RESUME) => {
                let _ = std::fs::remove_file(&partial);
                run_curl(spec, &partial, false, progress).map_err(|(_, e)| format!("download failed: {e}"))?;
            }
            Err((_, e)) => return Err(format!("download failed: {e}")),
        }
    }
    let got = file_len(&partial);
    if got != spec.size {
        return Err(format!("downloaded {got} bytes, expected {}", spec.size));
    }
    progress(got);
    let digest = sha256_file(&partial).map_err(|e| format!("hash: {e}"))?;
    if digest != spec.digest_hex {
        let _ = std::fs::remove_file(&partial);
        return Err(format!("checksum mismatch: got sha256 {digest}, expected {}", spec.digest_hex));
    }
    std::fs::rename(&partial, &spec.target).map_err(|e| format!("rename: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Write};
    use std::net::TcpListener;
    use std::sync::Arc;

    /// A tiny HTTP/1.1 file server for one blob; records the Range headers.
    struct FileServer {
        url: String,
        ranges: Arc<Mutex<Vec<String>>>,
    }

    fn serve(body: Vec<u8>, support_range: bool) -> FileServer {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/blob", listener.local_addr().unwrap());
        let ranges = Arc::new(Mutex::new(Vec::new()));
        let seen = ranges.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else { continue };
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut range_start = None;
                loop {
                    let mut line = String::new();
                    if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
                        break;
                    }
                    if let Some(v) = line.to_ascii_lowercase().strip_prefix("range: bytes=") {
                        seen.lock().unwrap().push(v.trim().to_owned());
                        range_start = v.trim().trim_end_matches('-').parse::<usize>().ok();
                    }
                }
                let (status, start) = match range_start {
                    Some(s) if support_range => ("206 Partial Content", s),
                    _ => ("200 OK", 0),
                };
                let mut head = format!(
                    "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n",
                    body.len() - start
                );
                if start > 0 {
                    head += &format!("Content-Range: bytes {start}-{}/{}\r\n", body.len() - 1, body.len());
                }
                head += "\r\n";
                let _ = stream.write_all(head.as_bytes());
                let _ = stream.write_all(&body[start..]);
            }
        });
        FileServer { url, ranges }
    }

    fn blob() -> (Vec<u8>, String) {
        let data: Vec<u8> = (0..200_000u32).map(|i| (i % 251) as u8).collect();
        let hex = Sha256::digest(&data).iter().map(|b| format!("{b:02x}")).collect();
        (data, hex)
    }

    fn spec(server: &FileServer, dir: &Path, data: &[u8], hex: &str) -> DownloadSpec {
        DownloadSpec {
            url: server.url.clone(),
            target: dir.join("sha256-test"),
            size: data.len() as u64,
            digest_hex: hex.to_owned(),
            allow_http: true,
        }
    }

    #[test]
    fn downloads_and_checks_the_digest() {
        let (data, hex) = blob();
        let server = serve(data.clone(), true);
        let dir = tempfile::tempdir().unwrap();
        let s = spec(&server, dir.path(), &data, &hex);
        let mut seen = Vec::new();
        download(&s, &mut |n| seen.push(n)).unwrap();
        assert_eq!(std::fs::read(&s.target).unwrap(), data);
        assert!(!partial_path(&s.target).exists());
        assert!(server.ranges.lock().unwrap().is_empty());
        assert_eq!(seen.last(), Some(&(data.len() as u64))); // full size before hashing
        // Present: a second call does nothing.
        download(&s, &mut |_| panic!("no progress when present")).unwrap();
    }

    #[test]
    fn resumes_a_partial_file() {
        let (data, hex) = blob();
        let server = serve(data.clone(), true);
        let dir = tempfile::tempdir().unwrap();
        let s = spec(&server, dir.path(), &data, &hex);
        std::fs::write(partial_path(&s.target), &data[..70_000]).unwrap();
        download(&s, &mut |_| {}).unwrap();
        assert_eq!(std::fs::read(&s.target).unwrap(), data);
        assert_eq!(*server.ranges.lock().unwrap(), vec!["70000-".to_string()]);
    }

    #[test]
    fn restarts_when_the_server_cannot_resume() {
        let (data, hex) = blob();
        let server = serve(data.clone(), false);
        let dir = tempfile::tempdir().unwrap();
        let s = spec(&server, dir.path(), &data, &hex);
        std::fs::write(partial_path(&s.target), &data[..70_000]).unwrap();
        download(&s, &mut |_| {}).unwrap();
        assert_eq!(std::fs::read(&s.target).unwrap(), data);
    }

    #[test]
    fn a_wrong_digest_deletes_the_file() {
        let (data, _) = blob();
        let server = serve(data.clone(), true);
        let dir = tempfile::tempdir().unwrap();
        let s = spec(&server, dir.path(), &data, &"0".repeat(64));
        let err = download(&s, &mut |_| {}).unwrap_err();
        assert!(err.contains("checksum mismatch"), "{err}");
        assert!(!s.target.exists());
        assert!(!partial_path(&s.target).exists());
    }

    #[test]
    fn https_only_for_real_models() {
        let dir = tempfile::tempdir().unwrap();
        let mut s = find("gemma4:e2b").unwrap().download_spec(dir.path());
        assert!(s.url.starts_with("https://registry.ollama.ai/v2/library/gemma4/blobs/sha256:6dd7"));
        assert!(!s.allow_http);
        // curl refuses a plain-http URL when only https is allowed.
        s.url = "http://127.0.0.1:9/never".into();
        assert!(download(&s, &mut |_| {}).is_err());
    }

    #[test]
    fn resolve_checks_name_kind_and_presence() {
        let dir = tempfile::tempdir().unwrap();
        let store = ModelStore::new(dir.path().to_path_buf());
        assert_eq!(store.resolve("nope", ModelKind::Chat).unwrap_err().status, 404);
        assert_eq!(store.resolve("gemma4:e2b", ModelKind::Embedding).unwrap_err().status, 400);
        let missing = store.resolve("embeddinggemma:300m-bf16", ModelKind::Embedding).unwrap_err();
        assert!(missing.message.contains("not downloaded"));
        let status = store.status(|_| false);
        assert_eq!(status["models"][0]["present"], false);
        assert_eq!(status["models"][1]["license"], "Gemma Terms of Use");
    }

    #[test]
    fn a_file_of_the_wrong_size_is_not_present() {
        let dir = tempfile::tempdir().unwrap();
        let model = find("embeddinggemma:300m-bf16").unwrap();
        std::fs::write(dir.path().join(model.file_name()), b"short").unwrap();
        let store = ModelStore::new(dir.path().to_path_buf());
        assert!(store.path_of(model).is_none());
    }

    #[test]
    fn download_state_shows_in_status() {
        let dir = tempfile::tempdir().unwrap();
        let store = ModelStore::new(dir.path().to_path_buf());
        let model = find("gemma4:e2b").unwrap();
        assert!(store.begin_download(model));
        assert!(!store.begin_download(model)); // one at a time
        assert_eq!(store.status(|_| false)["models"][0]["download"], "running");
        store.end_download(model, Err("boom".into()));
        let status = store.status(|_| false);
        assert_eq!(status["models"][0]["download"], "failed");
        assert_eq!(status["models"][0]["error"], "boom");
        assert!(store.begin_download(model)); // a failed one may restart
    }
}
