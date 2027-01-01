# Offline audiovisual qualification status

The processing, timed analysis and retrieval stacks were reviewed in feature
branches before these integration PRs. The current rehearsals use original
synthesized pixels, silence and deterministic broker fixtures. Owner-reviewed
media, model weights, rights receipts and production credentials remain outside
the repository.

| Issues | Exercised on the offline stack | Remaining evidence |
| --- | --- | --- |
| #7, #18, #24, #25 | Exact media identity, private storage and restore contracts, source-bound quarantine, separate analysis and edit rights, revoked jobs and derivatives | Review real collection source bindings and backup custody before an authorized import |
| #26, #27 | Descriptor-only FFmpeg and FFprobe, scoped execution, SDR derivatives, raw-sample integrity, provenance and metadata reconciliation | Additional native/toolchain matrices and reviewed non-SDR, rotated or offset sources |
| #28 | Timed silence, transient and level-change detection, multilingual windowed speech fixtures and reviewed WebVTT | Authorized multilingual recordings and held-out speech evaluation on Whisper or another local adapter |
| #29 | Sample-based cuts, scene gaps, keyframes, motion support, visual pattern and composition observations, and controlled broker descriptions | Held-out live and recorded performance samples, visual model quality, and denser capture for fast changes |
| #30 | Pinned image/video descriptor spaces, optional local audio embedding route, rights-aware replacement, exact cosine and independent revocation across restore | Native CLAP and vision/video encoder qualification, cross-modal model review and larger index measurements |
| #23, #31, #40 | Reviewed timed retrieval, clip-matched seek offsets, optional catalogue context, exact production binding and fusion against judged time ranges | Merging the catalogue and inference dependencies and evaluating the result on independently approved collections |
| #12, #13, #15, #16 | Local socket contracts and deterministic candidate comparisons, processing wall time and supervisor memory | Approved weights and workstation hardware, independent model promotion, native process-tree and device memory, and production-scale throughput |

## Reproduce

```sh
VJSTV_TEST_MEDIA_RUNTIME=1 make check PYTHON=python3.12
make check-schemas
make demo PYTHON=python3.12
PYTHONPATH=src:tests python3.12 -m evals.av_analysis.features --samples 3 --isolated-fixture
PYTHONPATH=src python3.12 -m evals.av_analysis.replay
PYTHONPATH=src python3.12 -m evals.av_analysis.qualification_fixture
PYTHONPATH=src python3.12 -m evals.av_retrieval.replay
```

The feature benchmark reports accuracy on seven authored patterns and two
known translations. Scenario descriptions such as live VJing, generative art
and projection mapping describe the fixtures being exercised. They are outside
the predicted vocabulary. Supported claims describe pixels, sound and time
ranges. Artist, software, display hardware and production technique still
require an independently admitted source.

The retrieval benchmark uses a frozen synthetic index with explicit temporal
judgments. Its fixture vectors exercise relevance and rights behavior. Treat
reported scores and performance as local fixture measurements. Neural model
quality and production-scale measures require their own qualification receipts.
