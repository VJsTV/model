# Offline FFmpeg worker

Run the media processor as a non-root Linux worker with an approved FFmpeg and
FFprobe (including the seekable `fd` protocol), glibc, and libseccomp. Pin the
SHA-256 of both ELF binaries and the compiled startup shim in trusted worker
configuration. Approve the installed shared libraries as part of the toolchain.
The main model runtime can submit work through the ingestion contract.

The launcher starts with inert standard descriptors and a bounded diagnostic pipe.
A small ELF startup shim installs a thread-wide, default-deny seccomp filter
before it signals readiness. Only then does the supervisor provide the read-only
input descriptor and empty derivative descriptor over a local socket pair. It disables
opening files, sockets, process execution, and separate child processes.
The launcher preserves a sanitized environment and sets CPU, address-space,
file-size and core-dump limits. The supervisor caps runtime and diagnostic output,
and kills the process group on cancellation or timeout. Missing isolation
confirmation fails the job. The toolchain needs a trusted system loader and
libraries. The CPU profile uses no hardware acceleration or network protocols.

The recipes use a fixed local demuxer and descriptor URL. ISO media external
track references are disabled. Sources with unsupported codecs, rotation, alpha,
unrecognized color, inconsistent rates, or multiple audio tracks require review.
Approved SDR BT.709 sources can produce a bounded H.264/AAC proxy, a preview of up
to five seconds, or an RGB PNG poster. The adaptive ladder plans independent
low and high SDR files with the same source timebase. It does not publish an
adaptive delivery playlist. The worker verifies codec, dimensions, color,
duration, and audio/video alignment with a fresh probe and performs a full
decode check. Incomplete results are truncated.

The [result schema](../../src/vjstv/schemas/v1/media-processing-result.schema.json)
keeps source and output checksums, normalized observations, recipe and tool pins.
Reproducibility is evaluated on the same approved build. Compiled shim binaries,
generated media, worker logs and outputs stay outside Git.

```sh
mkdir -p private/worker
cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared \
  -o private/worker/media-lockdown.so src/vjstv/processing/native_lockdown.c -ldl
VJSTV_TEST_MEDIA_RUNTIME=1 PYTHONPATH=src python -m unittest discover -s tests -p test_offline_media_worker.py -v
```

The optional integration suite generates test patterns and silence locally.
The orchestration uses Python and the existing libseccomp approach. The native
shim only attaches policy during tool initialization. A Rust implementation
has not been benchmarked. Measure a parser or orchestration bottleneck before
considering a rewrite. [Issue #26](https://github.com/VJsTV/model/issues/26)
