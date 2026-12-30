"""Local capability profiles and configuration for the existing inference gateways."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import platform
import socket
import tomllib
from typing import Callable

from .contracts import ContractError, EvidenceRef, require_version
from .index import EvidenceIndex
from .local_inference import InferencePolicy, LocalInferenceGateway, UnixTransport

_MAX_CONFIG_BYTES = 16_384


@dataclass(frozen=True, slots=True)
class RuntimeProfile:
    profile_id: str
    target: str
    engine: str
    transport: str
    purposes: tuple[str, ...] = ("engineering_answer",)


_PROFILES = {
    profile.profile_id: profile
    for profile in (
        RuntimeProfile("fixture-cpu", "cpu", "fixture", "in_process"),
        RuntimeProfile("llama-cpp-cpu", "cpu", "llama.cpp", "unix"),
        RuntimeProfile("llama-cpp-metal", "apple_silicon", "llama.cpp", "unix"),
        RuntimeProfile("mlx", "apple_silicon", "mlx", "unix"),
        RuntimeProfile("llama-cpp-cuda", "nvidia", "llama.cpp", "unix"),
        RuntimeProfile("vllm", "nvidia", "vllm", "unix"),
        RuntimeProfile("pytorch", "nvidia", "pytorch", "unix"),
    )
}


def capabilities() -> tuple[RuntimeProfile, ...]:
    return tuple(_PROFILES.values())


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    profile_id: str = "fixture-cpu"
    socket_path: str | None = None
    policy: InferencePolicy | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, str) or self.profile_id not in _PROFILES:
            raise ContractError("unknown runtime profile")
        if self.profile.transport == "in_process":
            if self.socket_path is not None or self.policy is not None:
                raise ContractError("fixture profile does not take broker settings")
            return
        if not isinstance(self.policy, InferencePolicy) or self.socket_path is None:
            raise ContractError("broker profile requires model policy and local socket")
        try:
            UnixTransport(self.socket_path)
        except ValueError:
            raise ContractError("invalid local socket path") from None

    @property
    def profile(self) -> RuntimeProfile:
        return _PROFILES[self.profile_id]


def load_config(path: Path) -> RuntimeConfig:
    try:
        with path.open("rb") as file:
            payload = file.read(_MAX_CONFIG_BYTES + 1)
        if len(payload) > _MAX_CONFIG_BYTES:
            raise ContractError("runtime configuration exceeds size limit")
        raw = tomllib.loads(payload.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, RecursionError):
        raise ContractError("invalid or unreadable runtime configuration") from None

    require_version(raw.get("schema_version"))
    if raw.keys() - {"schema_version", "profile", "broker"}:
        raise ContractError("unexpected runtime configuration fields")
    profile = raw.get("profile")
    if not isinstance(profile, str) or profile not in _PROFILES:
        raise ContractError("unknown runtime profile")
    if profile == "fixture-cpu" and "broker" not in raw:
        return RuntimeConfig(profile)

    broker = raw.get("broker")
    policy_keys = {"model_digest", "timeout_seconds", "max_input_bytes", "max_output_tokens"}
    if not isinstance(broker, dict) or broker.keys() - (policy_keys | {"socket_path"}):
        raise ContractError("invalid broker configuration fields")
    if "model_digest" not in broker or "socket_path" not in broker:
        raise ContractError("broker profile requires model digest and local socket")
    try:
        policy = InferencePolicy(**{key: broker[key] for key in policy_keys & broker.keys()})
    except ValueError as exc:
        raise ContractError(str(exc)) from None
    return RuntimeConfig(profile, broker["socket_path"], policy)


def _host_supports(profile: RuntimeProfile) -> bool:
    if profile.transport == "in_process":
        return True
    if not hasattr(socket, "AF_UNIX"):
        return False
    system = platform.system()
    if profile.target == "apple_silicon":
        return system == "Darwin" and platform.machine().lower() == "arm64"
    if profile.target == "nvidia":
        return system == "Linux" and Path("/dev/nvidiactl").is_char_device()
    return system in {"Darwin", "Linux"}


def inspect_runtime(config: RuntimeConfig) -> dict:
    """Report local preflight only. Do not connect or expose socket paths."""
    host = _host_supports(config.profile)
    if not host:
        status = "host_unsupported"
    elif config.socket_path is not None:
        try:
            present = Path(config.socket_path).is_socket()
        except OSError:
            present = False
        status = "broker_socket_present" if present else "broker_socket_unavailable"
    else:
        status = "fixture_available"
    return {"profile": config.profile_id, "status": status, "inference_tested": False}


def build_local_gateway(
    index: EvidenceIndex,
    config: RuntimeConfig,
    *,
    allowed: Callable[[EvidenceRef, str], bool],
    enabled: Callable[[], bool],
) -> LocalInferenceGateway:
    """Bind the configured broker to an explicit caller-owned admission policy and kill switch."""
    if config.policy is None or config.socket_path is None:
        raise ContractError("a local broker profile is required")
    if not _host_supports(config.profile):
        raise ContractError("runtime profile is unavailable on this host")
    return LocalInferenceGateway(index, UnixTransport(config.socket_path), config.policy, allowed, enabled,
                                 admitted_purposes=config.profile.purposes)
