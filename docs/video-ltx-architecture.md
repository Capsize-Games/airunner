# Local LTX-2.3 Video Architecture (Daemon, API, MCP)

Status: `/api/v1/video` daemon routes, `VideoService` single-flight queue,
`airunner-mcp` thin-client video tools, `scripts/ltx_setup.sh`, and
`scripts/ltx_benchmark.py` are implemented. Real-weight end-to-end validation
is still gated on completing the FP8 clip decode (see §7 and
[docs/benchmarks/ltx23-720p.md](benchmarks/ltx23-720p.md)).

Reference hardware target: 16 GB NVIDIA Blackwell GPU (RTX 5080, `sm_120`),
32 GB system RAM, PyTorch 2.13.0+cu129, and ffmpeg 7.1+.

## 1. Decision summary

| Question | Decision | Why |
|---|---|---|
| Engine | Direct LTX pipeline in the daemon (`diffusers`), ComfyUI optional | Reproducible headless runs, existing daemon job/telemetry patterns, and no second server to supervise. ComfyUI remains optional (§6). |
| Checkpoint | Direct track: `Lightricks/LTX-2` 19B distilled **FP8** (diffusers layout). ComfyUI track: LTX-2.3 22B distilled FP8/NVFP4 single-file checkpoints | `Lightricks/LTX-2.3` ships 46 GB BF16 single-files (ComfyUI format, no FP8, no diffusers layout); the loadable FP8 diffusers set is `Lightricks/LTX-2` (`ltx-2-19b-distilled-fp8.safetensors` + `text_encoder/vae/audio_vae`). NVFP4's fast Blackwell path requires cu130; on cu129 it falls back ~2x slower, so it stays gated and never default. |
| Text encoder | Gemma 3 12B, FP4-mixed build, CPU-offloaded | Full BF16 Gemma (~25 GB) cannot co-reside with the transformer in 16 GB VRAM. FP4-mixed is ~8 GB and offloaded after encoding. |
| Runtime home | Existing `airunner-daemon` (`:8188`), `/api/v1/video` domain | One daemon, one auth model (loopback token / `AIRUNNER_API_KEY`), and one job/admission model mirroring `/api/v1/art`. |
| MCP | Extend `airunner-mcp` with video tools (thin HTTP client) | Same contract as image MCP: no weights and no GPU in the MCP process; the daemon performs inference. |
| Output | MP4 (H.264 + AAC) muxed by ffmpeg; frames stay on the daemon host except via the result endpoint | LTX generates audio and video jointly; muxing is a local ffmpeg step. |

Rejected: a standalone ComfyUI-only install (duplicates supervision, auth,
and benchmarking) and BF16 LTX checkpoints as the default (40 GB transformer
plus 25 GB encoder cannot fit in 16 GB without heavy offload; override the
model directory via `AIRUNNER_VIDEO_MODELS_DIR` if needed, §3).

## 2. Topology

```text
MCP host --stdio--> airunner-mcp --HTTP--> airunner-daemon :8188
                                              |  /api/v1/video/*
curl / scripts ----HTTP--> -------------------+
                                              v
                                   VideoService (1 active job)
                                              v
                                   LTX pipeline (transformer FP8,
                                   Gemma FP4 offloaded, video VAE,
                                   audio VAE) --> ffmpeg mux --> MP4
                                              v
                                   telemetry sampler (torch.cuda +
                                   psutil + nvidia-smi fallback)
```

Processes: two roles, the daemon (owns the GPU) and any number of stateless
MCP/HTTP clients. Video jobs run in a daemon worker thread so the HTTP layer
never blocks on diffusion.

## 3. Weights manifest (reproducible install)

Root: `$AIRUNNER_VIDEO_MODELS_DIR` (default
`~/.local/share/airunner/models/video`). The FP8 direct-track weights install
under `ltx-2.3-fp8/` and optional ComfyUI NVFP4 weights under `ltx-2.3-nvfp4/`.

Direct track (daemon default, `Lightricks/LTX-2` diffusers layout):

