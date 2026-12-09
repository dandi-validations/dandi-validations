#!/bin/bash
# End-to-end tests of a validation job, without GitHub or GHCR.
#
# Builds the dandi-validation image locally with Docker (tagged by its version code) and converts
# it to a SIF with Apptainer. Then it runs the tests that need them, each of which runs one job
# exactly as the Validate workflow does, against local stand-ins for GitHub.
#
# - tests/test_expected_output.py runs the job on the frozen manifest of Dandiset 000006, the
#   example of tests/, and compares the repository with tests/expected_output, branch by branch.
#   The normalized repository is left in WORK_DIRECTORY/actual, and the logs that test only shows
#   are printed in collapsed groups.
# - tests/test_live_dandiset.py runs the job on the archive's current manifest of DANDISET_ID,
#   which may be any public Dandiset. It checks that the capsule succeeded, that every asset was
#   streamed and recorded, and that a second run skips.
#
# Needs: docker, apptainer, and this package installed (`pip install ".[test]"`), which brings
# datalad, datalad-container, git-annex and con-duct.
#
# Usage: scripts/e2e_local.sh [DANDISET_ID] [WORK_DIRECTORY]

set -euo pipefail

DANDISET_ID="${1:-000006}"
WORK_DIRECTORY="$(realpath -m "${2:-$(mktemp -d -t dandi-validations-e2e-XXXXXX)}")"
REPOSITORY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER_DIRECTORY="${REPOSITORY_ROOT}/containers/dandi-validation"

# The pins as the installed package reads them.
pins="$(python -c 'from dandi_validations import load_pipeline; p = load_pipeline(); print(p.container_image, p.version_code, p.container_name)')"
read -r IMAGE CODE NAME <<< "$pins"

LOCKED_CODE="$(dandi-validations version-code --lock "${CONTAINER_DIRECTORY}/pixi.lock")"
if [ "$LOCKED_CODE" != "$CODE" ]; then
    echo "pixi.lock makes version code ${LOCKED_CODE}, but pipeline.json pins ${CODE}." >&2
    exit 1
fi

mkdir -p "$WORK_DIRECTORY"
echo "Working in ${WORK_DIRECTORY} on ${IMAGE}:${CODE}"

export DANDI_VALIDATIONS_IMAGE_CACHE="${WORK_DIRECTORY}/images"
mkdir -p "$DANDI_VALIDATIONS_IMAGE_CACHE"
SIF="${DANDI_VALIDATIONS_IMAGE_CACHE}/${NAME}_${CODE}.sif"
if [ ! -s "$SIF" ]; then
    docker build --tag "${IMAGE}:${CODE}" "$CONTAINER_DIRECTORY"
    apptainer build --force "$SIF" "docker-daemon://${IMAGE}:${CODE}"
fi
# The image is not in a registry. The tests give its digest a fixed stand-in.

ACTUAL="${WORK_DIRECTORY}/actual"
rm -rf "$ACTUAL"
cd "$REPOSITORY_ROOT"
status=0
DANDI_VALIDATIONS_ACTUAL_OUTPUT="$ACTUAL" DANDI_VALIDATIONS_LIVE_DANDISET="$DANDISET_ID" \
    python -m pytest -m container -v -rs tests/test_expected_output.py tests/test_live_dandiset.py \
    | tee "${WORK_DIRECTORY}/pytest.log" || status=$?
for log in "${ACTUAL}"/*/logs/*; do
    [ -f "$log" ] || continue
    echo "::group::logs/$(basename "$log")"
    cat "$log"
    echo "::endgroup::"
done
# Both tests skip without the image, which must not pass for a run.
if [ "$status" -ne 0 ] || ! grep -q " 2 passed" "${WORK_DIRECTORY}/pytest.log"; then
    echo "End-to-end tests failed." >&2
    exit 1
fi
echo "End-to-end tests passed."
