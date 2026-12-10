//! Embedding benchmark through the C ABI, the way the browser's caracol_llm
//! utility process calls it: dlopen the dylib, cl_init, then cl_embed in
//! batches of kEmbedBatchTexts (8) with the EmbeddingGemma document prompt.
//!
//!   cargo build --release --example embed_bench
//!   embed_bench --lib <libcaracol_llm.dylib> --out v.f32 [--ref base.f32]
//!       [--models DIR] [--corpus chunks.jsonl] [--n 512] [--batch 8]
//!
//! Writes the vectors as raw little-endian f32 (n * dims). With --ref it
//! prints the cosine of each vector against the reference file.

use std::ffi::{CStr, CString, c_char, c_void};
use std::io::BufRead;
use std::time::Instant;

unsafe extern "C" {
    fn dlopen(path: *const c_char, mode: i32) -> *mut c_void;
    fn dlsym(handle: *mut c_void, name: *const c_char) -> *mut c_void;
    fn dlerror() -> *const c_char;
    fn _dyld_image_count() -> u32;
    fn _dyld_get_image_name(i: u32) -> *const c_char;
    fn getrusage(who: i32, usage: *mut [i64; 18]) -> i32;
}

type InitFn = unsafe extern "C" fn(*const c_char, *mut *mut c_char) -> i32;
type EmbedFn = unsafe extern "C" fn(*const c_char, *mut *mut f32, *mut usize, *mut usize, *mut *mut c_char) -> i32;
type FreeFn = unsafe extern "C" fn(*mut f32, usize);

fn arg(args: &[String], name: &str, default: &str) -> String {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned().unwrap_or_else(|| default.to_owned())
}

unsafe fn sym<T>(lib: *mut c_void, name: &str) -> T {
    let c = CString::new(name).unwrap();
    let p = unsafe { dlsym(lib, c.as_ptr()) };
    assert!(!p.is_null(), "missing symbol {name}");
    unsafe { std::mem::transmute_copy(&p) }
}

/// The Metal driver bundle is loaded only when wgpu opened a Metal device.
fn metal_driver_loaded() -> Option<String> {
    (0..unsafe { _dyld_image_count() }).find_map(|i| {
        let name = unsafe { CStr::from_ptr(_dyld_get_image_name(i)) }.to_string_lossy().into_owned();
        name.contains("AGXMetal").then_some(name)
    })
}

