"""Local audio broker adapter and reproducible image/video descriptor baseline."""

from base64 import b64encode
from io import BytesIO
from statistics import fmean
from struct import iter_unpack, pack
import wave

from ..contracts import ContractError
from ..inference.client import Router
from ..media_assets import canonical_digest
from ..scenes import _features
from ..timed_media import PURPOSE
from . import Modality, Space, Vector

AUDIO_PREPROCESSING = canonical_digest({"from_hz": 16000, "to_hz": 48000, "algorithm": "linear-pcm16-v1"})
VISUAL_PREPROCESSING = canonical_digest({"algorithm": "rgb64-mean-motion-v1", "frame_order": "recording"})


def _wav_48khz(pcm):
    values = tuple(value for value, in iter_unpack("<h", pcm.samples))
    following = (*values[1:], values[-1])
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        frames = tuple(round(((3 - tick) * value + tick * next_value) / 3)
                       for value, next_value in zip(values, following, strict=True)
                       for tick in range(3))
        stream.writeframes(pack(f"<{len(frames)}h", *frames))
    return output.getvalue()


class BrokerAudioEncoder:
    """Encode an admitted public excerpt through an approved local CLAP route."""

    public_only = True

    def __init__(self, router: Router, space: Space):
        if (not isinstance(router, Router) or not isinstance(space, Space)
                or space.modalities != (Modality.AUDIO,) or space.preprocessing_sha256 != AUDIO_PREPROCESSING):
            raise ContractError("audio encoder requires the pinned local PCM recipe and audio-only space")
        self.router, self.space = router, space

    def embed(self, sample, *, cancelled):
        if sample.modality is not Modality.AUDIO or not 1 <= sample.payload.duration_ms <= 2000:
            raise ContractError("local broker audio excerpts are limited to two seconds")
        if cancelled():
            raise InterruptedError("embedding cancelled")
        response = self.router.infer({
            "schema_version": "2", "op": "infer", "classification": "PUBLIC",
            "model_digest": self.space.pin.broker_digest, "trace_id": sample.digest,
            "capability": "audio_embedding", "purpose": PURPOSE,
            "prompt": "Encode the admitted audio excerpt.", "output_schema": None, "functions": {},
            "media": {"mime": "audio/wav", "data": b64encode(_wav_48khz(sample.payload)).decode("ascii")},
            "timeout_ms": 10000, "output_tokens": 1,
        }, cancelled=cancelled)
        if response.get("status") != "completed" or response.get("model_digest") != self.space.pin.broker_digest:
            return None
        return Vector.unit(self.space, Modality.AUDIO, response["output"])


class VisualDescriptor:
    """A measured image/video baseline that occupies its own versioned cosine space."""

    def __init__(self, space: Space):
        if (not isinstance(space, Space) or space.dimensions != 65
                or space.preprocessing_sha256 != VISUAL_PREPROCESSING
                or not set(space.modalities) <= {Modality.IMAGE, Modality.VIDEO}):
            raise ContractError("visual descriptor requires its exact versioned feature space")
        self.space = space

    def embed(self, sample, *, cancelled):
        if sample.modality not in self.space.modalities:
            raise ContractError("visual descriptor requires an image or ordered video frames")
        frames = (sample.payload,) if sample.modality is Modality.IMAGE else sample.payload
        histograms = []
        previous = None
        changes = []
        for frame in frames:
            if cancelled():
                raise InterruptedError("embedding cancelled")
            _, _, histogram = _features(frame)
            histograms.append(histogram)
            if previous is not None:
                changes.append(sum(abs(a - b) for a, b in zip(previous, histogram, strict=True)) / 2)
            previous = histogram
        palette = tuple(fmean(values) for values in zip(*histograms, strict=True))
        return Vector.unit(self.space, sample.modality, (*palette, fmean(changes) / 4 if changes else 0))
