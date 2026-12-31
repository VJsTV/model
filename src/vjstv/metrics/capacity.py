"""Conservative concurrent workload sizing and local dispatch admission."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import isfinite
import re
from threading import Lock
from time import monotonic

from ..contracts import ContractError, opaque_id


def amount(value, *, positive=False):
    if type(value) not in (str, int, Decimal) or len(str(value)) > 48:
        raise ContractError("bounded decimal value required")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise ContractError("invalid decimal value") from None
    if (not result.is_finite() or not 0 <= result <= 10**18 or result.as_tuple().exponent < -18
            or (positive and not result)):
        raise ContractError("decimal value outside approved bounds")
    return result


def currency_code(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{3}", value) is None:
        raise ContractError("three-letter currency required")
    return value


@dataclass(frozen=True, slots=True)
class Resources:
    cpu_millicores: int
    ram_bytes: int
    vram_bytes: int

    def __post_init__(self):
        if any(type(value) is not int or not 0 <= value <= 2**53 - 1
               for value in (self.cpu_millicores, self.ram_bytes, self.vram_bytes)):
            raise ContractError("invalid resource reservation")

    def fits(self, available: Resources):
        return (self.cpu_millicores <= available.cpu_millicores and self.ram_bytes <= available.ram_bytes
                and self.vram_bytes <= available.vram_bytes)

    def __sub__(self, value: Resources):
        return Resources(self.cpu_millicores - value.cpu_millicores, self.ram_bytes - value.ram_bytes,
                         self.vram_bytes - value.vram_bytes)

    def __add__(self, value: Resources):
        return Resources(self.cpu_millicores + value.cpu_millicores, self.ram_bytes + value.ram_bytes,
                         self.vram_bytes + value.vram_bytes)


@dataclass(frozen=True, slots=True)
class Capacity:
    parallel_workers: int
    limiting_resources: tuple[str, ...]
    theoretical_requests_per_hour: Decimal | None
    planned_requests_per_hour: Decimal | None
    projected_occupancy: Decimal | None
    within_target: bool | None


def estimate_capacity(available: Resources, per_request: Resources, *, slots: int, service_seconds,
                      target_occupancy, offered_requests_per_hour=None) -> Capacity:
    """Independent resident workers, each reserved at its peak footprint."""
    if type(slots) is not int or not 0 <= slots <= 1024 or not per_request.cpu_millicores or not per_request.ram_bytes:
        raise ContractError("worker bounds require positive CPU and RAM")
    target = amount(target_occupancy, positive=True)
    if target > 1:
        raise ContractError("target occupancy must not exceed one")
    offered = None if offered_requests_per_hour is None else amount(offered_requests_per_hour)
    bounds = {"slots":slots, "cpu":available.cpu_millicores // per_request.cpu_millicores,
              "ram":available.ram_bytes // per_request.ram_bytes}
    if per_request.vram_bytes:
        bounds["vram"] = available.vram_bytes // per_request.vram_bytes
    workers = min(bounds.values())
    limiting = tuple(key for key,value in bounds.items() if value == workers)
    duration = None if service_seconds is None else amount(service_seconds, positive=True)
    maximum = None if duration is None else workers * Decimal(3600) / duration
    planned = None if maximum is None else maximum * target
    occupancy = offered / maximum if offered is not None and maximum else None
    within = offered <= planned if offered is not None and planned is not None else None
    return Capacity(workers, limiting, maximum, planned, occupancy, within)


@dataclass(frozen=True, slots=True)
class Workload:
    resources: Resources
    max_output_tokens: int
    upper_cost: Decimal | None
    currency: str

    def __post_init__(self):
        currency_code(self.currency)
        if (not isinstance(self.resources, Resources) or not self.resources.cpu_millicores or not self.resources.ram_bytes
                or type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 2048):
            raise ContractError("invalid workload reservation")
        if self.upper_cost is not None:
            object.__setattr__(self,"upper_cost",amount(self.upper_cost))


@dataclass(frozen=True, slots=True)
class Admission:
    allowed: bool
    reason: str


class WorkloadScheduler:
    """Nonblocking reservations behind the broker's existing bounded FIFO queue."""

    def __init__(self, available: Resources, profiles: Mapping[str, Workload], *, slots: int, budget, currency: str):
        self.currency = currency_code(currency)
        self.budget = amount(budget)
        if not isinstance(available,Resources) or type(slots) is not int or not 1 <= slots <= 1024:
            raise ContractError("invalid scheduler pool")
        self._profiles = {opaque_id(key,"workload capability"):profile for key,profile in profiles.items()}
        if not self._profiles or any(not isinstance(value,Workload) or value.currency != currency for value in self._profiles.values()):
            raise ContractError("workload currencies must match the budget")
        self._available = available
        self._slots = slots
        self._spent = Decimal(0)
        self._active = 0
        self._counts = Counter()
        self._lock = Lock()

    def _reason(self, profile, output_tokens, deadline):
        if type(deadline) not in (int,float) or not isfinite(deadline) or monotonic() >= deadline:
            return "deadline"
        if profile is None or type(output_tokens) is not int or not 1 <= output_tokens <= profile.max_output_tokens:
            return "workload_limit"
        if profile.upper_cost is None:
            return "cost_unknown"
        if self._spent + profile.upper_cost > self.budget:
            return "budget_exhausted"
        if self._active >= self._slots or not profile.resources.fits(self._available):
            return "resource_exhausted"
        return "admitted"

    @contextmanager
    def admit(self, capability: str, output_tokens: int, deadline: float):
        profile = self._profiles.get(capability)
        with self._lock:
            reason = self._reason(profile, output_tokens, deadline)
            self._counts[reason] += 1
            allowed = reason == "admitted"
            if allowed:
                self._available -= profile.resources
                self._active += 1
                self._spent += profile.upper_cost
        try:
            yield Admission(allowed,reason)
        finally:
            if allowed:
                with self._lock:
                    self._available += profile.resources
                    self._active -= 1

    def snapshot(self):
        with self._lock:
            return {"schema_version":"1","admissions":dict(self._counts),"active":self._active,
                    "free_cpu_millicores":self._available.cpu_millicores,"free_ram_bytes":self._available.ram_bytes,
                    "free_vram_bytes":self._available.vram_bytes,"currency":self.currency,
                    "budget":str(self.budget),"reserved_cost":str(self._spent)}
