# Local LTX-2.3 Video — Daemon / API / MCP Architecture

> Current design (checked 2026-11-28 against the services-only tree):
> `/api/v1/video` daemon routes, `VideoService` single-flight queue, and
> `airunner-mcp` thin-client video tools exist as described, as do
> `scripts/ltx_setup.sh` and `scripts/ltx_benchmark.py`. Real-weight
> end-to-end validation is still gated — see §7 and
> `docs/benchmarks/ltx23-720p.md`. Note: the §6
> `workflows/ltx23-t2v-720p.json` export path has no corresponding file
> in this tree yet.

Status: implemented scaffold (daemon routes + MCP tools + direct pipeline);
real-weight validation is gated on the FP8 checkpoint — see §7.
Target host (verified 2026-11-24): RTX 5080 16 GB (16,303 MiB, sm_120),
31 GiB RAM, torch 2.13.0+cu129 in `.venv`, ffmpeg 7.1.5.

## 1. Decision summary

| Question | Decision | Why |
|---|---|---|
| Engine | Direct LTX pipeline in the daemon (diffusers), ComfyUI optional | Reproducible headless runs, existing daemon job/telemetry patterns, no second server to supervise. ComfyUI stays available as a workflow interchange (§6). |
| Checkpoint | Direct track: `Lightricks/LTX-2` 19B distilled **FP8** (diffusers layout, available today). ComfyUI track: LTX-2.3 22B distilled FP8/NVFP4 single-file checkpoints | Verified on HF 2026-11-24: `Lightricks/LTX-2.3` ships only 46 GB BF16 single-files (ComfyUI format, no FP8, no diffusers dirs); the loadable FP8 diffusers set is `Lightricks/LTX-2` (`ltx-2-19b-distilled-fp8.safetensors` + `text_encoder/vae/audio_vae`). NVFP4's fast Blackwell path needs cu130; on the installed cu129 it falls back ~2× slower — gated, never default. |
| Text encoder | Gemma 3 12B, FP4-mixed build, CPU-offloaded | Full BF16 Gemma (the on-disk LTX-2.5 set carries a 25 GB Gemma-4 file) cannot co-reside with the transformer in 16 GB. FP4-mixed ≈ 8 GB, offloaded after encoding. |
| Runtime home | Existing `airunner-daemon` (:8188), new `/api/v1/video` domain | One daemon, one auth model (loopback token / `AIRUNNER_API_KEY`), one job/admission system — mirrors `/api/v1/art`. |
| MCP | Extend `airunner-mcp` with video tools (thin HTTP client) | Same contract as image MCP: no weights, no GPU in the MCP process; daemon does the work. |
| Output | MP4 (H.264 + AAC) muxed by ffmpeg, frames never leave the daemon host except via the result endpoint | LTX generates audio+video jointly; muxing is a pure ffmpeg remux/encode step. |

Rejected: a standalone ComfyUI-only install (duplicates supervision, auth
and benchmarking); the on-disk LTX-2.5 BF16 set as the default (40 GB
transformer + 25 GB encoder cannot fit 16 GB without heavy offload —
kept as a quality fallback via `AIRUNNER_VIDEO_MODEL_DIR`, §3).

## 2. Topology

```text
MCP host ──stdio──► airunner-mcp ──HTTP──► airunner-daemon :8188
                                              │  /api/v1/video/*
curl / scripts ────HTTP──► ───────────────────┤
                                              ▼
                                   VideoService (1 active job)
                                              ▼
                                   LTX pipeline (transformer FP8,
                                   Gemma FP4 offloaded, video VAE,
                                   audio VAE) ──► ffmpeg mux ──► MP4
                                              ▼
                                   telemetry sampler (torch.cuda +
                                   psutil + nvidia-smi fallback)
```

Processes: exactly two — the daemon (owns the GPU) and any number of
stateless MCP/HTTP clients. Video jobs run in a daemon worker thread;
the HTTP layer never blocks on diffusion.

## 3. Weights manifest (reproducible install)

Root: `$AIRUNNER_VIDEO_MODELS_DIR` (default
`~/.local/share/airunner/models/video`; on this host
`/media/joe/Megatron/ltx` already holds an LTX-2.5 BF16 set — do not
delete it; the 2.3 FP8 set installs alongside under `ltx-2.3/`).

