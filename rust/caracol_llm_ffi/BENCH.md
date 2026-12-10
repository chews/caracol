# Embedding speed (EmbeddingGemma 300M BF16), 2026-12-09

**Result: 0.26 → 18.0 vectors/s (69×) on the same busy Mac, and the vectors do not change.**
Every one of the 512 vectors has cosine 1.000000 against the engine's vectors
(largest distance 3.6e-12).

## Harness

`examples/embed_bench.rs` loads the dylib with dlopen and calls `cl_init`,
`cl_embed` and `cl_free_floats`, like the browser's caracol_llm utility process does.

- Input: the first 512 chunks of `~/caracol-history/chunks.jsonl` (mean 1,042
  chars), as `title: none | text: <chunk>` (memory_text.cc EmbedDocumentText).
- Batches: 8 texts per call (memory_limits.h kEmbedBatchTexts).
- Output: load time, vectors/s, ms per batch (p50/p95), whether the Metal driver
  is loaded, and peak RSS. It writes the vectors as raw f32 and, with `--ref`, the
  cosine of each vector against a reference file.

```
cargo build --release -j 4 --lib --example embed_bench
embed_bench --lib <libcaracol_llm.dylib> --out v.f32 [--ref baseline.f32] [--n 512] [--batch 8]
```

The reference is the **unchanged** library (run 1 below). Its vectors are in
`embed-bench/baseline.f32` (in the cargo target folder).

**Conditions:** Apple M4 (4P+6E), 16 GB, macOS 15.7.1. Other programs ran
during every measurement:

- a Caracol backfill (its LocalModel utility process ran the old embedder at the
  start), a second Caracol build, two Chrome instances and WindowServer;
- during baseline run 1 only, my builds and profiling runs.

So the baseline here is 0.26/s, not the 0.44/s of RESULTS.md. Each variant ran
twice. The slow variants ran on 128 texts (marked n=128); their cosine is against
the first 128 reference vectors.

## Where the time went (baseline, `sample` profile of the embed thread)

| Share | Cause |
|---|---|
| 66 % | attention on the CPU, one thread, scalar f32 loops (`layer_gpu`), O(t²·heads·256) per layer |
| 30 % | GPU waits: 7 matmul submits + readbacks per layer per text (170 per text) |
| rest | per-token RoPE `powf`/`sincos`, GeGLU `tanhf`, norm weights read again per layer |

GPU use was low because the GPU waited for the CPU most of the time.

## Variants (one change at a time)

Variant letters (temporary experiment flags in the step build; only the final
code is kept):

- **P**: all texts of a call in one forward (rows packed, no padding).
- **F**: fused GPU submits (q/k/v, gate/up), norm weights read once, RoPE table.
- **A**: attention through Accelerate sgemm.
- **T**: per-row work on all cores.
- **H**: GPU kernels with f16 tiles.
- **C**: matmuls on the CPU through Accelerate sgemm (f32 weights, no GPU).

| Variant | n | vec/s run 1 | vec/s run 2 | batch ms p50 / p95 | Load | min cosine | max / mean distance | Verdict |
|---|---|---|---|---|---|---|---|---|
| Baseline (engine `EmbeddingModel`, GPU) | 512 / 128 | **0.26** | 0.27 | 27,672 / 52,977 | 1.8 s | reference | reference | |
| (a) F16 copy for the embedding model | – | – | – | – | – | – | – | rejected without a run, see below |
| (b) P: pack texts into one forward | 128 | 0.41 | 0.41 | 15,432 / 28,818 | 1.3 s | 1.000000 | 2e-16 / 0 | bit-identical; keeps the CPU attention, so the gain is small |
| (c) PF: + per-call overhead (fused submits, cached norms, RoPE table) | 128 | 0.41 | 0.41 | 17,356 / 26,765 | 0.9 s | 1.000000 | 2e-16 / 0 | no gain: attention dominates |
| PFA: + attention as sgemm | 512 | 2.62 | 2.67 | 2,958 / 4,350 | 1.4 s | 1.000000 | 2.0e-12 / 8.3e-13 | **6.5×**: the main bottleneck |
| PFAT: + per-row work on all cores | 512 | 3.34 | 3.42 | 2,339 / 3,283 | 1.0 s | 1.000000 | 2.0e-12 / 8.3e-13 | now the GPU matmul limits |
| PFATH: + f16 GPU tiles | 512 | 3.47 | 3.46 | 2,283 / 3,138 | 2.1 s | 0.999999 | 6.8e-7 / 3.6e-8 | +1 %, changes values; rejected |
| PFACT: matmuls on CPU sgemm, no GPU | 512 | 10.99 | 10.07 | 690 / 987 | 0.1 s | 1.000000 | 2.0e-12 / 8.3e-13 | sgemm is 3× faster than the WGSL kernel here |
| **Final** (`src/embed.rs`) | 512 | **17.81** | **18.16** | 416 / 648 | 0.4 s | **1.000000** | 3.6e-12 / 8.7e-13 | kept |
| Final, rebuilt after the clippy cleanup (same math) | 512 | 17.78 | 18.53 | 427 / 639 | 0.3 s | 1.000000 | 3.6e-12 / 8.7e-13 | the shipped dylib |
| Final, 32 texts per call | 512 | 18.07 | – | 1,723 / 2,024 | | 1.000000 | 3.6e-12 / 8.7e-13 | no gain over 8 |
| Final, 1 text per call (query latency) | 64 | 10.65 | – | 84 / 166 | | 1.000000 | 1.9e-12 / 8.5e-13 | |

