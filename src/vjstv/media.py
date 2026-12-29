"""Canonical synthetic audiovisual entities with independent work and recording identities."""
from __future__ import annotations
from dataclasses import dataclass
from fractions import Fraction
from .contracts import ContractError, opaque_id

@dataclass(frozen=True, slots=True)
class Work:
    work_id: str
    title: str
    creator_ids: tuple[str,...]

    def __post_init__(self):
        opaque_id(self.work_id,"work_id")
        if not self.title.strip() or len(self.title)>250:
            raise ContractError("invalid work title")
        for creator in self.creator_ids: opaque_id(creator,"creator_id")
        if len(set(self.creator_ids))!=len(self.creator_ids):
            raise ContractError("duplicate creators")

@dataclass(frozen=True, slots=True)
class Performance:
    performance_id: str
    work_id: str
    event_id: str | None=None
    venue_id: str | None=None

    def __post_init__(self):
        opaque_id(self.performance_id,"performance_id")
        opaque_id(self.work_id,"work_id")
        if self.event_id is not None:opaque_id(self.event_id,"event_id")
        if self.venue_id is not None:opaque_id(self.venue_id,"venue_id")

@dataclass(frozen=True, slots=True)
class Recording:
    recording_id: str
    performance_id: str
    edition_id: str
    provider: str
    external_reference: str | None
    custody: bool=False
    duration_ms: int | None=None
    fps_num: int | None=None
    fps_den: int | None=None

    def __post_init__(self):
        for val,name in ((self.recording_id,"recording_id"),(self.performance_id,"performance_id"),(self.edition_id,"edition_id")):
            opaque_id(val,name)
        if self.provider not in ("EXTERNAL","OWNED","ARCHIVE"):
            raise ContractError("unknown provider")
        if not isinstance(self.custody,bool):
            raise ContractError("invalid custody")
        if self.provider=="EXTERNAL" and self.custody:
            raise ContractError("external reference does not imply custody")
        if self.duration_ms is not None and (not isinstance(self.duration_ms,int) or self.duration_ms<=0):
            raise ContractError("invalid duration")
        if (self.fps_num is None) != (self.fps_den is None):
            raise ContractError("incomplete rational fps")
        if self.fps_num is not None and (self.fps_num<=0 or self.fps_den<=0):
            raise ContractError("invalid rational fps")
        if self.external_reference is not None and (not isinstance(self.external_reference,str) or len(self.external_reference)>512):
            raise ContractError("invalid external reference")

    @property
    def fps(self)->Fraction|None:
        return Fraction(self.fps_num,self.fps_den) if self.fps_num else None

@dataclass(frozen=True, slots=True)
class Segment:
    segment_id: str
    recording_id: str
    start_ms: int
    end_ms: int

    def __post_init__(self):
        opaque_id(self.segment_id,"segment_id")
        opaque_id(self.recording_id,"recording_id")
        if not isinstance(self.start_ms,int) or not isinstance(self.end_ms,int) or self.start_ms<0 or self.end_ms<=self.start_ms:
            raise ContractError("segment must be half-open positive interval")

def validate_links(works:tuple[Work,...],performances:tuple[Performance,...],recordings:tuple[Recording,...],segments:tuple[Segment,...]):
    if len({x.work_id for x in works})!=len(works):raise ContractError("duplicate work ids")
    if len({x.performance_id for x in performances})!=len(performances):raise ContractError("duplicate performance ids")
    if len({x.recording_id for x in recordings})!=len(recordings):raise ContractError("duplicate recording ids")
    if len({x.segment_id for x in segments})!=len(segments):raise ContractError("duplicate segment ids")
    work_ids={x.work_id for x in works}
    perf_ids={x.performance_id for x in performances}
    rec_by_id={x.recording_id:x for x in recordings}
    if any(p.work_id not in work_ids for p in performances):raise ContractError("dangling work")
    if any(r.performance_id not in perf_ids for r in recordings):raise ContractError("dangling performance")
    for seg in segments:
        rec=rec_by_id.get(seg.recording_id)
        if not rec:raise ContractError("dangling recording")
        if rec.duration_ms is not None and seg.end_ms>rec.duration_ms:
            raise ContractError("segment outside recording")
