# Shared Evan audio

`Scripts/evan_shared_cache.py` stores complete WAV/receipt bundles in the private
Supabase `evan-shared-cache-v1` bucket, through a worker-authenticated Edge Function
of the same name in project `zliyxnvqnxmzgwltssjk`. The live gateway was deployed
on 2026-11-30. No mobile client receives its worker credential or service-role key.

Identity covers exact text, the full engine/voice profile and take. Inference
implementations must include model/adapter/speaker hashes, decoder version,
sampling and chunk settings in that profile. There is no account ID in a public
passage key: every authorized worker can reuse the same canonical recording.
Private prompts must not be added to the public catalog. This internal worker
API is not an end-user authentication boundary; private account routing belongs
in the authenticated app gateway before it invokes a worker.

Start `evan_server.py` with `--shared-catalog /private/public-passages.json`, a
deployment-owned JSON array of exact public passage texts. Configure
`EVAN_SHARED_CACHE_URL` and `EVAN_SHARED_CACHE_TOKEN` only in worker secrets.
Texts not in the catalog keep the existing local cache path. The native CPU
comparison harness also saves every completed benchmark take to shared storage.

Writes never upsert: one atomic object contains both audio and checksum receipt.
Concurrent writers read the canonical winner; a different streamed recording
cannot be falsely reported as having the winner's checksum. A failed upload
leaves a durable local pending copy. Startup and same-key lookup recover it
before generating again. Use a persistent volume for the worker's local cache
to preserve pending copies across container replacement. Shared committed objects
survive worker replacement without that volume.

All generated audio stays `unreviewed`. Caching is not model training or approval.
Improved voices use a new profile/key; existing recordings are not overwritten.
Production catalog promotion remains a separate review step. Global in-flight
generation deduplication is not implemented: simultaneous cold misses may both
generate, but they cannot overwrite the shared winner.

Validation: 15 local cache/streaming tests passed, including independent workers,
restart/recovery, private-text exclusion, corruption, version separation and
concurrent conflicting writes. Live Supabase write, independent-worker download,
duplicate upload, missing-object response and unauthorized rejection passed.
The existing 10.30-second Evan sample was downloaded by a fresh cache in 0.57 s;
this is one network measurement, not a latency SLA. See the JSON receipt.

The private bucket has no end-user Storage policies; access is through the
authenticated worker gateway. Supabase security advisors were checked: existing
unrelated function/auth advisories remain, and no policies were broadened.
The public production Bible-audio bucket and its published catalogs were untouched.

This backend work does not by itself enable dynamic Evan in an installed iPhone
build. The CPU engine still needs the production worker/API integration and
end-to-end phone validation.