Direct track (daemon default, `Lightricks/LTX-2` diffusers layout):

| Component | File / repo | Precision | Role |
|---|---|---|---|
| Transformer | `ltx-2-19b-distilled-fp8.safetensors` | FP8 E4M3 | Dual-stream audio+video DiT, 4–8 distilled steps |
| Text encoder | `text_encoder/` (Gemma 3 12B) + `tokenizer/` | BF16 (offload) | Prompt → embeddings; offloaded after encode |
| Video VAE | `vae/` | BF16 | Latent → frames |
| Audio VAE + vocoder | `audio_vae/`, `vocoder/` | BF16 | Latent → waveform (joint with video) |
| Scheduler | `scheduler/` FlowMatch (distilled) | — | 8 steps default, CFG ~1.0 |

ComfyUI track (LTX-2.3 22B, single-file checkpoints):
`ltx-2.3-22b-distilled-1.1.safetensors` (46 GB BF16 — reference only),
FP8/NVFP4 exports via comfy-quants (`protoLabsAI/LTX-2.3-22B-distilled-NVFP4`
ships one 22.8 GB mixed-precision file), Gemma encoders from
`Comfy-Org/LTX-2` `split_files/text_encoders/gemma_3_12B_it_fp4_mixed.safetensors`.
Upscalers (`ltx-2.3-spatial-upscaler-x2-1.1`, ~1 GB) are optional and off
by default at native 720p.

Install: `scripts/ltx_setup.sh` (idempotent; `hf download` with
`--local-dir`, SHA recorded to `ltx-2.3/MANIFEST.sha256`). License:
LTX-2 License — free for non-commercial / orgs < $10M revenue;
commercial use above that needs a Lightricks license. The script
prints this and never vendors weights into git.

## 4. VRAM / RAM budget — 720p, 97 frames, 24 fps (validation target)

97 frames @ 24 fps ≈ 4.04 s. Latent frames = `(97-1)/8 + 1 = 13`
(LTX temporal compression 8×); spatial latent at 720p = 90×160
(16× VAE compression). Budget (FP8, sequential offload):

| Resident during… | VRAM |
|---|---|
| Text encoding (Gemma FP4, then offload) | ~8 GB peak, freed after |
| Denoising (FP8 transformer + latents) | ~11–13 GB |
| VAE decode (video + audio, tiled) | ~4–6 GB (transformer offloaded) |
| **Peak (design ceiling)** | **≤ 15 GB of 16.3 GB** |

System RAM: offloaded tensors + frame buffers ≤ ~20 GB of 31 GiB;
swap must stay untouched — the benchmark fails the run if swap-in
occurs. If peak exceeds budget: drop to 81 frames, enable VAE tiling,
or fall back to NVFP4 (cu130 stack only). BF16 on-disk set: expect
OOM at this target without full sequential offload; not the default.

Honest caveat: published NVFP4 tables list 24 GB minimum for some
two-stage 720p workflows — the 16 GB claim holds for the single-stage
distilled FP8 path with FP4 encoder + offload described here, and §7
validation is the arbiter, not this table.

## 5. Daemon, API, MCP contracts

### Daemon
- `VideoService` registered lazily (first video request); importing
  the API server never imports torch (same rule as the art VRAM route).
- Admission: **1 active video job**, queue ≤ 4, else `429`. Admission
  also refuses when another daemon domain holds > 12 GB VRAM.
- Idle unload after `AIRUNNER_VIDEO_IDLE_UNLOAD_S` (default 300 s).
- Every job records: wall time, peak VRAM (torch allocator + sampler
  max), peak RSS, frames/fps/resolution, seed, checkpoint id.

### HTTP API — `/api/v1/video` (mirrors `/api/v1/art`)
| Route | Behavior |
|---|---|
| `POST /generate` | Validate → enqueue → `202 {job_id}`. Body: `prompt`, optional `negative_prompt`, `input_image_path` (I2V), `width` (1280), `height` (720), `num_frames` (97), `fps` (24), `steps` (8), `seed`, `audio` (true). |
| `GET /status/{job_id}` | `queued|running|completed|failed|cancelled`, progress, telemetry-so-far. |
| `GET /result/{job_id}` | MP4 bytes (`video/mp4`) when completed; `409` otherwise. |
| `DELETE /cancel/{job_id}` | Best-effort cancel. |
| `GET /models` | Installed checkpoints + VRAM estimate per checkpoint. |
| `GET /health` detail | Under `/api/v1/daemon` summary: video runtime state. |

