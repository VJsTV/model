# Timed performance analysis

Use the isolated media worker to extract a bounded five-frame-per-second RGB
stream and mono PCM from a checksum-verified local asset. The caller supplies
an authorized recording clock origin and admits the exact extraction digests.
Sample times are positions on the resampling grid. They are approximate source
frame positions, with resolution bounded by the sample cadence. Missing audio
stays absent. A contradictory audio duration stops the extraction.

The histogram baseline compares color distributions. The adaptive detector adds
spatial pixel change and suppresses short brightness flashes that return to the
adjacent image. The report includes sampled brightness, mean RGB, palette
change and pixel motion measures. Pixel change measures image differences and
does not identify the moving object or the source of the motion.

Keep one bounded representative frame per selected sampled shot. The report
stores frame fingerprints and time references, together with explicit unsampled
gaps. Changes faster than the sampling rate can be missed. Chapters group
time-coded visual intervals for human review. The optional local broker
adapter can add controlled visual tags and draft OCR after approval of the
model manifest and source. These suggestions remain separate from observations
and do not add artists, equipment, intent or artistic interpretations.

## Reproduction

```sh
PYTHONPATH=src python -m evals.av_analysis.replay
VJSTV_TEST_MEDIA_RUNTIME=1 make check
make check-schemas
make demo
```

The six synthetic cases cover silent VJ work, projection mapping, digital art,
experimental installation, concert visuals and abstract loops. At a 100 ms
boundary tolerance, the histogram baseline recovered 2 of 5 marked cuts with
7 predictions (F1 0.3333). The adaptive detector recovered 5 of 5 with 5
predictions (F1 1.0000). This small, hand-authored comparison checks specific
failure modes. It does not estimate field performance. Caption timing and
Spanish and Japanese text matching use deterministic adapter outputs. Use
`score_cues` with reviewed references and authorized local model output when
candidate artifacts become available.

Whisper turbo, Parakeet TDT, Qwen3-VL 8B/2B and CLAP remain unqualified. Their
artifact and commercial-license reviews, suitable runtimes, and independent
performance recordings are pending. Parakeet and CLAP also need dedicated
transducer and audio event adapters. The fixture run performs no model acquisition.

[Scene report schema](../../src/vjstv/schemas/v1/timed-scenes-report.schema.json) · [Issue #29](https://github.com/VJsTV/model/issues/29) · [Model portfolio issue #13](https://github.com/VJsTV/model/issues/13)

## Measured composition and sample motion

The optional visual feature report keeps 64 RGB bins, edge density per
quadrant, two luminance symmetry measures and an observable pattern class.
Sparse optical flow finds unambiguous 4-by-4 block matches within two sample
pixels and reports support alongside median displacement. It excludes
sampled cuts, flashes and gaps. Flat or ambiguous matches yield no flow.
Coordinates refer to the downsampled frame. They do not measure camera or
object motion in physical units.

Confined extraction preserves the admitted aspect ratio at up to 32 pixels
per side. It uses the approved SDR profile and checks source bytes again before
releasing samples. Untimed or offset streams enter review for clock mapping.
An optional broker description uses a fixed shape and layout vocabulary
alongside draft OCR. Artist identity, software, projection method and genre
require separate evidence.

```sh
PYTHONPATH=src:tests python3.12 -m evals.av_analysis.features --samples 3 --isolated-fixture
```

This runs seven known visual structures and translates two sample textures by
known pixel offsets. The scenario names describe the synthetic test setup.
Throughput and supervisor RSS describe the local harness. The isolated run
additionally measures FFmpeg, probe, and analysis wall time on a generated
clip. Neural model quality and native decoder RSS are outside these results.
[Feature report schema](../../src/vjstv/schemas/v1/timed-visual-features.schema.json)
