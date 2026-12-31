"""Versioned contracts for local embeddings of admitted evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
from math import fsum, isfinite, sqrt
from typing import Protocol

from ..audio import PCM
from ..contracts import ContractError, EvidenceRef, opaque_id, require_version
from ..inference.client import Router
from ..media import MediaState, Segment
from ..media_assets import canonical_digest
from ..media_catalog import _wire, parse_record
from ..release_policy import require_digest
from ..rights import RightsAction, RightsUse
from ..scenes import Frame, batch_digest
from ..timed_media import Access, ModelPin, PURPOSE, Source, allowed, public_source


class Modality(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"


@dataclass(frozen=True, slots=True)
class Space:
    name: str
    pin: ModelPin
    preprocessing_sha256: str
    dimensions: int
    modalities: tuple[Modality, ...]
    normalization: str = "l2"

    def __post_init__(self):
        opaque_id(self.name, "embedding space")
        require_digest(self.preprocessing_sha256)
        if (
            not isinstance(self.pin, ModelPin)
            or type(self.dimensions) is not int
            or not 1 <= self.dimensions <= 4096
            or self.normalization != "l2"
            or not isinstance(self.modalities, tuple)
            or not 1 <= len(self.modalities) <= 4
            or any(not isinstance(item, Modality) for item in self.modalities)
            or len(set(self.modalities)) != len(self.modalities)
        ):
            raise ContractError("invalid embedding space")
        object.__setattr__(self, "modalities", tuple(sorted(self.modalities)))

    @property
    def fingerprint(self):
        return canonical_digest({"schema_version": "1", **_wire(asdict(self))})

    @classmethod
    def parse(cls, raw):
        return parse_record(
            cls,
            raw,
            pin=lambda body: parse_record(ModelPin, body, license_review=EvidenceRef.parse),
            modalities=lambda items: tuple(Modality(item) for item in items)
            if isinstance(items, list)
            else None,
        )


@dataclass(frozen=True, slots=True)
class Vector:
    space: Space
    modality: Modality
    values: tuple[float, ...]

    def __post_init__(self):
        if (
            not isinstance(self.space, Space)
            or not isinstance(self.modality, Modality)
            or self.modality not in self.space.modalities
        ):
            raise ContractError("modality is unavailable in this embedding space")
        if (
            not isinstance(self.values, tuple)
            or len(self.values) != self.space.dimensions
            or any(type(value) not in (int, float) or not -1 <= value <= 1 for value in self.values)
            or abs(fsum(value * value for value in self.values) - 1) > 1e-8
        ):
            raise ContractError("expected a finite unit embedding vector")

    @classmethod
    def unit(cls, space, modality, values):
        if (
            not isinstance(space, Space)
            or not isinstance(values, (tuple, list))
            or len(values) != space.dimensions
        ):
            raise ContractError("unexpected embedding dimension")
        if any(
            type(value) not in (int, float) or not -1e12 <= value <= 1e12 or not isfinite(value)
            for value in values
        ):
            raise ContractError("nonfinite or unbounded embedding component")
        norm = sqrt(fsum(value * value for value in values))
        if not norm:
            raise ContractError("zero embedding")
        return cls(space, modality, tuple(value / norm for value in values))

    def cosine(self, other: Vector):
        if not isinstance(other, Vector) or other.space != self.space:
            raise ContractError("cannot compare different embedding spaces")
        return max(
            -1.0,
            min(
                1.0,
                fsum(left * right for left, right in zip(self.values, other.values, strict=True)),
            ),
        )

    @classmethod
    def parse(cls, raw):
        return parse_record(
            cls,
            raw,
            space=Space.parse,
            modality=Modality,
            values=lambda items: tuple(items) if isinstance(items, list) else None,
        )


@dataclass(frozen=True, slots=True)
class Input:
    modality: Modality
    payload: str | Frame | tuple[Frame, ...] | PCM

    def __post_init__(self):
        if not isinstance(self.modality, Modality):
            raise ContractError("unsupported embedding modality")
        expected = {
            Modality.TEXT: str,
            Modality.IMAGE: Frame,
            Modality.VIDEO: tuple,
            Modality.AUDIO: PCM,
        }
        if not isinstance(self.payload, expected[self.modality]):
            raise ContractError("payload does not match embedding modality")
        if self.modality is Modality.TEXT and (
            not self.payload.strip()
            or len(self.payload) > 4096
            or "\0" in self.payload
            or any(0xD800 <= ord(char) <= 0xDFFF for char in self.payload)
        ):
            raise ContractError("invalid embedding text")
        if self.modality is Modality.AUDIO and self.payload.duration_ms > 60_000:
            raise ContractError("audio embedding exceeds the input budget")
        if self.modality is Modality.VIDEO:
            frames = self.payload
            if (
                not 1 <= len(frames) <= 128
                or not all(isinstance(frame, Frame) for frame in frames)
                or any(left.at_ms >= right.at_ms for left, right in zip(frames, frames[1:]))
                or len({(frame.width, frame.height) for frame in frames}) != 1
            ):
                raise ContractError("invalid bounded video sample")

    @property
    def digest(self):
        if self.modality is Modality.TEXT:
            return sha256(self.payload.encode()).hexdigest()
        if self.modality is Modality.AUDIO:
            return self.payload.digest
        if self.modality is Modality.IMAGE:
            return batch_digest((self.payload,))
        return batch_digest(self.payload)

    def bind(self, source: Source):
        if self.modality is Modality.IMAGE and self.payload.at_ms >= source.duration_ms:
            raise ContractError("image lies outside the cited interval")
        if self.modality is Modality.VIDEO and self.payload[-1].at_ms >= source.duration_ms:
            raise ContractError("video lies outside the cited interval")
        if self.modality is Modality.AUDIO and self.payload.duration_ms != source.duration_ms:
            raise ContractError("audio length differs from cited interval")


class Encoder(Protocol):
    space: Space

    def embed(self, sample: Input, *, cancelled) -> Vector | None: ...


class FixtureEncoder:
    """Replay frozen vectors for approved input checksums."""

    def __init__(self, space: Space, vectors):
        self.space = space
        self.vectors = {key: tuple(value) for key, value in vectors.items()}

    def embed(self, sample, *, cancelled):
        if cancelled():
            raise InterruptedError("embedding cancelled")
        raw = self.vectors.get((sample.modality, sample.digest))
        return Vector.unit(self.space, sample.modality, raw) if raw is not None else None


class BrokerTextEncoder:
    """Use the existing public-only text embedding capability over a local socket."""

    public_only = True

    def __init__(self, router: Router, space: Space):
        if not isinstance(router, Router) or Modality.TEXT not in space.modalities:
            raise ContractError("text encoder requires an approved local text route")
        self.router, self.space = router, space

    def embed(self, sample, *, cancelled):
        if sample.modality is not Modality.TEXT:
            raise ContractError("current local broker supports text embedding inputs")
        result = self.router.infer(
            {
                "schema_version": "2",
                "op": "infer",
                "classification": "PUBLIC",
                "model_digest": self.space.pin.broker_digest,
                "trace_id": sample.digest,
                "capability": "embedding",
                "purpose": PURPOSE,
                "prompt": sample.payload,
                "media": None,
                "output_schema": None,
                "functions": {},
                "timeout_ms": 10000,
                "output_tokens": 1,
            },
            cancelled=cancelled,
        )
        if result.get("status") != "completed":
            return None
        return Vector.unit(self.space, Modality.TEXT, result["output"])


@dataclass(frozen=True, slots=True)
class Artifact:
    source: Source
    input_sha256: str
    vector: Vector

    def __post_init__(self):
        require_digest(self.input_sha256)
        if not isinstance(self.source, Source) or not isinstance(self.vector, Vector):
            raise ContractError("embedding artifact requires source and vector")

    @property
    def id(self):
        return canonical_digest(
            (
                self.source.wire(),
                self.input_sha256,
                self.vector.space.fingerprint,
                self.vector.modality,
            )
        )

    def to_wire(self):
        return {
            "schema_version": "1",
            "source": self.source.wire(),
            "input_sha256": self.input_sha256,
            "vector": _wire(asdict(self.vector)),
        }

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise ContractError("invalid embedding artifact fields")
        require_version(raw.get("schema_version"))
        return parse_record(
            cls,
            {key: value for key, value in raw.items() if key != "schema_version"},
            source=parse_source,
            vector=Vector.parse,
        )


def parse_source(raw):
    return parse_record(
        Source,
        raw,
        segment=lambda item: parse_record(Segment, item, state=MediaState),
        extraction=EvidenceRef.parse,
        rights=RightsUse.parse,
    )


def encode(
    source: Source, sample: Input, encoder: Encoder, access: Access, *, cancelled=lambda: False
):
    sample.bind(source)
    digest = sample.digest

    def check():
        if cancelled():
            raise InterruptedError("embedding cancelled")
        access.require(source, digest, RightsAction.EDIT)
        access.require_model(encoder.space.pin, source)

    check()
    if getattr(encoder, "public_only", False) and not public_source(source):
        raise PermissionError("restricted content cannot use the public broker route")
    vector = encoder.embed(sample, cancelled=cancelled)
    check()
    if vector is None:
        return None
    if (
        not isinstance(vector, Vector)
        or vector.space != encoder.space
        or vector.modality is not sample.modality
    ):
        raise ContractError("encoder response does not match the admitted embedding space")
    return Artifact(source, digest, vector)


def encode_public_query(
    text: str, encoder: BrokerTextEncoder, admitted, *, cancelled=lambda: False
):
    """The owner authorizes the exact text payload and model for public local inference."""
    if not isinstance(encoder, BrokerTextEncoder):
        raise ContractError("public query requires a local text encoder")
    sample = Input(Modality.TEXT, text)
    if not allowed(admitted, sample.digest, encoder.space.pin):
        raise PermissionError("query is outside current embedding admission")
    result = encoder.embed(sample, cancelled=cancelled)
    if cancelled():
        raise InterruptedError("query embedding cancelled")
    if not allowed(admitted, sample.digest, encoder.space.pin):
        raise PermissionError("query embedding approval changed")
    return result
