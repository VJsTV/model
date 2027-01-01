"""Editorial schedule drafts with current rights, explicit gaps and reviewed fallbacks."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import re

from ..contracts import ContractError, Decision, EvidenceRef, _wire_object, opaque_id, require_version
from ..rights import RightsAction, RightsUse, require_instant
from ..rights_policy import RightsEngine, RightsReason


def _utc(value):
    require_instant(value)
    return value.astimezone(timezone.utc)


def _time(value):
    try:
        return _utc(datetime.fromisoformat(value))
    except (TypeError, ValueError):
        raise ContractError("timezone-aware editorial timestamp required") from None


def _ids(*values):
    for value in values:
        opaque_id(value, "editorial identifier")


def _tags(values, maximum=24):
    if not isinstance(values, tuple) or len(values) > maximum:
        raise ContractError("invalid editorial feature list")
    _ids(*values)
    if len(set(values)) != len(values):
        raise ContractError("duplicate editorial features")


def _ref(reference):
    if not isinstance(reference, EvidenceRef) or reference.reviewed is not True:
        raise ContractError("programming requires reviewed evidence")


def _refs(refs):
    if not isinstance(refs, tuple) or not 1 <= len(refs) <= 16:
        raise ContractError("invalid editorial evidence")
    for item in refs:
        _ref(item)


def _items(raw, parser=lambda item: item, limit=128):
    if not isinstance(raw, list) or len(raw) > limit:
        raise ContractError("invalid editorial array")
    return tuple(map(parser, raw))


def _yes(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


def _country(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{2}", value) is None:
        raise ContractError("editorial territories require a country code")


def _citations(refs):
    return [{"evidence_id": identity, "source_revision": revision}
            for identity, revision in sorted({(row.evidence_id, row.source_revision) for row in refs})]


class Kind(StrEnum):
    ORGANIC = "organic"
    PREMIERE = "premiere"
    PROTECTED = "protected_editorial"
    SPONSORED = "sponsored"


class Reason(StrEnum):
    RIGHTS = "rights_unavailable"
    EVIDENCE = "editorial_evidence_unavailable"
    TERRITORY = "territory_excluded"
    IDENTITY = "channel_identity_mismatch"
    CAPTIONS = "required_captions_missing"
    WARNINGS = "warning_metadata_missing_or_restricted"
    RUNTIME = "runtime_mismatch"
    TECHNICAL = "technical_compatibility_unverified"
    PREMIERE = "premiere_window_unavailable"
    REPEAT = "repeat_limit"
    ARTIST = "artist_exposure_limit"
    THEME = "theme_mismatch"
    HISTORY = "appearance_history_unavailable"
    UNAVAILABLE = "edition_unavailable"
    NO_SELECTION = "no_editorial_selection"


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    curator: str

    def __post_init__(self):
        _ids(self.tenant, self.curator)


@dataclass(frozen=True, slots=True)
class Candidate:
    edition: str
    revision: str
    asset: str
    asset_digest: str
    project: str
    artists: tuple[str, ...]
    techniques: tuple[str, ...]
    region: str
    themes: tuple[str, ...]
    runtime_seconds: int
    captions: tuple[str, ...] | None
    warnings: tuple[str, ...] | None
    rights: tuple[RightsUse, ...]
    evidence: tuple[EvidenceRef, ...]
    premiere_at: datetime | None = None
    technical_requirements: tuple[str, ...] | None = None

    def __post_init__(self):
        _ids(self.edition, self.revision, self.asset, self.project)
        _country(self.region)
        for values in (self.artists, self.techniques, self.themes):
            _tags(values)
        for values in (self.captions, self.warnings, self.technical_requirements):
            if values is not None:
                _tags(values)
        _refs(self.evidence)
        if self.premiere_at is not None:
            object.__setattr__(self, "premiere_at", _utc(self.premiere_at))
        if (not self.artists or not isinstance(self.asset_digest, str) or
                re.fullmatch(r"[a-f0-9]{64}", self.asset_digest) is None
                or type(self.runtime_seconds) is not int or not 1 <= self.runtime_seconds <= 8 * 3600
                or not isinstance(self.rights, tuple) or len(self.rights) > 24
                or any(not isinstance(item, RightsUse) or item.scope.action is not RightsAction.BROADCAST
                       or item.scope.edition_id != self.edition or item.scope.rendition_revision != self.revision
                       for item in self.rights)
                or len({(item.scope.route, item.territory) for item in self.rights}) != len(self.rights)):
            raise ContractError("invalid editorial rendition or rights scope")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__) - {"technical_requirements"}, {"technical_requirements"})
        args = dict(raw)
        for name in ("artists", "techniques", "themes", "captions", "warnings"):
            if args[name] is not None:
                args[name] = _items(args[name], limit=24)
        if args.get("technical_requirements") is not None:
            args["technical_requirements"] = _items(args["technical_requirements"], limit=24)
        args["rights"] = _items(args["rights"], RightsUse.parse, limit=24)
        args["evidence"] = _items(args["evidence"], EvidenceRef.parse, limit=16)
        if args["premiere_at"] is not None:
            args["premiere_at"] = _time(args["premiere_at"])
        return cls(**args)


@dataclass(frozen=True, slots=True)
class ChannelPolicy:
    channel: str
    territory: str
    identity: tuple[str, ...]
    required_captions: tuple[str, ...]
    excluded_warnings: tuple[str, ...]
    repeat_window_seconds: int
    repeat_cap: int
    min_repeat_gap_seconds: int
    artist_cap: int
    runtime_tolerance_seconds: int
    evidence: EvidenceRef
    technical_capabilities: tuple[str, ...] | None = None

    def __post_init__(self):
        _ids(self.channel)
        _country(self.territory)
        for value in (self.identity, self.required_captions, self.excluded_warnings):
            _tags(value)
        if self.technical_capabilities is not None:
            _tags(self.technical_capabilities)
        for value, minimum, maximum in (
            (self.repeat_window_seconds, 60, 31 * 86400), (self.repeat_cap, 1, 24),
            (self.min_repeat_gap_seconds, 0, 31 * 86400), (self.artist_cap, 1, 128),
            (self.runtime_tolerance_seconds, 0, 1800),
        ):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ContractError("invalid channel policy limit")
        _ref(self.evidence)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__) - {"technical_capabilities"}, {"technical_capabilities"})
        args = dict(raw)
        for name in ("identity", "required_captions", "excluded_warnings"):
            args[name] = _items(args[name], limit=24)
        if args.get("technical_capabilities") is not None:
            args["technical_capabilities"] = _items(args["technical_capabilities"], limit=24)
        args["evidence"] = EvidenceRef.parse(args["evidence"])
        return cls(**args)


@dataclass(frozen=True, slots=True)
class Block:
    id: str
    channel: str
    start: datetime
    end: datetime
    kind: Kind
    themes: tuple[str, ...]
    fixed_edition: str | None
    disclosure: str | None
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.id, self.channel)
        _tags(self.themes)
        _ref(self.evidence)
        object.__setattr__(self, "start", _utc(self.start))
        object.__setattr__(self, "end", _utc(self.end))
        if self.fixed_edition is not None:
            _ids(self.fixed_edition)
        if (not isinstance(self.kind, Kind) or not timedelta(0) < self.end - self.start <= timedelta(hours=8)
                or self.kind is Kind.SPONSORED and self.disclosure not in {"sponsored", "paid_partnership"}
                or self.kind is not Kind.SPONSORED and self.disclosure is not None
                or self.kind in {Kind.PREMIERE, Kind.PROTECTED} and self.fixed_edition is None):
            raise ContractError("invalid editorial block or paid placement label")
        if self.start.microsecond or self.end.microsecond:
            raise ContractError("editorial planning uses whole-second block boundaries")

    @property
    def seconds(self):
        return int((self.end - self.start).total_seconds())

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["id"], raw["channel"], _time(raw["start"]), _time(raw["end"]), Kind(raw["kind"]),
                   _items(raw["themes"], limit=24), raw["fixed_edition"], raw["disclosure"],
                   EvidenceRef.parse(raw["evidence"]))


@dataclass(frozen=True, slots=True)
class Appearance:
    edition: str
    channel: str
    artists: tuple[str, ...]
    starts_at: datetime
    ends_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.edition, self.channel)
        _tags(self.artists)
        _ref(self.evidence)
        object.__setattr__(self, "starts_at", _utc(self.starts_at))
        object.__setattr__(self, "ends_at", _utc(self.ends_at))
        if self.starts_at >= self.ends_at or not self.artists:
            raise ContractError("invalid observed appearance")


@dataclass(frozen=True, slots=True)
class Request:
    policy: tuple[ChannelPolicy, ...]
    blocks: tuple[Block, ...]
    history: tuple[Appearance, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.policy, tuple) or not 1 <= len(self.policy) <= 16
                or any(not isinstance(row, ChannelPolicy) for row in self.policy)
                or len({row.channel for row in self.policy}) != len(self.policy)
                or not isinstance(self.blocks, tuple) or not 1 <= len(self.blocks) <= 96
                or any(not isinstance(row, Block) for row in self.blocks)
                or len({row.id for row in self.blocks}) != len(self.blocks)
                or not isinstance(self.history, tuple) or len(self.history) > 10_000
                or any(not isinstance(row, Appearance) for row in self.history)):
            raise ContractError("invalid editorial planning request")
        prior = {}
        channels = {row.channel for row in self.policy}
        for block in sorted(self.blocks, key=lambda row: row.start):
            if block.channel not in channels or block.channel in prior and block.start < prior[block.channel]:
                raise ContractError("editorial blocks overlap or have no channel policy")
            prior[block.channel] = block.end
        first = {channel: min(row.start for row in self.blocks if row.channel == channel) for channel in prior}
        seen = set()
        for row in self.history:
            key = row.channel, row.starts_at
            if (row.channel not in first or row.ends_at > first[row.channel] or key in seen):
                raise ContractError("history must precede the channel plan and identify distinct airings")
            seen.add(key)


@dataclass(frozen=True, slots=True)
class _Fit:
    candidate: Candidate
    matches: tuple[str, ...]
    rights: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _Choice:
    block: Block
    selected: _Fit | None
    reasons: tuple[Reason, ...]
    refs: tuple[EvidenceRef, ...]

    def to_wire(self):
        result = {
            "id": self.block.id, "channel": self.block.channel, "kind": self.block.kind.value,
            "starts_at": self.block.start.isoformat(), "ends_at": self.block.end.isoformat(),
            "edition": None, "revision": None, "asset": None, "asset_digest": None,
            "disclosure": self.block.disclosure,
            "status": "reserved_sponsorship" if self.block.kind is Kind.SPONSORED and self.refs else "review",
            "reasons": [item.value for item in self.reasons], "matched_themes": [],
            "citations": _citations(self.refs),
        }
        if self.selected is not None:
            row = self.selected.candidate
            result.update(status="proposed", edition=row.edition, revision=row.revision, asset=row.asset,
                          asset_digest=row.asset_digest, matched_themes=list(self.selected.matches),
                          planned_play_seconds=row.runtime_seconds, artists=list(row.artists), project=row.project,
                          techniques=list(row.techniques), region=row.region)
            existing = {(cite["evidence_id"], cite["source_revision"]) for cite in result["citations"]}
            result["citations"] = [{"evidence_id": key, "source_revision": rev}
                                   for key, rev in sorted(existing | set(self.selected.rights))]
        return result


@dataclass(frozen=True, slots=True)
class _State:
    choices: tuple[_Choice, ...] = ()
    coverage: int = 0
    score: int = 0
    artists: frozenset[str] = frozenset()
    projects: frozenset[str] = frozenset()
    techniques: frozenset[str] = frozenset()
    regions: frozenset[str] = frozenset()

    def order(self):
        return (-self.coverage, -self.score, tuple(
            row.selected.candidate.edition if row.selected else "~" for row in self.choices
        ))

    def add(self, choice):
        choices = (*self.choices, choice)
        if choice.selected is None or choice.block.kind is Kind.PROTECTED:
            return _State(choices, self.coverage, self.score, self.artists, self.projects, self.techniques, self.regions)
        row = choice.selected.candidate
        change = (
            30 * len(choice.selected.matches)
            + 22 * len(set(row.artists) - self.artists)
            + 14 * (row.project not in self.projects)
            + 10 * len(set(row.techniques) - self.techniques)
            + 10 * (row.region not in self.regions)
        )
        return _State(choices, self.coverage + row.runtime_seconds, self.score + change,
                      self.artists | set(row.artists), self.projects | {row.project},
                      self.techniques | set(row.techniques), self.regions | {row.region})


class Programmer:
    def __init__(self, rights: RightsEngine, *, load: Callable, authorize: Callable, evidence_current: Callable,
                 rendition_current: Callable, beam_width=40):
        if type(beam_width) is not int or not 1 <= beam_width <= 128:
            raise ContractError("invalid editorial search width")
        self.rights, self.load, self.authorize = rights, load, authorize
        self.evidence_current, self.rendition_current = evidence_current, rendition_current
        self.beam_width = beam_width

    def _authorize(self, scope, request):
        if not isinstance(scope, Scope) or not isinstance(request, Request) or not all(
            _yes(self.authorize, scope, policy.channel, policy.territory) for policy in request.policy
        ):
            raise PermissionError("editorial scope unavailable")

    def _current(self, scope, refs):
        return all(_yes(self.evidence_current, scope, ref) for ref in refs)

    def _fit(self, scope, policy, block, candidate):
        if (not self._current(scope, candidate.evidence)
                or not _yes(self.rendition_current, scope, candidate, policy.channel)):
            return None, Reason.EVIDENCE
        if not set(policy.required_captions) <= set(candidate.captions or ()):
            return None, Reason.CAPTIONS
        if candidate.warnings is None or set(candidate.warnings) & set(policy.excluded_warnings):
            return None, Reason.WARNINGS
        if not 0 <= block.seconds - candidate.runtime_seconds <= policy.runtime_tolerance_seconds:
            return None, Reason.RUNTIME
        if (policy.technical_capabilities is not None and candidate.technical_requirements is None
                or not set(candidate.technical_requirements or ()) <= set(policy.technical_capabilities or ())):
            return None, Reason.TECHNICAL
        if candidate.premiere_at is not None and block.start < candidate.premiere_at or (
            block.kind is Kind.PREMIERE and candidate.premiere_at != block.start
        ):
            return None, Reason.PREMIERE
        if policy.identity and not set(policy.identity) & set(candidate.themes):
            return None, Reason.IDENTITY
        matches = tuple(sorted(set(block.themes) & set(candidate.themes)))
        if block.themes and not matches:
            return None, Reason.THEME
        route = f"/offline/broadcast/{block.channel}"
        channel = [item for item in candidate.rights if item.scope.route == route]
        if channel and not any(item.territory == policy.territory for item in channel):
            return None, Reason.TERRITORY
        use = next((item for item in channel if item.territory == policy.territory), None)
        if use is not None:
            end = block.start + timedelta(seconds=candidate.runtime_seconds)
            grant = self.rights.decide(use, block.start)
            if (grant.result is Decision.ALLOW and grant.authorization is not None
                    and end <= grant.authorization.expires_at):
                return _Fit(candidate, matches, tuple((ref.evidence_id, ref.source_revision) for ref in grant.citations)), None
            if grant.code is RightsReason.TERRITORY_EXCLUDED:
                return None, Reason.TERRITORY
        return None, Reason.RIGHTS

    @staticmethod
    def _frequency(policy, block, candidate, appearances):
        repeat_window = timedelta(seconds=policy.repeat_window_seconds)
        gap = timedelta(seconds=policy.min_repeat_gap_seconds)
        end = block.start + timedelta(seconds=candidate.runtime_seconds)
        relevant = [row for row in appearances if row[0] == block.channel
                    and (row[1] == candidate.edition or set(row[4]) & set(candidate.artists))]
        if any(row[1] == candidate.edition and max(block.start - row[3], row[2] - end) < gap for row in relevant):
            return Reason.REPEAT
        starts = {block.start, *(row[2] for row in relevant if block.start <= row[2] < block.start + repeat_window)}
        for start in sorted(starts):
            recent = [row for row in relevant if start - repeat_window < row[2] <= start]
            if sum(row[1] == candidate.edition for row in recent) >= policy.repeat_cap:
                return Reason.REPEAT
            if any(sum(artist in row[4] for row in recent) >= policy.artist_cap for artist in candidate.artists):
                return Reason.ARTIST
        return None

    def _snapshot(self, scope):
        try:
            candidates = self.load(scope)
        except Exception:
            raise PermissionError("editorial catalogue unavailable") from None
        if (not isinstance(candidates, tuple) or len(candidates) > 512
                or any(not isinstance(row, Candidate) for row in candidates)
                or len({row.edition for row in candidates}) != len(candidates)):
            raise ContractError("editorial catalogue requires one current rendition per edition")
        return {row.edition: row for row in candidates}

    def _plan(self, scope, request, candidates, manual, *, blocked=frozenset(), replace_block=None,
              replacement_excluded=frozenset()):
        policies = {row.channel: row for row in request.policy}
        history = tuple((row.channel, row.edition, row.starts_at, row.ends_at, row.artists)
                        for row in request.history if self._current(scope, (row.evidence,)))
        unknown_history = {row.channel for row in request.history if not self._current(scope, (row.evidence,))}
        ordered = sorted(request.blocks, key=lambda row: (row.start, row.channel, row.id))
        anchors = {}
        for block in ordered:
            if block.kind not in {Kind.PROTECTED, Kind.PREMIERE} or block.id == replace_block:
                continue
            policy = policies[block.channel]
            candidate = candidates.get(block.fixed_edition)
            if (candidate is None or candidate.edition in blocked or block.channel in unknown_history
                    or not self._current(scope, (policy.evidence, block.evidence))):
                continue
            fit, _ = self._fit(scope, policy, block, candidate)
            if fit is not None and self._frequency(policy, block, candidate, (*history, *anchors.values())) is None:
                anchors[block.id] = (block.channel, candidate.edition, block.start,
                                     block.start + timedelta(seconds=candidate.runtime_seconds), candidate.artists)
        states = [_State()]
        for block in ordered:
            policy = policies[block.channel]
            refs = (policy.evidence, block.evidence) if self._current(scope, (policy.evidence, block.evidence)) else ()
            if block.kind is Kind.SPONSORED or not refs:
                reasons = () if refs else (Reason.EVIDENCE,)
                states = [state.add(_Choice(block, None, reasons, refs)) for state in states]
                continue
            fixed = block.fixed_edition if replace_block != block.id else None
            if fixed is not None:
                requested = (fixed,)
            elif manual is not None and replace_block != block.id:
                identity = manual.get(block.id)
                requested = (identity,) if identity is not None else ()
            else:
                requested = tuple(sorted(candidates))
            eligible, issues = [], set()
            for identity in requested:
                candidate = candidates.get(identity)
                if candidate is None or identity in blocked or replace_block == block.id and identity in replacement_excluded:
                    issues.add(Reason.UNAVAILABLE)
                    continue
                presented = block
                if replace_block == block.id and block.kind is Kind.PREMIERE:
                    presented = Block(block.id, block.channel, block.start, block.end, Kind.ORGANIC,
                                      block.themes, None, None, block.evidence)
                fit, reason = self._fit(scope, policy, presented, candidate)
                if fit is not None:
                    eligible.append(fit)
                else:
                    issues.add(reason)
            alternatives = []
            for state in states:
                reserve = tuple(value for key, value in anchors.items() if key != block.id)
                appearances = history + reserve + tuple(
                    (prior.block.channel, prior.selected.candidate.edition, prior.block.start,
                     prior.block.start + timedelta(seconds=prior.selected.candidate.runtime_seconds),
                     prior.selected.candidate.artists)
                    for prior in state.choices if prior.selected is not None and prior.block.id not in anchors
                )
                exclusions = set(issues)
                for fit in eligible:
                    reason = (Reason.HISTORY if block.channel in unknown_history else
                              self._frequency(policy, block, fit.candidate, appearances))
                    if reason is None:
                        alternatives.append(state.add(_Choice(block, fit, (), refs + fit.candidate.evidence)))
                    else:
                        exclusions.add(reason)
                if block.id not in anchors or not any(
                    self._frequency(policy, block, fit.candidate, appearances) is None for fit in eligible
                ):
                    alternatives.append(state.add(_Choice(
                        block, None, tuple(sorted(exclusions or {Reason.NO_SELECTION})), refs,
                    )))
            states = sorted(alternatives, key=_State.order)[: self.beam_width]
        return states

    def plan(self, scope, request: Request, *, manual: Mapping[str, str] | None = None, withdrawn=()):
        """Rank eligible draft slots. A manual baseline uses the same blocking rules."""
        self._authorize(scope, request)
        known = {row.id for row in request.blocks}
        _tags(withdrawn, 512)
        if manual is not None:
            if not isinstance(manual, Mapping) or not manual.keys() <= known:
                raise ContractError("invalid manual programming assignments")
            _ids(*manual.values())
        states = self._plan(scope, request, self._snapshot(scope), manual, blocked=frozenset(withdrawn))
        return self._render(scope, request, states[0], "manual_baseline" if manual is not None else "editorial_beam_v1")

    def _render(self, scope, request, state, method):
        self._authorize(scope, request)
        policies = {row.channel: row for row in request.policy}
        retained = []
        for row in state.choices:
            if not self._current(scope, row.refs):
                row = _Choice(row.block, None, (Reason.EVIDENCE,), ())
            elif row.selected is not None and self._fit(
                scope, policies[row.block.channel], row.block, row.selected.candidate
            )[0] != row.selected:
                row = _Choice(row.block, None, (Reason.RIGHTS,), (row.block.evidence, policies[row.block.channel].evidence))
            retained.append(row)
        return {
            "schema_version": "1", "kind": "editorial_programming_draft", "method": method,
            "blocks": [row.to_wire() for row in retained], "metrics": _metrics(retained),
        }

    def replacement(self, scope, request: Request, prior: Mapping[str, str], block_id, incident: EvidenceRef,
                    *, withdrawn=()):
        """Suggest one reviewed-compatible replacement preserving currently feasible adjacent choices."""
        self._authorize(scope, request)
        _ref(incident)
        _tags(withdrawn, 512)
        _ids(block_id)
        if not isinstance(prior, Mapping) or not prior.keys() <= {row.id for row in request.blocks}:
            raise ContractError("invalid replacement schedule")
        _ids(*prior.values())
        block = next((item for item in request.blocks if item.id == block_id), None)
        if block is None:
            raise ContractError("unknown editorial block")
        if block.kind in {Kind.PROTECTED, Kind.SPONSORED} or not self._current(scope, (block.evidence, incident)):
            return {"schema_version": "1", "kind": "replacement_review", "block_id": block_id,
                    "status": "review_required", "replacement": None, "citations": []}
        candidates = self._snapshot(scope)
        excluded = frozenset(withdrawn)
        interrupted = {prior.get(block_id), block.fixed_edition} - {None}
        retained = {key: value for key, value in prior.items() if key != block_id}
        baseline = self._plan(scope, request, candidates, retained, blocked=excluded)[0]
        retained_ids = {row.block.id: row.selected.candidate.edition for row in baseline.choices
                        if row.selected is not None and row.block.id != block_id}
        trials = self._plan(scope, request, candidates, retained, blocked=excluded, replace_block=block_id,
                            replacement_excluded=interrupted)
        for state in trials:
            other = {row.block.id: row.selected.candidate.edition for row in state.choices
                     if row.selected is not None and row.block.id != block_id}
            if other != retained_ids:
                continue
            chosen = next(row for row in state.choices if row.block.id == block_id)
            if chosen.selected is None:
                continue
            # A cancelled premiere's replacement is an organic draft, never advertised as a premiere.
            policy = next(item for item in request.policy if item.channel == block.channel)
            regular = Block(block.id, block.channel, block.start, block.end, Kind.ORGANIC, block.themes, None, None, block.evidence)
            if self._fit(scope, policy, regular, chosen.selected.candidate)[0] == chosen.selected:
                self._authorize(scope, request)
                if self._current(scope, (*chosen.refs, incident)):
                    replacement = _Choice(regular, chosen.selected, (), (*chosen.refs, incident)).to_wire()
                    return {"schema_version": "1", "kind": "replacement_review", "block_id": block_id,
                            "status": "replacement_for_human_review", "replacement": replacement,
                            "citations": replacement["citations"]}
        return {"schema_version": "1", "kind": "replacement_review", "block_id": block_id,
                "status": "review_required", "replacement": None, "citations": _citations((incident, block.evidence))}


def _metrics(rows):
    result = []
    for channel in sorted({row.block.channel for row in rows}):
        scoped = [row for row in rows if row.block.channel == channel]
        organic = [row for row in scoped if row.block.kind in {Kind.ORGANIC, Kind.PREMIERE}]
        accepted = [row.selected.candidate for row in organic if row.selected is not None]
        total = sum(row.block.seconds for row in organic)
        seconds = sum(row.runtime_seconds for row in accepted)
        exposure = Counter(artist for row in accepted for artist in row.artists)
        result.append({
            "channel": channel, "organic_seconds": total, "proposed_organic_seconds": seconds,
            "unfilled_organic_seconds": total - seconds, "gap_blocks": sum(row.selected is None for row in organic),
            "coverage_bps": seconds * 10_000 // total if total else None,
            "distinct_editions": len({row.edition for row in accepted}),
            "repeat_airings": len(accepted) - len({row.edition for row in accepted}),
            "artist_exposure": dict(sorted(exposure.items())), "distinct_projects": len({row.project for row in accepted}),
            "distinct_techniques": len({item for row in accepted for item in row.techniques}),
            "distinct_regions": len({row.region for row in accepted}),
        })
    return result
