//! The EmbeddingGemma forward. Same math as the engine's `EmbeddingModel`
//! (`embed.rs`, `reference/embed/gpu.rs`, MIT OR Apache-2.0, Copyright
//! Brainwires) at the pinned commit, built from the engine's public parts,
//! with these changes (BENCH.md):
//! - the matmuls and attention run on Accelerate's sgemm (the CPU matrix
//!   unit) with f32 weights, not on the GPU: about 2x faster here than the
//!   engine's BF16 WGSL kernel, and no GPU readback per matmul;
//! - the texts of a request run at the same time, one forward each, and
//!   per-row work (norms, RoPE, GeGLU) runs on all cores;
//! - norm weights and the RoPE angles are computed once, buffers reused.
//!
//! Vectors match the engine's to cosine >= 0.99999 (summation order only).

use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, Mutex};

use rullama_engine::gguf::{FileFetcher, GgufReader, TensorFetcher};
use rullama_engine::reference::Weights;
use rullama_engine::reference::embed::{EmbedConfig, EmbedModel, LayerKind};
use rullama_engine::tokenizer::SpmTokenizer;

pub struct Embedder {
    /// For the `token_embd` rows, read per token (the table is 400 MB).
    /// Not Sync, so it stays out of the forward threads.
    weights: Weights,
    tok: SpmTokenizer,
    bos: Option<u32>,
    eos: Option<u32>,
    net: Net,
}

/// The layers; shared by the forward threads.
struct Net {
    cfg: EmbedConfig,
    /// Every tensor but `token_embd` as f32 (~420 MB): norms, and matrices
    /// transposed to `[k, n]`, which sgemm reads faster.
    w: HashMap<String, Vec<f32>>,
}

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

impl Embedder {
    pub fn load(path: &Path) -> Result<Self, String> {
        let fetcher: Arc<dyn TensorFetcher> = Arc::new(FileFetcher::open(path).map_err(err)?);
        let reader = Arc::new(pollster::block_on(GgufReader::new_streaming(fetcher)).map_err(err)?);
        let tok = SpmTokenizer::from_gguf(&reader).map_err(err)?;
        let meta_u32 = |k: &str, d: u32| reader.get(k).ok().and_then(|v| v.as_u32().ok()).unwrap_or(d);
        let meta_bool = |k: &str, d: bool| reader.get(k).ok().and_then(|v| v.as_bool().ok()).unwrap_or(d);
        let bos = meta_bool("tokenizer.ggml.add_bos_token", true).then(|| meta_u32("tokenizer.ggml.bos_token_id", 2));
        let eos = meta_bool("tokenizer.ggml.add_eos_token", true).then(|| meta_u32("tokenizer.ggml.eos_token_id", 1));
        let EmbedModel { cfg, weights } = EmbedModel::new(reader.clone()).map_err(err)?;
        let mut w = HashMap::new();
        for t in reader.tensors().iter().filter(|t| t.name != "token_embd.weight") {
            let mut v = weights.load(&t.name).map_err(err)?;
            if let [k, n] = t.dims[..] {
                v = transposed(&v, n as usize, k as usize);
            }
            w.insert(t.name.clone(), v);
        }
        Ok(Self { weights, tok, bos, eos, net: Net { cfg, w } })
    }

    pub fn dim(&self) -> usize {
        self.net.cfg.embed_dim as usize
    }

    /// L2-normalized vectors of length `min(target_dim, dim)` (0 = full).
    pub fn embed(&self, texts: &[String], target_dim: usize) -> Result<Vec<Vec<f32>>, String> {
        let (tok, bos, eos) = (&self.tok, self.bos, self.eos);
        let mut seqs = vec![Vec::new(); texts.len()];
        each(true, seqs.iter_mut().zip(texts).collect(), |(ids, text): (&mut Vec<u32>, &String)| {
            *ids = bos.into_iter().chain(tok.encode(text)).chain(eos).collect();
        });
        // Token embeddings, scaled by sqrt(d_model).
        let d = self.net.cfg.d_model as usize;
        let embd_scale = (d as f32).sqrt();
        let mut hiddens = Vec::with_capacity(seqs.len());
        for ids in &seqs {
            let mut hidden = Vec::with_capacity(ids.len() * d);
            for &id in ids {
                let row = self.weights.load_row("token_embd.weight", id as usize).map_err(err)?;
                hidden.extend(row.iter().map(|x| x * embd_scale));
            }
            hiddens.push(hidden);
        }
        // One level of threads: across texts, or inside the only text.
        let inner = seqs.len() == 1;
        let mut out = vec![Ok(Vec::new()); seqs.len()];
        let net = &self.net;
        each(!inner, out.iter_mut().zip(hiddens).collect(), |(slot, hidden): (&mut Result<Vec<f32>, String>, Vec<f32>)| {
            *slot = net.forward(hidden, target_dim, inner);
        });
        out.into_iter().collect()
    }
}

