#!/usr/bin/env bash
# Stage pinned Git objects before scoring. The scoring process itself is offline.
set -euo pipefail

root=$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
archive() {
    git -C "$root" archive "$@" | tar -xf - -C "$scratch"
}

archive HEAD src evals/qualification tests/test_inference_broker.py
archive b3e57f02c3e6f23338dc29006a769a51efc1b88c src/vjstv/{evaluation,evaluation_data}.py
archive 8fb3860c4b1af5703662ba66a79bad152a0875ba src/vjstv/agency/{agent,agent_contracts,agent_adapters}.py
archive 8ad034206fd3ee141f3693fe78d0bd5d1edbb5c8 examples/agency/{pinned_rehearsal,rehearsal}.py
archive 5156073d612ce29305d1ed3ba4f2018978733aa6 src/vjstv/agency/policy.py
archive 750089170cf5c3577300524afbf8f3c124f9f102 \
    src/vjstv/agency/{roster,calendar}.py tests/test_talent_calendar.py tests/fixtures/talent/calendars.v1.json
archive cae22313fafd4fd73e2b25d5fa18609d8f89e62f src/vjstv/agency/{opportunities,briefs}.py
archive b95863e5c840f850683687df12d832dd8ff2b380 \
    src/vjstv/agency/{matching,team_matching}.py evals/agency/matching_replay.py
archive 92f968f25f7948a730727b02d19c44654abde85e \
    src/vjstv/partnerships/{brands,brand_adapters,clearance}.py tests/test_brand_{prospects,clearance}.py
archive ec2ed5e5ac021b8016b08510bf7e118f1461ddca src/vjstv/partnerships/inventory.py tests/test_sponsor_inventory.py
archive 26f3751ce2b245f11e22ceda23aca454d67ba19f \
    src/vjstv/partnerships/{delivery,delivery_remedies}.py tests/test_sponsor_delivery.py
archive a2e484530649ed03982a10fc64980aa3816524ad src/vjstv/commercial tests/fixtures/commercial/unit-economics.v1.json

cd "$scratch"
export PYTHONPATH="$scratch/src:$scratch/tests"
export QUALIFICATION_CODE_REVISION
QUALIFICATION_CODE_REVISION=$(git -C "$root" rev-parse HEAD)
if [[ "${1:-}" == "--test" ]]; then
    "${PYTHON:-python3.12}" -s -m unittest -v evals.qualification.test_agency
    exit
fi
"${PYTHON:-python3.12}" -s -m evals.qualification.agency "$@"
