"""Versioned canonical catalogue and policy-gated provider reference lookup."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import MISSING, asdict, dataclass, field, fields
from graphlib import CycleError, TopologicalSorter
import json
from types import MappingProxyType

from .contracts import ContractError, EvidenceRef, Visibility, opaque_id, require_version
from .media import (Attribution, AudioFormat, Edition, FieldEvidence, MediaFormat, MediaState, PartialDate,
                    Performance, PlaybackReference, Recording, Rendition, RenditionRole, Segment, VideoFormat,
                    Work, by_id, validate_links)

MAX_RECORDS = 100_000
MAX_MANIFEST_BYTES = 32 * 1024**2
_MODELS = {"works":Work, "performances":Performance, "recordings":Recording, "editions":Edition,
           "renditions":Rendition, "segments":Segment, "playback_references":PlaybackReference}


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ContractError("duplicate catalogue field")
    return result


def _array(value):
    if not isinstance(value, list) or len(value) > MAX_RECORDS:
        raise ContractError("invalid catalogue array")
    return value


def parse_record(cls, raw, **parsers):
    """Use explicit nested converters while preserving optional dataclass defaults."""
    columns = fields(cls)
    names = {item.name for item in columns if item.init}
    required = {item.name for item in columns if item.init and item.default is MISSING and item.default_factory is MISSING}
    if not isinstance(raw, Mapping) or raw.keys() - names or not required <= raw.keys():
        raise ContractError("invalid media record fields")
    try:
        return cls(**{name: parsers[name](value) if value is not None and name in parsers else value
                      for name,value in raw.items()})
    except (TypeError, ValueError, RecursionError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("invalid media record value") from None


def _attributions(raw):
    return tuple(parse_record(Attribution, item, evidence=EvidenceRef.parse) for item in _array(raw))


def _provenance(raw):
    return tuple(parse_record(FieldEvidence, item, evidence=EvidenceRef.parse) for item in _array(raw))


def _format(raw):
    return parse_record(MediaFormat, raw, video=lambda item: parse_record(VideoFormat,item),
                        audio=lambda items: tuple(parse_record(AudioFormat,item) for item in _array(items)),
                        provenance=_provenance)


def _record(cls, raw):
    partial_date = lambda value: parse_record(PartialDate, value)
    return parse_record(cls, raw, state=MediaState, visibility=Visibility, role=RenditionRole,
                        creator_ids=lambda values: tuple(_array(values)), credits=_attributions,
                        format=_format, recorded_on=partial_date, performed_on=partial_date, published_on=partial_date,
                        provenance=_provenance, evidence=EvidenceRef.parse)


def _wire(value):
    if isinstance(value, dict):
        return {key:_wire(item) for key,item in value.items()}
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class Catalogue:
    works: tuple[Work, ...]
    performances: tuple[Performance, ...]
    recordings: tuple[Recording, ...]
    editions: tuple[Edition, ...] = ()
    renditions: tuple[Rendition, ...] = ()
    segments: tuple[Segment, ...] = ()
    playback_references: tuple[PlaybackReference, ...] = ()
    _live_editions: Mapping[str, Edition] = field(init=False, repr=False, compare=False)
    _playback: Mapping[tuple[str,str], PlaybackReference] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        total = 0
        for name, cls in _MODELS.items():
            values = getattr(self,name)
            if not isinstance(values, tuple) or len(values) > MAX_RECORDS or any(not isinstance(item,cls) for item in values):
                raise ContractError("invalid catalogue records")
            total += len(values)
        if total > MAX_RECORDS:
            raise ContractError("catalogue batch exceeds record budget")
        validate_links(self.works,self.performances,self.recordings,self.segments)
        editions = by_id(self.editions,"edition_id")
        recordings = by_id(self.recordings,"recording_id")
        performances = by_id(self.performances,"performance_id")
        works = by_id(self.works,"work_id")
        for item in self.recordings:
            if item.edition_id is not None and (item.edition_id not in editions or editions[item.edition_id].recording_id != item.recording_id):
                raise ContractError("legacy edition does not belong to recording")
        graph = TopologicalSorter()
        for edition in self.editions:
            if edition.recording_id not in recordings:
                raise ContractError("missing edition recording")
            if edition.edit_of is None:
                graph.add(edition.edition_id)
            elif edition.edit_of not in editions or editions[edition.edit_of].recording_id != edition.recording_id:
                raise ContractError("missing or incompatible edition parent")
            else:
                graph.add(edition.edition_id,edition.edit_of)
        live = {}
        try:
            for key in graph.static_order():
                edition = editions[key]
                recording = recordings[edition.recording_id]
                performance = performances[recording.performance_id]
                work = works[performance.work_id]
                if (all(row.state is MediaState.ACTIVE for row in (edition,recording,performance,work))
                        and (edition.edit_of is None or edition.edit_of in live)):
                    live[key] = edition
        except CycleError:
            raise ContractError("edition lineage cycle") from None
        by_id(self.renditions,"rendition_id")
        for rendition in self.renditions:
            edition = editions.get(rendition.edition_id)
            if edition is None:
                raise ContractError("missing rendition edition")
            duration = rendition.format.duration_ms if rendition.format else None
            if duration is not None and edition.duration_ms is not None:
                if rendition.role is RenditionRole.PLAYBACK and duration != edition.duration_ms:
                    raise ContractError("full rendition duration conflicts with edition")
                if rendition.role is RenditionRole.PREVIEW and duration > edition.duration_ms:
                    raise ContractError("preview exceeds edition duration")
        by_id(self.playback_references,"reference_id")
        playback = {}
        for reference in self.playback_references:
            key = reference.provider_id,reference.external_id
            if reference.edition_id not in editions or key in playback:
                raise ContractError("missing edition or duplicate provider reference")
            playback[key] = reference
        object.__setattr__(self,"_playback",MappingProxyType(playback))
        object.__setattr__(self,"_live_editions",MappingProxyType(live))

    def edition_active(self, edition_id: str) -> bool:
        return edition_id in self._live_editions

    def public_playback(self, provider_id: str, external_id: str, *,
                        allowed: Callable[[Edition,PlaybackReference],bool]) -> PlaybackReference | None:
        """Authorization belongs to the current grant and evidence policy supplied by the caller."""
        opaque_id(provider_id,"provider_id")
        opaque_id(external_id,"external_id")
        reference = self._playback.get((provider_id,external_id))
        if reference is None or reference.state is not MediaState.ACTIVE:
            return None
        edition = self._live_editions.get(reference.edition_id)
        if (edition is None or edition.visibility is not Visibility.PUBLIC or edition.grant_id is None
                or reference.evidence.classification is not Visibility.PUBLIC or not reference.evidence.reviewed):
            return None
        try:
            return reference if allowed(edition,reference) is True else None
        except Exception:
            return None

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, Mapping) or raw.keys() != _MODELS.keys() | {"schema_version"}:
            raise ContractError("invalid catalogue manifest fields")
        require_version(raw["schema_version"])
        sources = {key:_array(raw[key]) for key in _MODELS}
        if sum(map(len,sources.values())) > MAX_RECORDS:
            raise ContractError("catalogue batch exceeds record budget")
        return cls(**{key:tuple(_record(model,item) for item in sources[key]) for key,model in _MODELS.items()})

    @classmethod
    def parse_bytes(cls, payload):
        if type(payload) is not bytes or not 1 <= len(payload) <= MAX_MANIFEST_BYTES:
            raise ContractError("invalid catalogue manifest size")
        try:
            return cls.parse(json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs))
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            raise ContractError("invalid catalogue JSON") from None

    def to_wire(self):
        return {"schema_version":"1", **{key:[_wire(asdict(row)) for row in getattr(self,key)] for key in _MODELS}}


@dataclass(frozen=True, slots=True)
class WebsiteVideoClaims:
    """Review draft from authorized project fields. Artist labels stay unresolved."""

    project_title: str
    artist_label: str | None
    vimeo_id: str | None
    video_url: str | None
    evidence: EvidenceRef

    @classmethod
    def from_fields(cls, raw, evidence):
        names = {"name", "artist", "vimeo_id", "video_url"}
        if not isinstance(raw, Mapping) or raw.keys() - names or "name" not in raw or not isinstance(evidence,EvidenceRef):
            raise ContractError("invalid website claims")
        title = raw["name"]
        artist = raw.get("artist")
        vimeo = raw.get("vimeo_id")
        url = raw.get("video_url")
        if (not isinstance(title,str) or not title.strip() or len(title) > 250
                or (artist is not None and (not isinstance(artist,str) or not artist.strip() or len(artist) > 250))):
            raise ContractError("invalid website labels")
        optional_vimeo = str(vimeo) if type(vimeo) is int else vimeo
        if optional_vimeo is not None:
            if (not isinstance(optional_vimeo,str) or not 1 <= len(optional_vimeo) <= 24
                    or not optional_vimeo.isascii() or not optional_vimeo.isdecimal()):
                raise ContractError("invalid Vimeo identifier")
        if url is not None:
            # Reuse the canonical reference validator without creating catalogue or custody state.
            PlaybackReference("website-candidate","pending-edition","website",optional_vimeo or "unresolved",evidence,url)
        return cls(title,artist,optional_vimeo,url,evidence)

    def to_fields(self):
        return {"name":self.project_title,"artist":self.artist_label,"vimeo_id":self.vimeo_id,"video_url":self.video_url}
