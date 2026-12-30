"""Measure local canonical parsing and end-to-end verification on the public fixture."""
from collections.abc import Callable
import json
from pathlib import Path
import platform
import shutil
from statistics import median, quantiles
from time import perf_counter_ns

from vjstv.release_policy import ReleaseManifestV2
from vjstv.release_verifier import OpenSSLEd25519Verifier


def measure(operation: Callable, count: int) -> dict:
    operation()
    elapsed = []
    for _ in range(count):
        start = perf_counter_ns()
        if not operation():
            raise RuntimeError("benchmark fixture did not pass verification")
        elapsed.append((perf_counter_ns() - start) / 1_000_000)
    return {"samples": count, "p50_ms": round(median(elapsed), 4),
            "p95_ms": round(quantiles(elapsed, n=20, method="inclusive")[-1], 4)}


def main() -> None:
    project = Path(__file__).resolve().parents[2]
    path = project / "tests" / "fixtures" / "signed_broadcast_release_v2.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    executable = shutil.which("openssl")
    if executable is None:
        raise SystemExit("OpenSSL 3 CLI is required")
    payload = fixture["payload"].encode()
    signature = bytes.fromhex(fixture["signature_hex"])
    signer = fixture["signer_id"]
    verifier = OpenSSLEd25519Verifier(executable, {signer: bytes.fromhex(fixture["public_key_hex"])})
    print(json.dumps({
        "python": platform.python_version(), "platform": f"{platform.system()} {platform.machine()}",
        "parse_and_canonicalize": measure(lambda: ReleaseManifestV2.parse(payload), 2000),
        "verify_with_process_and_temp_files": measure(lambda: verifier.verify(payload, signature, signer), 100),
    }, indent=2))


if __name__ == "__main__":
    main()
