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