| Component | File / repo | Precision | Role |
|---|---|---|---|
| Transformer | `ltx-2-19b-distilled-fp8.safetensors` | FP8 E4M3 | Dual-stream audio+video DiT, 4–8 distilled steps |
| Text encoder | `text_encoder/` (Gemma 3 12B) + `tokenizer/` | BF16 (offload) | Prompt -> embeddings; offloaded after encode |
| Video VAE | `vae/` | BF16 | Latent -> frames |
| Audio VAE + vocoder | `audio_vae/`, `vocoder/` | BF16 | Latent -> waveform (joint with video) |
| Scheduler | `scheduler/` FlowMatch (distilled) | n/a | 8 steps default, CFG ~1.0 |

ComfyUI track (LTX-2.3 22B, single-file checkpoints):
`ltx-2.3-22b-distilled-1.1.safetensors` (46 GB BF16, reference only),
FP8/NVFP4 exports via comfy-quants (`protoLabsAI/LTX-2.3-22B-distilled-NVFP4`
ships one 22.8 GB mixed-precision file), and Gemma encoders from
`Comfy-Org/LTX-2` `split_files/text_encoders/gemma_3_12B_it_fp4_mixed.safetensors`.
Upscalers (`ltx-2.3-spatial-upscaler-x2-1.1`, ~1 GB) are optional and off
by default at native 720p.

Install: `scripts/ltx_setup.sh` (idempotent; downloads via
`huggingface_hub.snapshot_download` and writes SHA-256 digests to
`ltx-2.3-fp8/MANIFEST.sha256`). License: LTX-2 License (free for non-commercial use or organizations under $10M
revenue; commercial use above that requires a Lightricks license). The
script never vendors weights into git.

## 4. VRAM / RAM budget: 720p, 97 frames, 24 fps (validation target)

97 frames @ 24 fps ≈ 4.04 s. Latent frames = `(97-1)/8 + 1 = 13`
(LTX temporal compression 8x); spatial latent at 720p = 90x160
(16x VAE compression). Budget (FP8, sequential offload):

| Resident during... | VRAM |
|---|---|
| Text encoding (Gemma FP4, then offload) | ~8 GB peak, freed after |
| Denoising (FP8 transformer + latents) | ~11–13 GB |
| VAE decode (video + audio, tiled) | ~4–6 GB (transformer offloaded) |
| **Peak (design ceiling)** | **<= 15 GB of 16.3 GB** |

System RAM: offloaded tensors plus frame buffers <= ~20 GB of 31 GiB;
swap must stay untouched (the benchmark fails the run if swap-in occurs).
If peak exceeds budget, drop to 81 frames, enable VAE tiling, or use NVFP4
on a cu130 stack. Full BF16 checkpoints expect OOM at this target without
full sequential offload and are not the default.

Caveat: published NVFP4 tables list 24 GB minimum for some two-stage 720p
workflows. The 16 GB budget applies only to the single-stage distilled FP8
path with FP4 encoder and offload described here; §7 validation is the
arbiter, not this estimate.

## 5. Daemon, API, and MCP contracts

### Daemon

- `VideoService` is built lazily on the first video request; importing the
  API server never imports `torch` (same rule as the art VRAM route).
- Admission: **1 active video job**, pending queue <= `AIRUNNER_VIDEO_MAX_QUEUE`
  (default 4), otherwise HTTP `429`.
- Idle unload timeout is configured by `AIRUNNER_VIDEO_IDLE_UNLOAD_S`
  (default `300` s); outputs write to `AIRUNNER_VIDEO_OUTPUT_DIR`
  (default `~/.local/share/airunner/video-output`).
- Every job records wall time, peak VRAM (torch allocator + sampler max),
  peak RSS, and progress.

### HTTP API (`/api/v1/video`, mirrors `/api/v1/art`)

| Route | Behavior |
|---|---|
| `POST /generate` | Validate -> enqueue -> `202 {job_id, status}`. Body: `prompt`, optional `negative_prompt`, `input_image_path` (I2V), `width` (1280), `height` (720), `num_frames` (97), `fps` (24), `steps` (8), `seed`, `audio` (true), `checkpoint` (`fp8` or `nvfp4`). |
| `GET /status/{job_id}` | `queued\|running\|completed\|failed\|cancelled`, progress, and telemetry-so-far. |
| `GET /result/{job_id}` | MP4 bytes (`video/mp4`) when completed; `409` otherwise. |
| `DELETE /cancel/{job_id}` | Best-effort cancel. |
| `GET /models` | Installed checkpoints + VRAM estimate per checkpoint. |