fn pct(sorted: &[f64], p: f64) -> f64 {
    sorted[((sorted.len() - 1) as f64 * p).round() as usize]
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let home = std::env::var("HOME").unwrap();
    let lib_path = arg(&args, "--lib", "target/release/libcaracol_llm.dylib");
    let models = arg(&args, "--models", &format!("{home}/Library/Application Support/Caracol/Caracol/models"));
    let corpus = arg(&args, "--corpus", &format!("{home}/caracol-history/chunks.jsonl"));
    let n: usize = arg(&args, "--n", "512").parse().unwrap();
    let batch: usize = arg(&args, "--batch", "8").parse().unwrap();
    let out = arg(&args, "--out", "vectors.f32");
    let reference = arg(&args, "--ref", "");
    let model = arg(&args, "--model", "embeddinggemma:300m-bf16");

    // memory_text.cc EmbedDocumentText for EmbeddingGemma; the corpus has no titles.
    let texts: Vec<String> = std::io::BufReader::new(std::fs::File::open(&corpus).expect("corpus"))
        .lines()
        .take(n)
        .map(|l| {
            let v: serde_json::Value = serde_json::from_str(&l.unwrap()).unwrap();
            format!("title: none | text: {}", v["text"].as_str().unwrap())
        })
        .collect();
    let chars: usize = texts.iter().map(|t| t.chars().count()).sum();
    println!("texts {} (mean {} chars), batch {batch}", texts.len(), chars / texts.len());

    let (init, embed, free) = unsafe {
        let c = CString::new(lib_path.clone()).unwrap();
        let lib = dlopen(c.as_ptr(), 2 /* RTLD_NOW */);
        assert!(!lib.is_null(), "dlopen: {}", CStr::from_ptr(dlerror()).to_string_lossy());
        (sym::<InitFn>(lib, "cl_init"), sym::<EmbedFn>(lib, "cl_embed"), sym::<FreeFn>(lib, "cl_free_floats"))
    };
    let call = |inputs: &[String]| -> (Vec<f32>, usize) {
        let body = CString::new(serde_json::json!({"model": model, "input": inputs}).to_string()).unwrap();
        let (mut p, mut count, mut dims, mut err) = (std::ptr::null_mut(), 0usize, 0usize, std::ptr::null_mut());
        let rc = unsafe { embed(body.as_ptr(), &mut p, &mut count, &mut dims, &mut err) };
        assert_eq!(rc, 0, "cl_embed: {}", unsafe { CStr::from_ptr(err) }.to_string_lossy());
        assert_eq!(count, inputs.len());
        let v = unsafe { std::slice::from_raw_parts(p, count * dims) }.to_vec();
        unsafe { free(p, count * dims) };
        (v, dims)
    };

    let t0 = Instant::now();
    let dir = CString::new(models).unwrap();
    let mut err = std::ptr::null_mut();
    assert_eq!(unsafe { init(dir.as_ptr(), &mut err) }, 0, "cl_init failed");
    call(&["warm up".to_owned()]); // loads the model
    println!("load {:.2} s", t0.elapsed().as_secs_f64());
    println!("metal driver: {}", metal_driver_loaded().unwrap_or_else(|| "NOT loaded".into()));

    let mut vectors = Vec::new();
    let mut dims = 0;
    let mut batch_ms = Vec::new();
    let t1 = Instant::now();
    for (i, group) in texts.chunks(batch).enumerate() {
        let tb = Instant::now();
        let (v, d) = call(group);
        batch_ms.push(tb.elapsed().as_secs_f64() * 1e3);
        vectors.extend(v);
        dims = d;
        if i % 8 == 7 {
            eprintln!("  {} / {} vectors, {:.2}/s", vectors.len() / dims, texts.len(), (vectors.len() / dims) as f64 / t1.elapsed().as_secs_f64());
        }
    }
    let secs = t1.elapsed().as_secs_f64();
    batch_ms.sort_by(f64::total_cmp);
    println!("embed {} vectors x {dims} in {secs:.1} s = {:.2} vectors/s", texts.len(), texts.len() as f64 / secs);
    println!("batch ms p50 {:.0} p95 {:.0} max {:.0}", pct(&batch_ms, 0.5), pct(&batch_ms, 0.95), pct(&batch_ms, 1.0));
    std::fs::write(&out, vectors.iter().flat_map(|x| x.to_le_bytes()).collect::<Vec<u8>>()).unwrap();
    println!("wrote {out}");
    let mut usage = [0i64; 18];
    unsafe { getrusage(0, &mut usage) };
    // struct rusage: two timevals (4 x i64), then ru_maxrss in bytes on macOS.
    println!("peak RSS {} MB", usage[4] / (1 << 20));

    if !reference.is_empty() {
        let bytes = std::fs::read(&reference).unwrap();
        let r: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
        // A shorter run (--n) compares with the first vectors of the reference.
        assert!(r.len() >= vectors.len(), "reference is shorter");
        let cos: Vec<f64> = r
            .chunks(dims)
            .zip(vectors.chunks(dims))
            .map(|(a, b)| {
                let dot: f64 = a.iter().zip(b).map(|(x, y)| (*x as f64) * (*y as f64)).sum();
                let na: f64 = a.iter().map(|x| (*x as f64).powi(2)).sum::<f64>().sqrt();
                let nb: f64 = b.iter().map(|x| (*x as f64).powi(2)).sum::<f64>().sqrt();
                dot / (na * nb)
            })
            .collect();
        let min = cos.iter().copied().fold(1.0, f64::min);
        let mean_dist = cos.iter().map(|c| 1.0 - c).sum::<f64>() / cos.len() as f64;
        println!(
            "vs reference: min cosine {min:.6}, max distance {:.2e}, mean distance {mean_dist:.2e}, below 0.999: {}",
            1.0 - min,
            cos.iter().filter(|c| **c < 0.999).count()
        );
    }
}
