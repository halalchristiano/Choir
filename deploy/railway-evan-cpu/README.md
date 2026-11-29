# Railway CPU compatibility test

MLX officially supplies a Linux CPU backend (`mlx[cpu]`). Lack of a Railway GPU
is not proof that the saved Evan voice cannot run there. This isolated probe
measures actual synthesis before any production claim or extra host purchase.

It loads the pinned 8-bit base model, the existing rank-8 adapter on twelve
layers and saved speaker embedding, uses CPU explicitly, generates original
prose, validates non-silent PCM, and verifies a cached WAV hash. It does not
substitute a stock voice, consume KJV repair attempts or approve pronunciation.

Prepare an upload outside the public repository:

```
python3 deploy/railway-evan-cpu/prepare.py --voice-root /path/to/Choir-Voice-2026-10-24 --output /private/path/evan-cpu-probe
```

Create an isolated Railway service with 8 vCPU / 8 GiB maximum, Dockerfile at
`Dockerfile`, and restart policy NEVER. Upload only that private directory with
Railway CLI `up --path-as-root` and explicit project/environment/service IDs.
No public domain or production credentials are required. Model weights download
at build time; adapter and speaker are in the private uploaded image, not Git.
Do not publish the image. The process exits after two samples or a 30-minute
runtime deadline. Build time is additional. There are no automatic retries.

`first_pcm`, `completed_passage` and `probe_complete` JSON logs report the real
measurements. `probe_failed` reports incompatibility. The cache metric is a disk
lookup, not network or audible latency. CPU results are distinct from the Mac
GPU benchmark. Success here is not commercial readiness: HTTP streaming, phone
playback, concurrency, account authorization and cost still need validation.

Diagnostic switches (isolated probe only):

- `MLX_DISABLE_COMPILE=1` also bypasses the decoder compilation wrapper at load.
- `EVAN_CPU_EAGER=1` evaluates each quantized linear output to locate slow kernels.
- `EVAN_CPU_FLOAT32=1` converts floating parameters; packed integer weights stay intact.
- `EVAN_CPU_DENSE=1` reconstructs dense float32 linear matrices from the saved
  quantized weights, increasing memory consumption. Use with FLOAT32.

All switches are part of the cache identity. Kernel smoke tests and periodic
stack traces distinguish loading, numerical execution and actual PCM output.
A successful container deployment alone is not a successful synthesis test.

`EVAN_CPU_TORCH_CONV=1` uses pinned PyTorch 2.9.1 CPU convolutions for the
existing MLX decoder weights. Before loading Evan, grouped/dilated/strided and
transposed convolution examples must match MLX within atol=1e-5, rtol=1e-4.
This is an experimental inference-only bridge, not a new voice or approval of
audio quality. CPU installation uses the official PyTorch wheel index:
https://pytorch.org/get-started/previous-versions/

## Measured outcome — 2026-11-29

The actual saved adapter and speaker produced non-silent, hash-verified audio
on Railway Linux CPU. Compatibility is proven; fast commercial streaming is not.

| Configuration | First PCM | Generation | Audio duration | Generation/audio |
| --- | ---: | ---: | ---: | ---: |
| Float32, eager quantized linear | 48.13 s | 170.78 s | 2.32 s | 73.61 |
| Float32, dense linear | 39.17 s | 128.45 s | 2.24 s | 57.34 |
| Float32, PyTorch convolution | 20.21 s | 51.27 s | 2.08 s | 24.65 |
| Dense + PyTorch convolution, first text | 16.07 s | 47.85 s | 2.72 s | 17.59 |
| Dense + PyTorch convolution, second text | 15.26 s | 64.52 s | 3.84 s | 16.80 |

JSON receipts alongside this file contain profiles, hashes and deployment IDs.
Seeds derive from each profile, so these are diagnostic runs, not controlled
quality comparisons. Samples have not been auditioned or transcribed. Native
half-precision runs did not yield PCM during their observation window; precision
conversion and bypassing the compiled decoder wrapper were necessary for the
successful tests. PyTorch convolution layout checks passed before synthesis.

The isolated service had 8 vCPU / 8 GiB limits, restart NEVER and a 30-minute
process deadline. It has been stopped after the completed combined probe. No
production endpoint, app connection, Supabase change or TestFlight release was
made. Private weights were uploaded only to the private build context, never Git.

Cache reads measured about 0.00034 s locally inside the container; that is not
network playback latency. The benchmark cache is ephemeral, not a production
durable cache. Faster serving of previously generated passages is possible, but
first-time generation is still far below real time. Do not enable this probe as
the app's live service. A further CPU inference implementation/optimization needs
a new measured result before production wiring; more RAM or merely raising the
CPU quota is not evidence that latency will improve.
