"""Operator CLI for private local inference brokers."""
from argparse import ArgumentParser
import json
from pathlib import Path
import signal

from .broker import Broker
from .client import health
from .manifest import Bundle, read_manifest


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    for flag in ("manifest", "bundle", "approval", "socket"):
        serve.add_argument(f"--{flag}", type=Path, required=True)
    serve.add_argument("--queue", type=int, default=0)
    serve.add_argument("--enable", action="store_true")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--manifest", type=Path, required=True)
    diagnose = commands.add_parser("health")
    diagnose.add_argument("--socket", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "health":
            result = health(args.socket)
        else:
            manifest = read_manifest(args.manifest)
            if args.command == "serve":
                def approval():
                    with args.approval.open("rb") as file:
                        return file.read(160).decode("ascii").strip()

                bundle = Bundle(args.bundle, manifest, approval())
                with Broker(args.socket, bundle, enabled=lambda: args.enable,
                            approved=lambda digest: approval() == digest, queue=args.queue) as broker:
                    previous = signal.signal(signal.SIGTERM, lambda *_: broker.stopped.set())
                    try:
                        broker.serve()
                    finally:
                        signal.signal(signal.SIGTERM, previous)
                return 0
            result = {"model_digest": manifest.digest, "status": manifest.preflight(),
                      "engine": manifest.engine, "target": manifest.target,
                      "capabilities": list(manifest.capabilities), "inference_tested": False}
        print(json.dumps(result, sort_keys=True))
        return int(result.get("status") != "preflight_passed")
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print('{"status":"configuration_or_broker_unavailable"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