impl Net {
    fn get(&self, name: &str) -> Result<&[f32], String> {
        self.w.get(name).map(Vec::as_slice).ok_or_else(|| format!("missing tensor {name}"))
    }

    /// One text, from its scaled token embeddings `hidden[t, d_model]`;
    /// `par`: per-row work on all cores.
    fn forward(&self, mut hidden: Vec<f32>, target_dim: usize, par: bool) -> Result<Vec<f32>, String> {
        let cfg = &self.cfg;
        let d = cfg.d_model as usize;
        let (nq, nk) = ((cfg.n_heads * cfg.head_dim) as usize, (cfg.n_kv_heads * cfg.head_dim) as usize);
        let ffn = cfg.ffn as usize;
        let t = hidden.len() / d;
        if t == 0 {
            return Err("empty input".into());
        }
        let mut b = Buffers {
            x: vec![0f32; t * d],
            q: vec![0f32; t * nq],
            k: vec![0f32; t * nk],
            v: vec![0f32; t * nk],
            ctx: vec![0f32; t * nq],
            scores: vec![0f32; ROW_BLOCK.min(t) * t],
            out: vec![0f32; t * d],
            gate: vec![0f32; t * ffn],
            up: vec![0f32; t * ffn],
            act: vec![0f32; t * ffn],
            rope: rope_table(cfg, t),
        };
        for layer in 0..cfg.n_layers {
            self.layer(layer, &mut hidden, &mut b, par)?;
        }

        // Final norm and mean pool.
        norm_rows(par, &hidden, self.get("output_norm.weight")?, cfg.rms_eps, d, &mut b.x);
        let mut pooled = vec![0f32; d];
        for row in b.x.chunks(d) {
            pooled.iter_mut().zip(row).for_each(|(a, x)| *a += x);
        }
        pooled.iter_mut().for_each(|a| *a *= 1.0 / t as f32);

        // Dense head, then Matryoshka truncation and L2 normalization.
        let dense0 = self.get("dense.0.weight")?;
        let dense1 = self.get("dense.1.weight")?;
        let inter = dense0.len() / d;
        let mut mid = vec![0f32; inter];
        matmul(&pooled, d, dense0, inter, &mut mid);
        let mut projected = vec![0f32; dense1.len() / inter];
        matmul(&mid, inter, dense1, projected.len(), &mut projected);
        let keep = if target_dim == 0 { projected.len() } else { target_dim.min(projected.len()) };
        Ok(l2_normalized(&projected[..keep]))
    }

