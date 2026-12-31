# Timed audio analysis

Pass normalized mono PCM16 at 16 kHz and an evidence-backed segment from an
approved extractor. The authorization callback binds the extraction digest to
the current asset and edition. The waveform baseline measures silence,
transients and significant rises and drops in short windows. Its labels
describe signals and do not infer speech, crowd activity or musical identity.

A reviewed speech activity annotation delimits each recognition window. Silence
and uncertain language yield no captions. The broker adapter for #13 accepts
only admitted public audio and returns window-level alignment with a reviewed
language hint. A timestamped local adapter can provide finer alignment through
the same contract. The source and model admission callbacks are rechecked
after inference. Recognition requires TRANSCRIBE rights in addition to ANALYZE.

Caption cues use absolute recording milliseconds. Edition offsets are explicit
at WebVTT export. Cut cues and excessive reading speed require editorial review.
Corrections are digest-checked and provenance-linked. Editing and exports require
the current EDIT grant. Keep captions and extraction artifacts in private storage
unless separately cleared for publication.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_timed_audio.py -v
```
[Issue #28](https://github.com/VJsTV/model/issues/28)
