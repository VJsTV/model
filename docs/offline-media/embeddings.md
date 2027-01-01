# Rights-aware clip embeddings

An embedding artifact binds an admitted text, RGB frame, sampled video, or PCM
input to the existing timed source and its exact extraction digest. Its space
pins the model manifest, preprocessing, dimension, supported modalities and L2
normalization. A shared text-image or text-video comparison requires one
explicitly approved shared space. Audio embeddings from a separate model remain
in their own space. The Python contract checks dimensional equality and unit
length beyond the JSON Schema structural checks.

Supply an `Encoder` implementation from an approved local runtime. The current
broker adapter accepts public text through the existing embedding capability.
Frame, video and audio adapters use the same typed protocol, exercised with
checksum-pinned synthetic vectors. The fixture encoder performs no model
inference and assigns no style or artist identity. Real model and preprocessing
qualification remains independent of the index.

Store one index and an independent revocation ledger in an owner-only
directory. Indexing requires current analysis and derivative approval, including
an exact source-to-input binding and reviewed model admission. Read authorization
and active tombstones filter the corpus before ranking. Revoking a grant,
asset, evidence revision, model or embedding space immediately blocks affected
matches. Keep the revocation ledger and authoritative rights state outside any
index rollback. `prune_revoked` removes affected rows from the active lookup.
SQLite files and any preexisting backups remain private and subject to retention
policy.

A full replacement compares the expected generation and installs the new model
spaces and records atomically. Failed replacements keep the old generation.
Exact cosine is the baseline. The optional sign-bucket budget is an evaluation
control. It narrows already admitted candidates before cosine scoring and
requires separate measured recall before adoption. Temporal fingerprint matches
report possible time offsets only. A matching run with at least three distinct
frames can support duplicate review and does not establish common authorship.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_timed_embeddings.py -v
make check-schemas
```

[Embedding artifact schema](../../src/vjstv/schemas/v1/embedding-artifact.schema.json) · [Issue #30](https://github.com/VJsTV/model/issues/30)
