"""Canonical audiovisual identities and observed technical metadata."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from fractions import Fraction
import re
from urllib.parse import urlsplit

from .contracts import ContractError, EvidenceRef, Visibility, opaque_id

MAX_MEDIA_INTEGER = 2**53 - 1


def positive(value, name, maximum=MAX_MEDIA_INTEGER):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ContractError(f"invalid {name}")


def optional_id(value, name):
    if value is not None:
        opaque_id(value, name)


def _text(value, name, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(char) < 32 for char in value):
        raise ContractError(f"invalid {name}")


def _fps(numerator, denominator):
    if (numerator is None) != (denominator is None):
        raise ContractError("incomplete rational fps")
    if numerator is not None:
        positive(numerator, "fps numerator", 10**9)
        positive(denominator, "fps denominator", 10**9)


class MediaState(StrEnum):
    ACTIVE = "active"
    DELETED = "deleted"


def _state(value):
    if not isinstance(value, MediaState):
        raise ContractError("invalid media state")


@dataclass(frozen=True, slots=True)
class PartialDate:
    value: str
    precision: str

    def __post_init__(self):
        suffix = {"year": "-01-01", "month": "-01", "day": ""}
        pattern = {"year": r"[0-9]{4}", "month": r"[0-9]{4}-[0-9]{2}", "day": r"[0-9]{4}-[0-9]{2}-[0-9]{2}"}
        if (not isinstance(self.precision, str) or self.precision not in pattern
                or not isinstance(self.value, str) or not re.fullmatch(pattern[self.precision], self.value)):
            raise ContractError("invalid date precision")
        try:
            date.fromisoformat(self.value + suffix[self.precision])
        except ValueError:
            raise ContractError("invalid media date") from None


@dataclass(frozen=True, slots=True)
class Attribution:
    subject_id: str
    role_id: str
    evidence: EvidenceRef

    def __post_init__(self):
        opaque_id(self.subject_id, "attributed entity")
        opaque_id(self.role_id, "attribution role")
        if not isinstance(self.evidence, EvidenceRef):
            raise ContractError("attribution requires an evidence reference")


@dataclass(frozen=True, slots=True)
class FieldEvidence:
    field: str
    evidence: EvidenceRef

    def __post_init__(self):
        if not isinstance(self.field, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", self.field):
            raise ContractError("invalid media field")
        if not isinstance(self.evidence, EvidenceRef):
            raise ContractError("media field requires an evidence reference")


def _annotations(value, allowed_fields):
    if (not isinstance(value, tuple) or len(value) > 64 or any(not isinstance(item, FieldEvidence)
            or item.field not in allowed_fields for item in value) or len(set(value)) != len(value)):
        raise ContractError("invalid field provenance")


def _credits(value):
    if (not isinstance(value, tuple) or len(value) > 128 or any(not isinstance(item, Attribution) for item in value)
            or len(set(value)) != len(value)):
        raise ContractError("invalid media attributions")


@dataclass(frozen=True, slots=True)
class VideoFormat:
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps_num: int | None = None
    fps_den: int | None = None
    frame_rate_mode: str | None = None
    pixel_format: str | None = None
    color_primaries: str | None = None
    color_transfer: str | None = None
    color_matrix: str | None = None
    color_range: str | None = None
    pixel_aspect_num: int | None = None
    pixel_aspect_den: int | None = None

    def __post_init__(self):
        for name in ("codec", "pixel_format", "color_primaries", "color_transfer", "color_matrix"):
            optional_id(getattr(self, name), name)
        if (self.width is None) != (self.height is None):
            raise ContractError("incomplete video resolution")
        if self.width is not None:
            positive(self.width, "width", 65536)
            positive(self.height, "height", 65536)
        if self.color_range not in (None, "limited", "full") or self.frame_rate_mode not in (None, "constant", "variable"):
            raise ContractError("invalid range or frame-rate mode")
        _fps(self.fps_num, self.fps_den)
        _fps(self.pixel_aspect_num, self.pixel_aspect_den)
        if self.frame_rate_mode == "constant" and self.fps_num is None:
            raise ContractError("constant frame rate requires an exact ratio")

    @property
    def fps(self):
        return Fraction(self.fps_num, self.fps_den) if self.fps_num is not None else None


@dataclass(frozen=True, slots=True)
class AudioFormat:
    codec: str | None = None
    sample_rate_hz: int | None = None
    channels: int | None = None
    layout: str | None = None
    language: str | None = None

    def __post_init__(self):
        for key in ("codec", "layout", "language"):
            optional_id(getattr(self, key), key)
        if self.sample_rate_hz is not None:
            positive(self.sample_rate_hz, "sample rate", 768000)
        if self.channels is not None:
            positive(self.channels, "audio channels", 128)
        known = {"mono": 1, "stereo": 2, "5.1": 6, "7.1": 8}
        if self.channels is not None and self.layout in known and self.channels != known[self.layout]:
            raise ContractError("audio layout conflicts with channel count")


@dataclass(frozen=True, slots=True)
class MediaFormat:
    container: str | None = None
    duration_ms: int | None = None
    video: VideoFormat | None = None
    audio: tuple[AudioFormat, ...] | None = None
    provenance: tuple[FieldEvidence, ...] = ()

    def __post_init__(self):
        optional_id(self.container, "media container")
        if self.duration_ms is not None:
            positive(self.duration_ms, "media duration")
        if self.video is not None and not isinstance(self.video, VideoFormat):
            raise ContractError("invalid video metadata")
        if self.audio is not None and (not isinstance(self.audio, tuple) or len(self.audio) > 32
                                       or any(not isinstance(item, AudioFormat) for item in self.audio)):
            raise ContractError("invalid audio metadata")
        _annotations(self.provenance, {name for name in ("container", "duration_ms", "video", "audio")
                                      if getattr(self, name) is not None})


@dataclass(frozen=True, slots=True)
class Work:
    work_id: str
    title: str
    creator_ids: tuple[str, ...]
    description: str | None = None
    credits: tuple[Attribution, ...] = ()
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.work_id, "work_id")
        _text(self.title, "work title", 250)
        if not isinstance(self.creator_ids, tuple) or len(self.creator_ids) > 128:
            raise ContractError("invalid work creators")
        if len({opaque_id(item, "creator_id") for item in self.creator_ids}) != len(self.creator_ids):
            raise ContractError("duplicate creators")
        if self.description is not None:
            _text(self.description, "work description", 4000)
        _credits(self.credits)
        _state(self.state)


@dataclass(frozen=True, slots=True)
class Performance:
    performance_id: str
    work_id: str
    event_id: str | None = None
    venue_id: str | None = None
    production_id: str | None = None
    performed_on: PartialDate | None = None
    credits: tuple[Attribution, ...] = ()
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.performance_id, "performance_id")
        opaque_id(self.work_id, "work_id")
        for key in ("event_id", "venue_id", "production_id"):
            optional_id(getattr(self, key), key)
        if self.performed_on is not None and not isinstance(self.performed_on, PartialDate):
            raise ContractError("invalid performance date")
        _credits(self.credits)
        _state(self.state)


@dataclass(frozen=True, slots=True)
class Recording:
    recording_id: str
    performance_id: str
    edition_id: str | None = None
    provider: str = "EXTERNAL"
    external_reference: str | None = None
    custody: bool = False
    duration_ms: int | None = None
    fps_num: int | None = None
    fps_den: int | None = None
    recorded_on: PartialDate | None = None
    format: MediaFormat | None = None
    credits: tuple[Attribution, ...] = ()
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.recording_id, "recording_id")
        opaque_id(self.performance_id, "performance_id")
        optional_id(self.edition_id, "legacy edition_id")
        if self.provider not in ("EXTERNAL", "OWNED", "ARCHIVE") or type(self.custody) is not bool:
            raise ContractError("invalid recording custody")
        if self.provider == "EXTERNAL" and self.custody:
            raise ContractError("external reference does not imply custody")
        if self.duration_ms is not None:
            positive(self.duration_ms, "recording duration")
        _fps(self.fps_num, self.fps_den)
        if self.external_reference is not None:
            _text(self.external_reference, "external reference", 512)
        if self.recorded_on is not None and not isinstance(self.recorded_on, PartialDate):
            raise ContractError("invalid recorded date")
        if self.format is not None:
            if not isinstance(self.format, MediaFormat):
                raise ContractError("invalid recording format")
            if (self.duration_ms is not None and self.format.duration_ms is not None
                    and self.duration_ms != self.format.duration_ms):
                raise ContractError("conflicting recording durations")
            if (self.fps_num is not None and self.format.video and self.format.video.fps is not None
                    and Fraction(self.fps_num, self.fps_den) != self.format.video.fps):
                raise ContractError("conflicting recording frame rates")
        _credits(self.credits)
        _state(self.state)

    @property
    def fps(self):
        if self.fps_num is not None:
            return Fraction(self.fps_num, self.fps_den)
        return self.format.video.fps if self.format and self.format.video else None

    @property
    def known_duration_ms(self):
        return self.duration_ms if self.duration_ms is not None else self.format.duration_ms if self.format else None


@dataclass(frozen=True, slots=True)
class Edition:
    edition_id: str
    recording_id: str
    title: str
    duration_ms: int | None = None
    edit_of: str | None = None
    published_on: PartialDate | None = None
    language: str | None = None
    grant_id: str | None = None
    description: str | None = None
    credits: tuple[Attribution, ...] = ()
    provenance: tuple[FieldEvidence, ...] = ()
    visibility: Visibility = Visibility.RESTRICTED
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.edition_id, "edition_id")
        opaque_id(self.recording_id, "recording_id")
        _text(self.title, "edition title", 250)
        if self.description is not None:
            _text(self.description, "edition description", 4000)
        for key in ("edit_of", "language", "grant_id"):
            optional_id(getattr(self, key), key)
        if self.duration_ms is not None:
            positive(self.duration_ms, "edition duration")
        if self.published_on is not None and not isinstance(self.published_on, PartialDate):
            raise ContractError("invalid edition publication date")
        if not isinstance(self.visibility, Visibility):
            raise ContractError("invalid edition visibility")
        _credits(self.credits)
        _annotations(self.provenance, {key for key in ("title", "description", "published_on", "language", "duration_ms", "grant_id")
                                      if getattr(self, key) is not None})
        _state(self.state)


class RenditionRole(StrEnum):
    PLAYBACK = "playback"
    PREVIEW = "preview"
    AUDIO = "audio"
    POSTER = "poster"
    CAPTIONS = "captions"
    TRANSCRIPT = "transcript"


@dataclass(frozen=True, slots=True)
class Rendition:
    rendition_id: str
    edition_id: str
    asset_id: str
    role: RenditionRole
    format: MediaFormat | None = None
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        for key in ("rendition_id", "edition_id", "asset_id"):
            opaque_id(getattr(self, key), key)
        if not isinstance(self.role, RenditionRole) or (self.format is not None and not isinstance(self.format, MediaFormat)):
            raise ContractError("invalid rendition metadata")
        if self.role is RenditionRole.AUDIO and self.format and self.format.video is not None:
            raise ContractError("audio rendition has a video stream")
        if self.role in (RenditionRole.POSTER, RenditionRole.CAPTIONS, RenditionRole.TRANSCRIPT) and self.format:
            if self.format.video and self.format.video.fps is not None or self.format.audio:
                raise ContractError("sidecar rendition has time-based media streams")
        _state(self.state)


@dataclass(frozen=True, slots=True)
class PlaybackReference:
    reference_id: str
    edition_id: str
    provider_id: str
    external_id: str
    evidence: EvidenceRef
    url: str | None = None
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        for key in ("reference_id", "edition_id", "provider_id", "external_id"):
            value = opaque_id(getattr(self,key), key)
            if "://" in value:
                raise ContractError("a playback ID must be opaque")
        if not isinstance(self.evidence, EvidenceRef):
            raise ContractError("playback reference requires evidence")
        if self.url is not None:
            _text(self.url, "playback reference URL", 512)
            try:
                url = urlsplit(self.url)
                valid = url.scheme == "https" and url.hostname and not (url.username or url.password or url.query or url.fragment)
            except ValueError:
                valid = False
            if not valid or any(char.isspace() or char == "\\" for char in self.url):
                raise ContractError("invalid public playback reference URL")
        _state(self.state)


@dataclass(frozen=True, slots=True)
class Segment:
    segment_id: str
    recording_id: str
    start_ms: int
    end_ms: int
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.segment_id, "segment_id")
        opaque_id(self.recording_id, "recording_id")
        if type(self.start_ms) is not int or type(self.end_ms) is not int or not 0 <= self.start_ms < self.end_ms <= MAX_MEDIA_INTEGER:
            raise ContractError("segment must be half-open positive interval")
        _state(self.state)


def by_id(items, key):
    indexed = {getattr(item,key):item for item in items}
    if len(indexed) != len(items):
        raise ContractError(f"duplicate {key}")
    return indexed


def validate_links(works: tuple[Work, ...], performances: tuple[Performance, ...],
                   recordings: tuple[Recording, ...], segments: tuple[Segment, ...]):
    """Preserve legacy catalogue validation for callers without edition manifests."""
    work_ids = by_id(works, "work_id")
    perf_ids = by_id(performances, "performance_id")
    rec_by_id = by_id(recordings, "recording_id")
    by_id(segments, "segment_id")
    if any(item.work_id not in work_ids for item in performances):
        raise ContractError("dangling work")
    if any(item.performance_id not in perf_ids for item in recordings):
        raise ContractError("dangling performance")
    for segment in segments:
        recording = rec_by_id.get(segment.recording_id)
        if recording is None:
            raise ContractError("dangling recording")
        duration = recording.known_duration_ms
        if duration is not None and segment.end_ms > duration:
            raise ContractError("segment outside recording")