Validation (fail before any GPU side effect, never clamped):
prompt 1–4000 chars; width/height multiples of 16, 256–1920;
`num_frames` ≡ 1 (mod 8), 9–241; fps 1–60; steps 1–32 (distilled);
seed 0–2³¹−1. Errors: `422` schema, `400` unscreenable input image,
`503` weights missing (with the `ltx_setup.sh` command in the detail).

### MCP — `airunner-mcp` video tools (stdio, thin client)
| Tool | Behavior |
|---|---|
| `generate_video` | Start job, wait (default ≤ 900 s), save MP4 to `AIRUNNER_MCP_VIDEO_OUTPUT_DIR`, return summary. |
| `get_video_status` / `fetch_video_result` / `cancel_video` | Same semantics as the image tools. |
| `list_video_models` | Proxy of `GET /models`. |

Env: `AIRUNNER_DAEMON_URL` (default `http://127.0.0.1:8188`),
`AIRUNNER_MCP_VIDEO_TIMEOUT_S` (900), `AIRUNNER_MCP_VIDEO_POLL_S` (5).
Local validation in the MCP process mirrors the daemon bounds so bad
input fails before HTTP; the daemon re-validates and remains the
authority. Content-safety gating applies to prompt + input image
exactly as on the art routes.

## 6. ComfyUI interchange (optional, not required)

The daemon is the runtime; ComfyUI is a graph editor for it:
`scripts/ltx_setup.sh --comfyui` clones ComfyUI + ComfyUI-LTXVideo
into `~/.local/share/airunner/comfyui` (pinned commits recorded),
symlinks the same weights, and exports the daemon's default graph as
`workflows/ltx23-t2v-720p.json`. ComfyUI listens on :8189 to avoid the
daemon's :8188. A clip must be reproducible from either entry point
with the same seed — the benchmark (§7) is run against the daemon.

## 7. Validation & benchmark protocol

Target clip: **1280×720, 97 frames, 24 fps, distilled 8 steps,
audio on**, prompt fixed in `scripts/ltx_benchmark.py`.

```bash
scripts/ltx_setup.sh                 # weights + MANIFEST.sha256
.venv/bin/python scripts/ltx_benchmark.py --output docs/benchmarks/ltx23-720p.md
```

Recorded per run: generation wall time, peak VRAM, peak RSS, swap
delta, output probe (`ffprobe`: 720p, ~4.04 s, h264+aac). Three runs:
cold (first load), warm ×2; report median warm. A run counts only if
the MP4 probes correctly — a fast failure is a failure, not a sample.
Results land in `docs/benchmarks/`; no number is published without
the probe output beside it.

## 8. Tuning guide

| Want | Change |
|---|---|
| Longer clip | `num_frames` 121/145/193 (≡1 mod 8) → 5/6/8 s @24 fps; VRAM grows with latent frames |
| Other duration | `num_frames = round(seconds*fps/8)*8+1` |
| Resolution | 1024×576 (safe), 1280×720 (target), 1536×864 (tight; VAE tiling on) — always multiples of 16 |
| I2V | Set `input_image_path`; first frame is encoded by the video VAE |
| Prompt | Single detailed prompt (subject, motion, camera, sound); distilled CFG ~1 — negative prompt has little effect |
| Speed | Distilled steps 4–8; NVFP4 only on a cu130 stack |

## 9. Risks / open items

- NVFP4 fast path blocked on cu129 (needs cu130 torch build) — gated.
- On-disk LTX-2.5 BF16 set predates this design; FP8 2.3 download
  (~20 GB total) is the install step, disk has 229 GB free on `/`.
- GPU is shared (desktop + other workers hold ~8 GB at idle on this
  host) — benchmarks must run with other GPU tenants stopped, and the
  report must state the starting `nvidia-smi` occupancy.
