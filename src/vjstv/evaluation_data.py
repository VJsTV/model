"""Frozen independent datasets and content-free evaluation receipts."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from math import ceil, isfinite
import re
from unicodedata import normalize

from .contracts import ContractError, opaque_id, require_version
from .evaluation import Case, Disposition, Prediction, Score, TestStatus, score

MAX_DATASET_BYTES = 2 * 1024 * 1024
_SPLITS = {"development", "holdout", "training", "retrieval"}
_ENTITIES = ("works", "artists", "editions", "organizations")
_DIGEST = re.compile(r"[a-f0-9]{64}")


def require_digest(value):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ContractError("SHA-256 digest required")


def digest_object(value) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    return sha256(body).hexdigest()


def fields(raw, keys):
    if not isinstance(raw, dict) or raw.keys() != set(keys.split()):
        raise ContractError("invalid evaluation fields")


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ContractError("duplicate evaluation field")
    return result


def _date(value) -> date:
    if not isinstance(value, str):
        raise ContractError("evaluation date required")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ContractError("canonical evaluation date required")
    return parsed


def _ids(raw):
    if not isinstance(raw, list) or len(raw) > 64:
        raise ContractError("bounded identity list required")
    values = tuple(opaque_id(item, "evaluation identity") for item in raw)
    if len(set(values)) != len(values):
        raise ContractError("duplicate evaluation identity")
    return values


def _fingerprint(text):
    return digest_object(" ".join(normalize("NFKC", text).casefold().split()))


@dataclass(frozen=True, slots=True)
class Entry:
    case_id: str
    group_id: str
    split: str
    domain: str
    observed_on: date
    provenance: str
    prompt: str
    works: tuple[str, ...]
    artists: tuple[str, ...]
    editions: tuple[str, ...]
    organizations: tuple[str, ...]
    oracle: Case | None

    @classmethod
    def parse(cls, raw):
        fields(raw, "case_id group_id split domain observed_on provenance prompt works artists editions organizations oracle")
        for name in ("case_id", "group_id", "domain", "provenance"):
            opaque_id(raw[name], name)
        if raw["split"] not in _SPLITS or not isinstance(raw["prompt"], str) or not 1 <= len(raw["prompt"]) <= 4096:
            raise ContractError("invalid evaluation split or input")
        if not raw["prompt"].strip():
            raise ContractError("empty evaluation input")
        entities = {key: _ids(raw[key]) for key in _ENTITIES}
        if not any(entities.values()):
            raise ContractError("evaluation identity metadata missing")
        oracle = None
        if raw["split"] == "holdout":
            spec = raw["oracle"]
            if isinstance(spec, dict) and "retrieval_allowlist" in spec:
                spec = {**spec}
                retrieval = _ids(spec.pop("retrieval_allowlist"))
            else:
                retrieval = ()
            fields(spec, "disposition expected abstention_reason expected_evidence required_evidence alternative_evidence")
            if not isinstance(spec["alternative_evidence"], list) or len(spec["alternative_evidence"]) > 16:
                raise ContractError("invalid alternative citation bundles")
            oracle = Case(raw["case_id"], raw["group_id"], spec["expected"], _ids(spec["expected_evidence"]),
                          disposition=Disposition(spec["disposition"]), abstention_reason=spec["abstention_reason"],
                          required_evidence=_ids(spec["required_evidence"]),
                          alternative_evidence=tuple(_ids(bundle) for bundle in spec["alternative_evidence"]),
                          retrieval_allowlist=retrieval)
            if oracle.disposition is Disposition.ANSWER and not oracle.allowed_evidence:
                raise ContractError("answer holdout requires admissible evidence")
        elif raw["oracle"] is not None:
            raise ContractError("this dataset reserves oracles for the holdout")
        return cls(**{**raw, **entities, "observed_on": _date(raw["observed_on"]), "oracle": oracle})


@dataclass(frozen=True, slots=True)
class Dataset:
    dataset_id: str
    freeze_owner: str
    frozen_on: date
    cutoff: date
    artifact_digest: str
    holdout_digest: str
    entries: tuple[Entry, ...]

    @property
    def holdout(self):
        return tuple(sorted((entry for entry in self.entries if entry.split == "holdout"), key=lambda entry: entry.case_id))

    @classmethod
    def load(cls, payload: bytes, *, frozen_digest: str):
        require_digest(frozen_digest)
        if (type(payload) is not bytes or not 0 < len(payload) <= MAX_DATASET_BYTES
                or sha256(payload).hexdigest() != frozen_digest):
            raise ContractError("evaluation dataset differs from frozen bytes")
        raw = json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs)
        fields(raw, "schema_version dataset_id freeze_owner frozen_on cutoff entries")
        require_version(raw["schema_version"])
        owner = opaque_id(raw["freeze_owner"], "freeze owner")
        dataset_id = opaque_id(raw["dataset_id"], "dataset ID")
        frozen_on, cutoff = _date(raw["frozen_on"]), _date(raw["cutoff"])
        if not isinstance(raw["entries"], list) or not 2 <= len(raw["entries"]) <= 4096:
            raise ContractError("invalid evaluation dataset size")
        entries = tuple(Entry.parse(item) for item in raw["entries"])
        _check_splits(entries, cutoff, frozen_on)
        holdout = sorted((item for item in raw["entries"] if item["split"] == "holdout"), key=lambda item: item["case_id"])
        return cls(dataset_id, owner, frozen_on, cutoff, frozen_digest, digest_object(holdout), entries)


def _check_splits(entries, cutoff, frozen_on):
    if len({entry.case_id for entry in entries}) != len(entries):
        raise ContractError("duplicate evaluation case IDs")
    held = tuple(entry for entry in entries if entry.split == "holdout")
    outside = tuple(entry for entry in entries if entry.split != "holdout")
    if not held or not outside or any(not cutoff <= entry.observed_on <= frozen_on for entry in held):
        raise ContractError("invalid holdout time window or missing split")
    if any(entry.observed_on >= cutoff for entry in outside):
        raise ContractError("time leakage across cutoff")
    for key in _ENTITIES:
        held_ids = {item.casefold() for entry in held for item in getattr(entry, key)}
        outside_ids = {item.casefold() for entry in outside for item in getattr(entry, key)}
        if held_ids & outside_ids:
            raise ContractError(f"holdout leakage in {key}")
    if {entry.group_id.casefold() for entry in held} & {entry.group_id.casefold() for entry in outside}:
        raise ContractError("holdout group leakage")
    fingerprints = {_fingerprint(entry.prompt) for entry in held}
    if len(fingerprints) != len(held) or fingerprints & {_fingerprint(entry.prompt) for entry in outside}:
        raise ContractError("holdout input fingerprint leakage")


@dataclass(frozen=True, slots=True)
class Observation:
    prediction: Prediction
    status: TestStatus
    latency_ms: float | None = None

    def __post_init__(self):
        if not isinstance(self.prediction, Prediction) or not isinstance(self.status, TestStatus):
            raise ContractError("invalid evaluation observation")
        if self.latency_ms is not None and (type(self.latency_ms) not in (int, float)
                or not 0 <= self.latency_ms <= 3_600_000 or not isfinite(self.latency_ms)
                or self.status is TestStatus.NOT_EXECUTED):
            raise ContractError("invalid evaluation latency")


@dataclass(frozen=True, slots=True)
class Report:
    dataset_digest: str
    holdout_digest: str
    bundle_digest: str
    runner_id: str
    score: Score
    domains: tuple[tuple[str, Score], ...]
    latency_samples: int
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    run_id: str | None = None
    observed_at: datetime | None = None

    def __post_init__(self):
        if self.run_id is not None or self.observed_at is not None:
            opaque_id(self.run_id, "evaluation run ID")
            if not isinstance(self.observed_at, datetime) or self.observed_at.utcoffset() is None:
                raise ContractError("timezone-aware evaluation time required")

    def to_wire(self):
        raw = {"schema_version": "1", **asdict(self), "domains": {name: asdict(value) for name, value in self.domains}}
        if self.observed_at is None:
            del raw["run_id"], raw["observed_at"]
        else:
            raw["observed_at"] = self.observed_at.astimezone(timezone.utc).isoformat()
        return raw

    @classmethod
    def parse(cls, raw):
        expected = set(cls.__dataclass_fields__) - {"run_id", "observed_at"}
        if not isinstance(raw, dict) or set(raw) - {"run_id", "observed_at"} != expected | {"schema_version"}:
            raise ContractError("invalid evaluation report fields")
        require_version(raw["schema_version"])
        values = {key: value for key, value in raw.items() if key != "schema_version"}
        for key in ("dataset_digest", "holdout_digest", "bundle_digest"):
            require_digest(values[key])
        opaque_id(values["runner_id"], "evaluation runner")
        if not isinstance(values["domains"], dict):
            raise ContractError("invalid report domains")

        def counts(raw_score):
            fields(raw_score, " ".join(Score.__dataclass_fields__))
            if any(type(value) is not int or value < 0 for value in raw_score.values()):
                raise ContractError("invalid evaluation counts")
            return Score(**raw_score)

        values["score"] = counts(values["score"])
        values["domains"] = tuple(sorted((opaque_id(key, "evaluation domain"), counts(value))
                                         for key, value in values["domains"].items()))
        if "observed_at" in values:
            if not isinstance(values["observed_at"], str):
                raise ContractError("evaluation timestamp required")
            values["observed_at"] = datetime.fromisoformat(values["observed_at"])
        return cls(**values)

    @property
    def digest(self):
        return digest_object(self.to_wire())


def evaluate(dataset: Dataset, observations: tuple[Observation, ...], *, bundle_digest: str, runner_id: str,
             run_id: str | None = None, observed_at: datetime | None = None) -> Report:
    """Score only the frozen holdout and retain aggregates outside the runner."""
    require_digest(bundle_digest)
    opaque_id(runner_id, "evaluation runner")
    by_id = {entry.prediction.case_id: entry for entry in observations}
    if len(by_id) != len(observations) or by_id.keys() - {row.case_id for row in dataset.holdout}:
        raise ContractError("unexpected or duplicate evaluation observation")
    groups = defaultdict(list)
    cases = []
    for row in dataset.holdout:
        entry = by_id.get(row.case_id)
        case = replace(row.oracle, status=entry.status if entry is not None else TestStatus.NOT_EXECUTED)
        groups[row.domain].append(case)
        cases.append(case)
    predictions = tuple(item.prediction for item in observations)
    splits = []
    for domain, members in sorted(groups.items()):
        selected = {case.case_id for case in members}
        splits.append((domain, score(tuple(members), tuple(pred for pred in predictions if pred.case_id in selected))))
    timings = sorted(item.latency_ms for item in observations if item.latency_ms is not None)
    return Report(dataset.artifact_digest, dataset.holdout_digest, bundle_digest, runner_id, score(tuple(cases), predictions),
                  tuple(splits), len(timings), timings[ceil(len(timings) * .5) - 1] if timings else None,
                  timings[ceil(len(timings) * .95) - 1] if timings else None, run_id, observed_at)
