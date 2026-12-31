"""Owner-approved local bundles and explicit hardware profiles."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest, sha256
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path, PurePosixPath
import platform
import re
import stat

from ..contracts import opaque_id, require_version

CAPABILITIES = frozenset({"coding", "reasoning", "text", "vision", "speech", "embedding",
                          "audio_embedding", "rerank"})
LANGUAGE = frozenset({"coding", "reasoning", "text"})
ENGINES = {
    "fixture": ({"cpu"}, CAPABILITIES, set()),
    "llama.cpp": ({"cpu", "apple_silicon", "nvidia"}, LANGUAGE | {"embedding"}, {"llama-cpp-python"}),
    "mlx": ({"apple_silicon"}, LANGUAGE, {"mlx", "mlx-lm"}),
    "pytorch": ({"nvidia"}, CAPABILITIES, {"torch", "transformers", "numpy", "Pillow"}),
    "vllm": ({"nvidia"}, LANGUAGE | {"vision"}, {"vllm", "torch", "transformers", "Pillow"}),
}
_SHA = re.compile(r"[a-f0-9]{64}")
_PATH = re.compile(r"[A-Za-z0-9_.\-/]{1,240}")
_ALLOWED_SUFFIX = {".gguf", ".safetensors", ".json", ".model", ".tiktoken", ".txt", ".md", ".jinja", ""}
_ROLES = {"weights", "tokenizer", "config", "license", "fixture"}
MAX_MANIFEST = 128 * 1024


def object_fields(raw, fields):
    if not isinstance(raw, dict) or raw.keys() != set(fields.split()):
        raise ValueError("unexpected object fields")
    return raw


def number(value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError("integer outside approved bounds")
    return value


def canonical(raw) -> bytes:
    return json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def checked_path(value: str, *, directory: bool = False) -> str:
    if directory and value == ".":
        return value
    if (not isinstance(value, str) or not _PATH.fullmatch(value)
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("invalid bundle path")
    return value


def ids(values, *, offered=None):
    if not isinstance(values, list) or not 1 <= len(values) <= 16:
        raise ValueError("missing or oversized registry list")
    result = tuple(opaque_id(item, "registry ID") for item in values)
    if len(set(result)) != len(result) or (offered is not None and not set(result) <= offered):
        raise ValueError("unsupported or duplicate registry entry")
    return result


@dataclass(frozen=True, slots=True)
class Limits:
    context_tokens: int
    output_tokens: int
    timeout_ms: int
    cpu_threads: int
    ram_mib: int
    gpu_device: int | None
    gpu_memory_mib: int
    gpu_fraction_percent: int
    gpu_layers: int
    prefill_tokens: int | None = None
    kv_cache_bits: int | None = None

    @classmethod
    def parse(cls, raw):
        fields = "context_tokens output_tokens timeout_ms cpu_threads ram_mib gpu_device gpu_memory_mib gpu_fraction_percent gpu_layers"
        if isinstance(raw, dict):
            fields += "".join(f" {field}" for field in ("prefill_tokens", "kv_cache_bits") if field in raw)
        object_fields(raw, fields)
        if "prefill_tokens" in raw:
            number(raw["prefill_tokens"], 1, 8192)
        if "kv_cache_bits" in raw and number(raw["kv_cache_bits"], 4, 8) not in {4, 8}:
            raise ValueError("unsupported KV quantization")
        for field, low, high in (("context_tokens", 32, 262144), ("output_tokens", 1, 2048),
                                 ("timeout_ms", 50, 60000), ("cpu_threads", 1, 32),
                                 ("ram_mib", 128, 1048576), ("gpu_memory_mib", 0, 262144),
                                 ("gpu_fraction_percent", 0, 95), ("gpu_layers", 0, 512)):
            number(raw[field], low, high)
        if raw.get("prefill_tokens", 0) > raw["context_tokens"]:
            raise ValueError("prefill batch exceeds context limit")
        if raw["output_tokens"] >= raw["context_tokens"]:
            raise ValueError("no room for prompt tokens")
        if raw["gpu_device"] is not None:
            number(raw["gpu_device"], 0, 31)
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class FilePin:
    path: str
    role: str
    sha256: str
    size: int

    @classmethod
    def parse(cls, raw):
        object_fields(raw, "path role sha256 size")
        path = checked_path(raw["path"])
        if PurePosixPath(path).suffix not in _ALLOWED_SUFFIX or raw["role"] not in _ROLES:
            raise ValueError("unsupported bundle file")
        if not isinstance(raw["sha256"], str) or not _SHA.fullmatch(raw["sha256"]):
            raise ValueError("invalid bundle file digest")
        number(raw["size"], 1, 2**40)
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Manifest:
    model_id: str
    revision: str
    engine: str
    target: str
    model_path: str
    capabilities: tuple[str, ...]
    purposes: tuple[str, ...]
    packages: tuple[tuple[str, str], ...]
    license_id: str
    license_review: str
    quantization: str
    files: tuple[FilePin, ...]
    limits: Limits
    wire: bytes

    @property
    def digest(self):
        return "sha256:" + sha256(self.wire).hexdigest()

    @classmethod
    def parse(cls, raw):
        object_fields(raw, "schema_version model_id revision engine target model_path capabilities purposes packages license_id license_review quantization files limits")
        require_version(raw["schema_version"])
        for key in ("model_id", "revision", "license_id", "license_review", "quantization"):
            opaque_id(raw[key], key)
        engine, target = raw["engine"], raw["target"]
        if not isinstance(engine, str) or engine not in ENGINES or target not in ENGINES[engine][0]:
            raise ValueError("unsupported engine and hardware pairing")
        _, offered, required = ENGINES[engine]
        capabilities = ids(raw["capabilities"], offered=offered)
        purposes = ids(raw["purposes"])
        packages = raw["packages"]
        if (not isinstance(packages, dict) or not required <= packages.keys() or len(packages) > 24
                or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k) or not isinstance(v, str)
                       or not re.fullmatch(r"[A-Za-z0-9.+!_-]{1,64}", v) for k, v in packages.items())):
            raise ValueError("exact installed package versions required")
        if not isinstance(raw["files"], list) or not 1 <= len(raw["files"]) <= 512:
            raise ValueError("invalid bundle inventory")
        files = tuple(FilePin.parse(item) for item in raw["files"])
        if len({item.path for item in files}) != len(files):
            raise ValueError("duplicate bundle file")
        roles = {item.role for item in files}
        expect = {"weights", "license"}
        if engine == "fixture":
            expect = {"fixture", "license"}
        elif engine != "llama.cpp":
            expect.add("tokenizer")
        if not expect <= roles:
            raise ValueError("incomplete bundle inventory")
        path = checked_path(raw["model_path"], directory=engine != "llama.cpp")
        if engine == "llama.cpp":
            # GGUF embeds the tokenizer. A tokenizer pin may be the same GGUF via its weights role.
            if not any(item.path == path and item.role == "weights" and path.endswith(".gguf") for item in files):
                raise ValueError("llama.cpp requires pinned GGUF weights")
        elif path != "." and not any(item.path.startswith(path + "/") for item in files):
            raise ValueError("unlisted model directory")
        if engine not in {"fixture", "llama.cpp"} and any(
                item.role == "weights" and not item.path.endswith(".safetensors") for item in files):
            raise ValueError("only pinned safetensors weights are supported")
        limits = Limits.parse(raw["limits"])
        if limits.prefill_tokens is not None and engine not in {"llama.cpp", "mlx"}:
            raise ValueError("prefill batches require llama.cpp or MLX")
        if limits.kv_cache_bits is not None and engine != "mlx":
            raise ValueError("KV quantization requires MLX")
        if target == "cpu" and any((limits.gpu_device is not None, limits.gpu_memory_mib,
                                    limits.gpu_fraction_percent, limits.gpu_layers)):
            raise ValueError("CPU profiles cannot request GPU resources")
        if target == "nvidia" and limits.gpu_device is None:
            raise ValueError("NVIDIA profiles require one device")
        if target == "apple_silicon" and limits.gpu_device is not None:
            raise ValueError("Apple profiles use the local unified-memory device")
        if target != "cpu":
            if engine == "llama.cpp":
                if not limits.gpu_layers or limits.gpu_memory_mib or limits.gpu_fraction_percent:
                    raise ValueError("llama.cpp supports an explicit offload layer budget")
            elif engine == "mlx":
                if not limits.gpu_memory_mib or limits.gpu_layers or limits.gpu_fraction_percent:
                    raise ValueError("MLX requires a unified-memory allocator budget")
            elif not limits.gpu_fraction_percent or limits.gpu_memory_mib or limits.gpu_layers:
                raise ValueError("CUDA adapter requires an explicit memory fraction")
        return cls(raw["model_id"], raw["revision"], engine, target, path, capabilities, purposes,
                   tuple(sorted(packages.items())), raw["license_id"], raw["license_review"],
                   raw["quantization"], files, limits, canonical(raw))

    def preflight(self) -> str:
        system = platform.system()
        if system not in {"Linux", "Darwin"}:
            return "host_unsupported"
        if self.target == "apple_silicon" and (system, platform.machine()) != ("Darwin", "arm64"):
            return "host_unsupported"
        if self.target == "nvidia" and (system != "Linux" or not Path("/dev/nvidiactl").is_char_device()):
            return "host_unsupported"
        try:
            if any(version(package) != pin for package, pin in self.packages):
                return "runtime_version_mismatch"
        except PackageNotFoundError:
            return "runtime_missing"
        return "preflight_passed"


def read_manifest(path: Path) -> Manifest:
    from .wire import decode
    with path.open("rb") as file:
        return Manifest.parse(decode(file.read(MAX_MANIFEST + 1), MAX_MANIFEST))


def _stamp(path: Path):
    item = path.lstat()
    return item.st_dev, item.st_ino, item.st_mode, item.st_size, item.st_mtime_ns, item.st_ctime_ns


class Bundle:
    """Verify a private read-only artifact directory before dispatching any inference."""

    def __init__(self, root: Path, manifest: Manifest, approved_digest: str):
        if manifest.digest != approved_digest:
            raise PermissionError("bundle lacks current owner approval")
        self.root = root.absolute()
        if self.root.resolve() != self.root or not self.root.is_dir():
            raise ValueError("bundle must be a real local directory")
        self.manifest = manifest
        self.stamps = self._inventory()
        for pin in manifest.files:
            with (self.root / pin.path).open("rb") as file:
                if self.stamps[pin.path][3] != pin.size or file_digest(file, "sha256").hexdigest() != pin.sha256:
                    raise ValueError("bundle content does not match approval")
        if not self.unchanged():
            raise ValueError("bundle changed during verification")

    def _inventory(self):
        stamps = {".": _stamp(self.root)}
        pending = [self.root]
        pins = {item.path for item in self.manifest.files}
        directories = {str(parent) for path in pins for parent in PurePosixPath(path).parents}
        while pending:
            for path in pending.pop().iterdir():
                key = path.relative_to(self.root).as_posix()
                details = _stamp(path)
                if key in directories and stat.S_ISDIR(details[2]):
                    pending.append(path)
                elif key not in pins or not stat.S_ISREG(details[2]):
                    raise ValueError("unlisted or unsupported bundle entry")
                stamps[key] = details
        if not pins <= stamps.keys():
            raise ValueError("missing pinned artifact")
        return stamps

    def unchanged(self):
        try:
            return self._inventory() == self.stamps
        except (OSError, ValueError):
            return False
