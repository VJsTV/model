# Local audiovisual candidate qualification

The comparison runner uses the timed audio and vision adapters and the existing
local Unix broker. Compare speech candidates on the same reviewed PCM windows
and vision candidates on the same fixed RGB frame positions. Each suite digest
pins the exact source, sample digests, references and case ordering. Changing a
caption, frame, time window or grant revision changes the suite digest.

## Running an approved comparison

Build a `Suite` from private `Case` records in
`evals.av_analysis.qualification`. Use the source and grants supplied by the
authorized timed-media intake. Each case needs a reviewed reference, a
performance domain, and either a `SpeechSample` with expected captions or a
`VisionSample` with an annotated frame. Keep scripted references and recordings
in the approved local evaluation store.

Supply the current timed-media `Access` policy and a `suite_allowed` callback
that verifies the exact suite digest against an independently reviewed
approval. Configure candidates with a `Router`, the approved `ModelPin`, and
the `performance_analysis` purpose. The route must match the pinned manifest
and the manifest must name the same license review as the pin. The broker wire
currently accepts admitted public media. A private caption reference can still
be scored locally because the broker receives only the admitted sample.

Call `run_comparison(suite, candidates, access, suite_allowed=...)`. The runner
checks every input and reference before dispatch. It rechecks admission during
the comparison and discards results for a withdrawn model. Fixture runtimes
can measure only synthetic suites. Unavailable candidates receive a reason
and no quality score. A measurement is an evaluation receipt. Promotion still
requires independent review under the release process.

## Reading the report

Speech scores include word error rates and character error rates for Japanese
and Chinese, credited one-to-one time matches with a 250 ms tolerance, and
abstention counts. Window-aligned cues are reported separately from native
backend alignments. Silence and reviewed non-speech can skip dispatch by design.
Those cases measure the admission pipeline. They do not measure how a speech
model would respond if it received that audio.

Vision scores compare controlled observable tags and literal OCR, including
false visible text on abstract imagery. The runner reports broker failures,
wall time, cold load, first-token latency where available, and process and device
memory. Missing runtime counters stay null. Reported token throughput includes
the full broker request. Compare like-for-like suites and profiles. The
report stores case IDs and aggregate metrics without raw model responses,
captions, OCR strings, input bytes, local paths, or socket names.

```sh
PYTHONPATH=src python -m evals.av_analysis.qualification_fixture
VJSTV_TEST_MEDIA_RUNTIME=1 make check
make demo
make check-schemas
```

The reproducible fixture exercises two speech and two vision profiles against
the same input cases through real local sockets and synthetic broker workers.
It verifies that a constant-answer worker scores poorly on the alternate
language or image and that reports distinguish a gated case from a failed
request. The existing scene replay evaluates cuts, motion and chapter boundaries
separately. Runtime timings vary between runs.

Whisper turbo and Qwen3-VL can be measured when approved bundles and compatible
local routes are available. Parakeet TDT still requires a reviewed transducer
route. CLAP still requires a reviewed audio embedding or event adapter. These
candidates are explicitly unqualified in the fixture report.

[Report schema](../../evals/av_analysis/candidate-report.v1.schema.json) · [Local inference](../architecture/local-inference.md) · [Issue #13](https://github.com/VJsTV/model/issues/13)
