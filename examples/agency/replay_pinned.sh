#!/usr/bin/env bash
# Rehearse committed, synthetic fixtures with local Git objects and Python.
set -euo pipefail

root=$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

archive() {
    git -C "$root" archive "$@" | tar -xf - -C "$scratch"
}

archive HEAD src examples/agency
archive 5156073d612ce29305d1ed3ba4f2018978733aa6 src/vjstv/agency/policy.py
archive 750089170cf5c3577300524afbf8f3c124f9f102 \
    src/vjstv/agency/{roster,calendar}.py tests/test_talent_{roster,calendar}.py tests/fixtures/talent
archive cae22313fafd4fd73e2b25d5fa18609d8f89e62f \
    src/vjstv/agency/{briefs,opportunities}.py evals/agency/opportunity{_replay.py,-sources.v1.json}
archive b95863e5c840f850683687df12d832dd8ff2b380 \
    src/vjstv/agency/{matching,team_matching}.py evals/agency/matching{_replay.py,-cases.v1.json}
archive 92f968f25f7948a730727b02d19c44654abde85e \
    src/vjstv/partnerships/{brands,brand_adapters,clearance}.py tests/test_brand_{prospects,clearance}.py
archive ec2ed5e5ac021b8016b08510bf7e118f1461ddca \
    src/vjstv/partnerships/{inventory,package_adapters,packages}.py tests/test_sponsor_{inventory,packages}.py \
    tests/fixtures/partnerships/{inventory,package-pricing}.v1.json evals/agency/sponsorship_integration.py
archive 706e157ab4322cb9ed791b8b029cb26a952ed992 \
    src/vjstv/programming/curation.py tests/test_editorial_programming.py tests/fixtures/programming/editorial-day.v1.json
archive 47b64cd51a62f1ab248c4d96b82443223f49b8ca src/vjstv/{broadcast,broadcast_qos}.py
archive 26f3751ce2b245f11e22ceda23aca454d67ba19f \
    src/vjstv/partnerships/{delivery,delivery_adapters,delivery_remedies}.py tests/test_sponsor_delivery.py \
    evals/broadcast/sponsor_delivery_integration.py
archive a2e484530649ed03982a10fc64980aa3816524ad \
    src/vjstv/commercial tests/fixtures/commercial/unit-economics.v1.json

case "${1:-}" in
    "") module=examples.agency.pinned_rehearsal ;;
    --pilot)
        module=examples.agency.pilot
        shift
        archive 51f7e678926075acf6bd0913ce47fa70835b280e src/vjstv/agency/{projects,project_proposals,project_adapters}.py
        ;;
    *) printf '%s\n' 'usage: replay_pinned.sh [--pilot [pilot options]]' >&2; exit 2 ;;
esac

cd "$scratch"
export PYTHONPATH="$scratch/src:$scratch/tests"
exec_python="${PYTHON:-python3.12}"
"$exec_python" -s -m "$module" "$@"