The final variant adds these changes to PFACT, measured on 64 texts during the
work (the long runs are in the table):

- texts run at the same time, one forward each; this replaced packing, about +35 %;
- one level of threads only: nested scopes started about 15k threads per batch;
- weights pre-transposed to `[k, n]` (NoTrans sgemm is 12–17 % faster in a microbenchmark);
- vForce `vvtanhf`/`vvexpf` and an f32-lane rmsnorm.

**(a) F16 copy: rejected by analysis, not run.** The engine's embedding path
sends every weight to `matmul_bf16_batched_chained`, a BF16-only kernel. The Q8_0
file gave NaN for the same reason (RESULTS.md). An F16 copy would be read as BF16
bytes. So BF16 is not a slow path here: it is the only path, and BF16 was not the
cause.

**(d) Sequence length / padding.** There is no padding: each text runs at its own
length (mean about 270 tokens with BOS/EOS). The 512-token sliding window and the
2,048-token context are never reached by 1,200-char chunks. Nothing to remove.
The final code computes attention scores in 256-row blocks, so a very long input
cannot allocate t×t.

**GPU vs CPU, threads.**

- The final variant does not use the GPU (the bench reports "metal driver: NOT
  loaded").
- Accelerate's sgemm runs on the CPU matrix unit at about 1.6–2.0 TFLOPS
  (microbenchmark). The engine's WGSL BF16 kernel reached about a third of that.
- Threads: `available_parallelism` (10), one level, across the texts of a call;
  for a single text, inside it.
- The floor is now sgemm: about 75 % of busy time.

**Memory.** Physical footprint is 457 MB (peak 557 MB; `vmmap`), and no GPU memory.
The weights are kept as f32, about 420 MB. RSS high-water (`ru_maxrss`) shows 700+
MB because it counts reusable malloc pages. Before: RSS 150 MB + GPU 0.25 GB.

## Code

- `src/embed.rs` (new):
  - the forward: same math as the engine's `reference/embed/gpu.rs`, built from
    the engine's public parts (GgufReader, SpmTokenizer, EmbedConfig, Weights);
  - Accelerate (system framework, no new crate);
  - 4 unit tests: sgemm, rows, geglu and rmsnorm/softmax against the engine's ops.
- `src/workers.rs`: the embed thread loads `Embedder` instead of the engine's
  `EmbeddingModel`, one call per job.
- `src/lib.rs`: `mod embed;`.
- `src/models.rs`: a comment.
- `examples/embed_bench.rs`: the harness.

The C ABI is unchanged, and so are the engine and the dependencies.
`cargo test --release`: 47 passed (43 before + 4 new).

## Next, if more speed is needed (not done)

1. Run part of each batch on the GPU at the same time as sgemm. This could give
   about +30 %, but it brings back 0.25 GB of GPU memory.
2. Fuse the q/k/v and gate/up weights into one sgemm each.
3. The Q8_0 file would now work (embed.rs dequantizes to f32). It is a smaller
   download, but its vectors are different.

The backfill now uses all CPU cores for about 0.4 s per batch. If the browser's
UI suffers, give the utility process a lower QoS.