    fn layer(&self, layer: u32, hidden: &mut [f32], b: &mut Buffers, par: bool) -> Result<(), String> {
        let cfg = &self.cfg;
        let d = cfg.d_model as usize;
        let eps = cfg.rms_eps;
        let (nh, nkv, hd) = (cfg.n_heads as usize, cfg.n_kv_heads as usize, cfg.head_dim as usize);
        let (nq, nk) = (nh * hd, nkv * hd);
        let ffn = cfg.ffn as usize;
        let t = hidden.len() / d;
        let w = |s: &str| self.get(&format!("blk.{layer}.{s}.weight"));

        // ===== attention =====
        norm_rows(par, hidden, w("attn_norm")?, eps, d, &mut b.x);
        matmul(&b.x, d, w("attn_q")?, nq, &mut b.q);
        matmul(&b.x, d, w("attn_k")?, nk, &mut b.k);
        matmul(&b.x, d, w("attn_v")?, nk, &mut b.v);
        // QK-norm per head, then NeoX RoPE at the row's position.
        let half = hd / 2;
        let rope = &b.rope;
        for (all, width, norm) in [(&mut b.q, nq, w("attn_q_norm")?), (&mut b.k, nk, w("attn_k_norm")?)] {
            rows(par, all, width, |p, row| {
                let mut normed = vec![0f32; width];
                let cs = &rope[p * half..(p + 1) * half];
                for (src, x) in row.chunks(hd).zip(normed.chunks_mut(hd)) {
                    rmsnorm(src, norm, eps, x);
                    for (i, &(c, s)) in cs.iter().enumerate() {
                        let (a, b) = (x[i], x[i + half]);
                        x[i] = a * c - b * s;
                        x[i + half] = a * s + b * c;
                    }
                }
                row.copy_from_slice(&normed);
            });
        }

        // Per head: softmax(mask(Q·K^T / sqrt(hd))) · V.
        let scale = 1.0 / (hd as f32).sqrt();
        let is_swa = matches!(cfg.kind(layer), LayerKind::SlidingWindow);
        let window = cfg.sliding_window as usize;
        for (qh, i0) in (0..nh).flat_map(|h| (0..t).step_by(ROW_BLOCK).map(move |i0| (h, i0))) {
            let m = ROW_BLOCK.min(t - i0);
            let (qo, ko) = (i0 * nq + qh * hd, (qh / (nh / nkv)) * hd);
            let scores = &mut b.scores[..m * t];
            sgemm(m, t, hd, scale, &b.q[qo..], nq, &b.k[ko..], nk, true, scores, t);
            for (r, row) in scores.chunks_mut(t).enumerate() {
                let i = i0 + r;
                for (j, s) in row.iter_mut().enumerate() {
                    let within = if cfg.causal {
                        j <= i && (!is_swa || i - j < window)
                    } else {
                        !is_swa || i.abs_diff(j) < window
                    };
                    if !within {
                        *s = f32::NEG_INFINITY;
                    }
                }
                softmax(row);
            }
            sgemm(m, hd, t, 1.0, scores, t, &b.v[ko..], nk, false, &mut b.ctx[qo..], nq);
        }
        matmul(&b.ctx, nq, w("attn_output")?, d, &mut b.out);
        add_normed(par, hidden, &b.out, w("post_attention_norm")?, eps, d);

        // ===== MLP =====
        norm_rows(par, hidden, w("ffn_norm")?, eps, d, &mut b.x);
        matmul(&b.x, d, w("ffn_gate")?, ffn, &mut b.gate);
        matmul(&b.x, d, w("ffn_up")?, ffn, &mut b.up);
        let (gate, up) = (&b.gate, &b.up);
        rows(par, &mut b.act, ffn, |p, row| geglu(&gate[p * ffn..(p + 1) * ffn], &up[p * ffn..(p + 1) * ffn], row));
        matmul(&b.act, ffn, w("ffn_down")?, d, &mut b.out);
        add_normed(par, hidden, &b.out, w("post_ffw_norm")?, eps, d);
        Ok(())
    }
}

/// Query rows per attention block: bounds the scores to ROW_BLOCK x t.
const ROW_BLOCK: usize = 256;

/// Activations of one forward, reused by every layer.
struct Buffers {
    x: Vec<f32>,
    q: Vec<f32>,
    k: Vec<f32>,
    v: Vec<f32>,
    ctx: Vec<f32>,
    scores: Vec<f32>,
    out: Vec<f32>,
    gate: Vec<f32>,
    up: Vec<f32>,
    act: Vec<f32>,
    rope: Vec<(f32, f32)>,
}

/// cos/sin of `rope_neox`'s angles for positions 0..max_len, by the same
/// expression, so the values are identical.
fn rope_table(cfg: &EmbedConfig, max_len: usize) -> Vec<(f32, f32)> {
    let hd = cfg.head_dim as usize;
    let mut table = Vec::with_capacity(max_len * hd / 2);
    for pos in 0..max_len {
        for i in 0..hd / 2 {
            let theta = (pos as f32) * cfg.rope_base.powf(-(2.0 * i as f32) / hd as f32);
            table.push((theta.cos(), theta.sin()));
        }
    }
    table
}

/// Runs `f` on each item, on all cores if `par`.
fn each<T: Send>(par: bool, items: Vec<T>, f: impl Fn(T) + Sync) {
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get()).min(items.len());
    if !par || threads <= 1 {
        return items.into_iter().for_each(f);
    }
    let queue = Mutex::new(items.into_iter());
    std::thread::scope(|s| {
        for _ in 0..threads {
            s.spawn(|| {
                loop {
                    // let-else drops the lock before `f` runs.
                    let Some(item) = queue.lock().unwrap_or_else(|e| e.into_inner()).next() else { break };
                    f(item);
                }
            });
        }
    });
}

/// `f(row index, row)` for each `width`-wide row of `out`, on all cores if `par`.
fn rows(par: bool, out: &mut [f32], width: usize, f: impl Fn(usize, &mut [f32]) + Sync) {
    const BLOCK: usize = 32;
    each(par, out.chunks_mut(BLOCK * width).enumerate().collect(), |(b, chunk)| {
        for (i, row) in chunk.chunks_mut(width).enumerate() {
            f(b * BLOCK + i, row);
        }
    });
}

