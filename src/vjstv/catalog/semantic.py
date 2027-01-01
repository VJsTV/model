"""Bounded local embedding comparison for admitted public catalogue labels."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from math import fsum, sqrt
from time import monotonic
from uuid import uuid4

from ..contracts import ContractError, EvidenceRef, Visibility
from ..inference.client import Router
from ..inference.manifest import number
from .contracts import Key


@dataclass(frozen=True, slots=True)
class SemanticCandidate:
    key: Key
    label: str
    evidence: EvidenceRef


@dataclass(frozen=True, slots=True)
class SemanticResult:
    model_digest: str
    model_evidence: EvidenceRef
    scores: tuple[tuple[Key, float], ...]

    def __post_init__(self):
        if (not isinstance(self.model_digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", self.model_digest)
                or not isinstance(self.model_evidence, EvidenceRef)
                or not self.model_evidence.reviewed or self.model_evidence.classification is not Visibility.PUBLIC
                or not isinstance(self.scores, tuple) or len(self.scores) > 24):
            raise ContractError("invalid catalogue embedding receipt")
        keys = set()
        for key, score in self.scores:
            if (not isinstance(key, Key) or key in keys or type(score) not in (int, float)
                    or not 0 < score <= 1):
                raise ContractError("invalid catalogue cosine score")
            keys.add(key)


@dataclass(frozen=True, slots=True)
class BrokerTextSimilarity:
    router: Router
    model_digest: str
    model_evidence: EvidenceRef
    query_allowed: Callable[[str], bool]
    evidence_current: Callable[[EvidenceRef], bool]
    dimensions: int
    timeout_ms: int = 12000
    minimum_cosine: float = 0.65

    def __post_init__(self):
        SemanticResult(self.model_digest, self.model_evidence, ())
        number(self.dimensions, 1, 4096)
        number(self.timeout_ms, 50, 60000)
        if type(self.minimum_cosine) not in (int, float) or not 0 < self.minimum_cosine <= 1:
            raise ContractError("invalid catalogue embedding threshold")

    def _embed(self, label, deadline):
        timeout = int((deadline - monotonic()) * 1000)
        if timeout <= 0:
            return None
        response = self.router.infer({
            "schema_version": "2", "op": "infer", "classification": "PUBLIC",
            "trace_id": f"catalogue:{uuid4().hex}", "model_digest": self.model_digest,
            "capability": "embedding", "purpose": "catalogue_discovery",
            "prompt": label, "output_tokens": 1, "timeout_ms": timeout,
            "media": None, "output_schema": None, "functions": {},
        })
        if response.get("status") != "completed" or response.get("model_digest") != self.model_digest:
            return None
        values = response["output"]
        if (not isinstance(values, list) or len(values) != self.dimensions
                or any(type(value) not in (float, int) or not -1e6 <= value <= 1e6 for value in values)):
            return None
        norm = sqrt(fsum(value * value for value in values))
        return tuple(value / norm for value in values) if norm else None

    def __call__(self, query: str, candidates: tuple[SemanticCandidate, ...]):
        def current(ref):
            return ref.reviewed and ref.classification is Visibility.PUBLIC and self.evidence_current(ref) is True

        try:
            if not candidates or len(candidates) > 24 or self.query_allowed(query) is not True:
                return None
            if not current(self.model_evidence) or not all(current(row.evidence) for row in candidates):
                return None
            deadline = monotonic() + self.timeout_ms / 1000
            anchor = self._embed(query, deadline)
            if anchor is None:
                return None
            scores = []
            for row in candidates:
                if not current(self.model_evidence) or not current(row.evidence):
                    return None
                vector = self._embed(row.label, deadline)
                if vector is None:
                    return None
                score = min(1.0, fsum(left * right for left, right in zip(anchor, vector, strict=True)))
                if score >= self.minimum_cosine:
                    scores.append((row.key, score))
            if (monotonic() >= deadline or self.query_allowed(query) is not True
                    or not current(self.model_evidence)
                    or not all(current(row.evidence) for row in candidates)):
                return None
            return SemanticResult(self.model_digest, self.model_evidence, tuple(scores))
        except (OSError, ContractError, ValueError, KeyError, TypeError):
            return None
