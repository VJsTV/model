# Measured media metadata

The probe normalizer reads bounded FFprobe JSON and produces a versioned observation
bound to the hashed object and the approved probe binary. It keeps coded and rotated
display dimensions, exact frame rate fractions, sample aspect, timebase, duration,
color, audio layout, audio sample rate, and caption stream information. Absent audio
is an empty track set. Unknown scalar measurements stay null.

A mismatch between FFprobe's average and nominal rates calls for review. Equal rates
alone cannot confirm that every frame has a constant interval. Rotation comes from
display side data. Device tags, paths, filenames, and location metadata stay outside
the observation. Raw tool reports should remain in private job storage and are not
needed once normalization succeeds.

`reconcile` compares a reviewed catalogue declaration with the probe result without
modifying either record. Conflicts preserve both values and identify the reason.
Duration comparisons use an 80 ms default tolerance, with callers able to select a
bounded tolerance of up to 250 ms.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_offline_media_probe.py -v
```

[Observation schema](../../src/vjstv/schemas/v1/media-probe-observation.schema.json) · [Issue #27](https://github.com/VJsTV/model/issues/27)