fn norm_rows(par: bool, x: &[f32], w: &[f32], eps: f32, d: usize, out: &mut [f32]) {
    rows(par, out, d, |p, row| rmsnorm(&x[p * d..(p + 1) * d], w, eps, row));
}

/// `hidden += rmsnorm(y)`, row by row (the residual add).
fn add_normed(par: bool, hidden: &mut [f32], y: &[f32], w: &[f32], eps: f32, d: usize) {
    rows(par, hidden, d, |p, row| {
        let mut h = vec![0f32; d];
        rmsnorm(&y[p * d..(p + 1) * d], w, eps, &mut h);
        row.iter_mut().zip(h).for_each(|(r, h)| *r += h);
    });
}

fn l2_normalized(v: &[f32]) -> Vec<f32> {
    let norm = v.iter().map(|&x| (x as f64) * (x as f64)).sum::<f64>().sqrt() as f32;
    let inv = if norm > 0.0 { 1.0 / norm } else { 1.0 };
    v.iter().map(|x| x * inv).collect()
}

/// The engine's `rmsnorm` (`x / rms(x) * w`), summed in f32 lanes, not f64.
fn rmsnorm(x: &[f32], w: &[f32], eps: f32, out: &mut [f32]) {
    let mut acc = [0f32; 8];
    let chunks = x.chunks_exact(8);
    let tail: f32 = chunks.remainder().iter().map(|v| v * v).sum();
    for c in chunks {
        for (a, v) in acc.iter_mut().zip(c) {
            *a += v * v;
        }
    }
    let inv = 1.0 / ((acc.iter().sum::<f32>() + tail) / x.len() as f32 + eps).sqrt();
    for ((o, &v), &g) in out.iter_mut().zip(x).zip(w) {
        *o = v * inv * g;
    }
}

/// The engine's `softmax`, with vForce's vectorized exp.
fn softmax(x: &mut [f32]) {
    let max = x.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    x.iter_mut().for_each(|v| *v -= max);
    let n = x.len() as i32;
    // SAFETY: n is the length of `x` (a scores row, t <= i32::MAX by sgemm); in-place.
    unsafe { vvexpf(x.as_mut_ptr(), x.as_ptr(), &n) };
    let inv = 1.0 / x.iter().sum::<f32>();
    x.iter_mut().for_each(|v| *v *= inv);
}

/// `out = gelu(gate) * up`: the engine's `geglu_split` (ggml's tanh GELU),
/// with vForce's vectorized tanh.
fn geglu(gate: &[f32], up: &[f32], out: &mut [f32]) {
    assert!(gate.len() == out.len() && up.len() == out.len() && out.len() <= i32::MAX as usize);
    for (o, &g) in out.iter_mut().zip(gate) {
        *o = 0.797_884_6 * g * (1.0 + 0.044_715 * g * g);
    }
    let n = out.len() as i32;
    // SAFETY: n is the length of `out`; vForce allows in-place.
    unsafe { vvtanhf(out.as_mut_ptr(), out.as_ptr(), &n) };
    for ((o, &g), &u) in out.iter_mut().zip(gate).zip(up) {
        *o = 0.5 * g * (1.0 + *o) * u;
    }
}

/// `y[b, j] = Σ_i x[b, i] · W[j, i]`, with `wt` = W transposed (`[k, n]`).
fn matmul(x: &[f32], k: usize, wt: &[f32], n: usize, y: &mut [f32]) {
    sgemm(x.len() / k, n, k, 1.0, x, k, wt, n, false, y, n);
}

/// `[rows, cols]` -> `[cols, rows]`.
fn transposed(m: &[f32], rows: usize, cols: usize) -> Vec<f32> {
    let mut t = vec![0f32; m.len()];
    for (r, row) in m.chunks(cols).enumerate() {
        for (c, &x) in row.iter().enumerate() {
            t[c * rows + r] = x;
        }
    }
    t
}

#[link(name = "Accelerate", kind = "framework")]
unsafe extern "C" {
    fn vvtanhf(y: *mut f32, x: *const f32, n: *const i32);
    fn vvexpf(y: *mut f32, x: *const f32, n: *const i32);
    fn cblas_sgemm(
        order: i32,
        trans_a: i32,
        trans_b: i32,
        m: i32,
        n: i32,
        k: i32,
        alpha: f32,
        a: *const f32,
        lda: i32,
        b: *const f32,
        ldb: i32,
        beta: f32,
        c: *mut f32,
        ldc: i32,
    );
}