Validation (fail before any GPU side effect, never clamped):
prompt 1–4000 chars; width/height multiples of 16, 256–1920;
`num_frames` ≡ 1 (mod 8), 9–241; fps 1–60; steps 1–32 (distilled);
seed 0–2^31-1. Errors: `422` schema, `429` queue full, `503` weights missing
(with the `scripts/ltx_setup.sh` command in the detail).

### MCP (`airunner-mcp` video tools, stdio thin client)

| Tool | Behavior |
|---|---|
| `generate_video` | Start a job, wait for completion, fetch the MP4, save to `$AIRUNNER_MCP_OUTPUT_DIR/video/<job_id>.mp4`, and return `{job_id, file, ...status}`. |
| `get_video_status` | Proxy of `GET /api/v1/video/status/{job_id}`. |
| `cancel_video` | Proxy of `DELETE /api/v1/video/cancel/{job_id}` (best-effort). |
| `list_video_models` | Proxy of `GET /api/v1/video/models`. |

The video MCP tools share the `MCPConfig` environment variables with image
MCP: `AIRUNNER_DAEMON_URL` (default `http://127.0.0.1:8188`),
`AIRUNNER_API_KEY`, `AIRUNNER_MCP_OUTPUT_DIR` (MP4s saved under `<output_dir>/video/`),
`AIRUNNER_MCP_GENERATION_TIMEOUT_S` (default `600`),
`AIRUNNER_MCP_POLL_INTERVAL_S` (default `2`), and
`AIRUNNER_MCP_REQUEST_TIMEOUT_S` (default `30`). Local validation in the MCP
process mirrors the daemon bounds so bad input fails before HTTP; the daemon
re-validates and remains the authority.

## 6. ComfyUI interchange (optional)

The daemon is the primary runtime; ComfyUI is an optional graph editor.
`scripts/ltx_setup.sh --comfyui` shallow-clones ComfyUI and
ComfyUI-LTXVideo into `~/.local/share/airunner/comfyui` and downloads the
NVFP4 checkpoints into `$AIRUNNER_VIDEO_MODELS_DIR/ltx-2.3-nvfp4/`. Run
ComfyUI on `:8189` to avoid the daemon's `:8188`. No exported ComfyUI
workflow JSON file ships in this repository yet; benchmarks (§7) run against
the daemon.

## 7. Validation & benchmark protocol

Target clip: **1280x720, 97 frames, 24 fps, distilled 8 steps,
audio on**, using the fixed prompt in `scripts/ltx_benchmark.py`.

```bash
scripts/ltx_setup.sh                 # weights + ltx-2.3-fp8/MANIFEST.sha256
.venv/bin/python scripts/ltx_benchmark.py --output docs/benchmarks/ltx23-720p.md
```

Recorded per run: generation wall time, peak VRAM, peak RSS, and output
probe (`ffprobe`: 720p, ~4.04 s, h264+aac). Three runs: cold (first load)
plus two warm runs; report median warm. A run counts only if the MP4 probes
correctly; a fast failure is a failure, not a sample. Results land in
`docs/benchmarks/` alongside their probe evidence.

## 8. Tuning guide

| Want | Change |
|---|---|
| Longer clip | `num_frames` 121/145/193 (≡ 1 mod 8) -> 5/6/8 s @ 24 fps; VRAM grows with latent frames |
| Other duration | `num_frames = round(seconds*fps/8)*8+1` |
| Resolution | 1024x576 (safe), 1280x720 (target), 1536x864 (tight; VAE tiling on); always multiples of 16 |
| I2V | Set `input_image_path`; first frame is encoded by the video VAE |
| Prompt | Single detailed prompt (subject, motion, camera, sound); distilled CFG ~1 so negative prompt has little effect |
| Speed | Distilled steps 4–8; NVFP4 requires a cu130 torch build |

## 9. Risks / open items

- NVFP4 fast path is blocked on cu129 (requires a cu130 torch build) and
  stays gated.
- The FP8 download requires ~20 GB of free disk space under
  `$AIRUNNER_VIDEO_MODELS_DIR`.
- When other GPU tenants share the device, stop them before benchmarking and
  record the starting `nvidia-smi` memory occupancy in the report.
