"""Rehearse a reviewed patch in an isolated worker using a synthetic Git repository."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from vjstv.sandbox.runner import FixtureCase, FixturePlan, FixtureRunner
from vjstv.sandbox.snapshot import SourceSnapshot
from vjstv.sandbox.tools import Edit, ProposePatch, ReadSource, RepositoryBroker, RunFixture, SearchSources, Tool


_GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "Synthetic Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Synthetic Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def _git(executable: str, root: Path, *args: str) -> bytes:
    return subprocess.run(
        [executable, "--no-pager", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
        cwd=root, env=_GIT_ENV, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=5,
    ).stdout


def rehearse() -> dict:
    executable = shutil.which("git")
    if executable is None:
        raise RuntimeError("Git is required for the synthetic repository demo")
    fixture = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "sandbox_repo" / "playback.py"
    with TemporaryDirectory(prefix="vjstv-synthetic-repo-") as temporary:
        root = Path(temporary)
        (root / "playback.py").write_bytes(fixture.read_bytes())
        _git(executable, root, "init", "--quiet", "--initial-branch=main", "--template=")
        _git(executable, root, "add", "--", "playback.py")
        _git(executable, root, "commit", "--quiet", "-m", "Synthetic playback fixture")
        commit = _git(executable, root, "rev-parse", "HEAD").decode().strip()
        original = _git(executable, root, "show", f"{commit}:playback.py")
        snapshot = SourceSnapshot.capture(root, commit, {"playback.py": sha256(original).hexdigest()})

        plan = FixturePlan("playback-scope", "playback.py", "is_live", (
            FixtureCase((True, False), False), FixtureCase((True, True), True), FixtureCase((False, True), False),
        ))
        broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.READ, Tool.SEARCH, Tool.PROPOSE, Tool.RUN_FIXTURE}),
                                  editable_paths=frozenset({"playback.py"}), fixtures=FixtureRunner((plan,)))
        baseline = broker.dispatch(RunFixture(plan.fixture_id))
        [match] = broker.dispatch(SearchSources("return heartbeat_fresh"))["matches"]
        excerpt = broker.dispatch(ReadSource(match["path"]))
        replacement = excerpt["text"].replace("return heartbeat_fresh", "return heartbeat_fresh and frames_advanced")
        patch = broker.dispatch(ProposePatch((Edit(match["path"], excerpt["file_sha256"], replacement),)))
        patched = broker.dispatch(RunFixture(plan.fixture_id, patch["proposal_id"]))
        clean = not _git(executable, root, "status", "--porcelain", "--untracked-files=all")
        return {
            "source": {"commit": commit, "path": match["path"], "line": match["line"],
                       "file_sha256": match["file_sha256"]},
            "baseline": baseline, "proposal": patch, "patched": patched, "source_checkout_clean": clean,
        }


def main() -> int:
    report = rehearse()
    print(json.dumps(report, indent=2))
    passed = (report["baseline"]["cause"] == "fixture_assertion_failed" and report["patched"]["status"] == "passed"
              and report["source_checkout_clean"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