/// Row-major `C[m, n] = alpha · A[m, k] · op(B)`, where op(B) is `B[n, k]`
/// transposed if `b_t`, else `B[k, n]`. `ld*` are row strides.
#[allow(clippy::too_many_arguments)]
fn sgemm(
    m: usize,
    n: usize,
    k: usize,
    alpha: f32,
    a: &[f32],
    lda: usize,
    b: &[f32],
    ldb: usize,
    b_t: bool,
    c: &mut [f32],
    ldc: usize,
) {
    let (b_rows, b_cols) = if b_t { (n, k) } else { (k, n) };
    assert!(m > 0 && n > 0 && k > 0 && lda >= k && ldb >= b_cols && ldc >= n);
    assert!(a.len() >= (m - 1) * lda + k && b.len() >= (b_rows - 1) * ldb + b_cols && c.len() >= (m - 1) * ldc + n);
    assert!([m, n, k, lda, ldb, ldc].iter().all(|&v| v <= i32::MAX as usize));
    // SAFETY: the asserts keep every access inside the slices.
    unsafe {
        cblas_sgemm(
            101, // CblasRowMajor
            111, // CblasNoTrans
            if b_t { 112 } else { 111 }, // CblasTrans
            m as i32,
            n as i32,
            k as i32,
            alpha,
            a.as_ptr(),
            lda as i32,
            b.as_ptr(),
            ldb as i32,
            0.0,
            c.as_mut_ptr(),
            ldc as i32,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sgemm_matches_a_plain_loop() {
        // y = x · W^T with x [2, 3], W [4, 3]; then C = A · B with B [3, 4].
        let x = [1.0, 2.0, 3.0, -1.0, 0.5, 2.0];
        let w: Vec<f32> = (0..12).map(|i| i as f32 * 0.25 - 1.0).collect();
        let mut y = [0f32; 8];
        sgemm(2, 4, 3, 1.0, &x, 3, &w, 3, true, &mut y, 4);
        for bi in 0..2 {
            for j in 0..4 {
                let want: f32 = (0..3).map(|i| x[bi * 3 + i] * w[j * 3 + i]).sum();
                assert!((y[bi * 4 + j] - want).abs() < 1e-5);
            }
        }
        let mut c = [0f32; 8];
        matmul(&x, 3, &transposed(&w, 4, 3), 4, &mut c);
        assert_eq!(c, y);
    }

    #[test]
    fn geglu_matches_the_engine() {
        let gate: Vec<f32> = (0..1000).map(|i| (i as f32 - 500.0) * 0.013).collect();
        let up: Vec<f32> = (0..1000).map(|i| (i as f32 * 0.37).sin()).collect();
        let (mut ours, mut engine) = (vec![0f32; 1000], vec![0f32; 1000]);
        geglu(&gate, &up, &mut ours);
        rullama_engine::reference::ops::geglu_split(&gate, &up, &mut engine);
        assert!(ours.iter().zip(&engine).all(|(a, b)| (a - b).abs() <= 1e-6 * (1.0 + b.abs())));
    }

    #[test]
    fn norm_and_softmax_match_the_engine() {
        use rullama_engine::reference::ops;
        let x: Vec<f32> = (0..771).map(|i| (i as f32 * 0.61).sin() * 3.0).collect();
        let w: Vec<f32> = (0..771).map(|i| 1.0 + (i % 7) as f32 * 0.1).collect();
        let (mut ours, mut engine) = (vec![0f32; 771], vec![0f32; 771]);
        rmsnorm(&x, &w, 1e-6, &mut ours);
        ops::rmsnorm(&x, Some(&w), 1e-6, &mut engine);
        assert!(ours.iter().zip(&engine).all(|(a, b)| (a - b).abs() <= 1e-5 * (1.0 + b.abs())));
        let (mut ours, mut engine) = (x.clone(), x.clone());
        ours[5] = f32::NEG_INFINITY;
        engine[5] = f32::NEG_INFINITY;
        softmax(&mut ours);
        ops::softmax(&mut engine);
        assert_eq!(ours[5], 0.0);
        assert!(ours.iter().zip(&engine).all(|(a, b)| (a - b).abs() <= 1e-6));
    }

    #[test]
    fn rows_visits_every_row_once() {
        let mut out = vec![0f32; 100 * 3];
        rows(true, &mut out, 3, |p, row| row.fill(p as f32));
        assert!(out.chunks(3).enumerate().all(|(p, r)| r.iter().all(|&v| v == p as f32)));
    }
}
