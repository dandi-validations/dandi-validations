#!/bin/bash
# End-to-end tests of a validation job, without GitHub.
#
# Builds the dandi-validation image that pipeline.json pins locally with Docker (tagged by its
# version code) and converts it to a SIF with Apptainer. Unless that is the image the expected
# repositories are frozen with (EXAMPLE_VERSION_CODE of tests/conftest.py), it also pulls the SIF of
# that one from GHCR, where it is published. Then it runs the tests that need them, each of which
# runs one job exactly as the Validate workflow does, against local stand-ins for GitHub.
#
# - tests/test_expected_output.py runs a job with the frozen image on the frozen manifest of each
#   example of tests/, Dandiset 000006 and Dandiset 000027, which adds a step of its own, and
#   compares each repository with tests/expected_repository_1 and tests/expected_repository_2,
#   branch by branch. A new image changes neither. The normalized repositories are left in
#   WORK_DIRECTORY/actual, and the logs that test only shows are printed in collapsed groups.
#   It also clones the first capsule and runs it again with its code/run.sh, for the same results.
# - tests/test_live_dandiset.py runs the job with the pinned image on the archive's current
#   manifest of DANDISET_ID, which may be any public Dandiset. It checks that the capsule
#   succeeded, that every asset was streamed and recorded, and that a second run skips.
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
    bash "${REPOSITORY_ROOT}/scripts/build_image.sh" "${IMAGE}:${CODE}"
    apptainer build --force "$SIF" "docker-daemon://${IMAGE}:${CODE}"
fi
# The pinned image need not be published yet. The tests give every image's digest a fixed stand-in.

# The frozen image is published, so it is pulled as it was published, the same SIF as its release.
FROZEN_CODE="$(cd "$REPOSITORY_ROOT" && python -c 'from tests.conftest import EXAMPLE_VERSION_CODE; print(EXAMPLE_VERSION_CODE)')"
FROZEN_SIF="${DANDI_VALIDATIONS_IMAGE_CACHE}/${NAME}_${FROZEN_CODE}.sif"
if [ ! -s "$FROZEN_SIF" ]; then
    apptainer pull --force "${FROZEN_SIF}.partial" "oras://${IMAGE}:sif-${FROZEN_CODE}"
    mv "${FROZEN_SIF}.partial" "$FROZEN_SIF"
fi

ACTUAL="${WORK_DIRECTORY}/actual"
rm -rf "$ACTUAL"
cd "$REPOSITORY_ROOT"
status=0
DANDI_VALIDATIONS_ACTUAL_OUTPUT="$ACTUAL" DANDI_VALIDATIONS_LIVE_DANDISET="$DANDISET_ID" \
    python -m pytest -m container -v -rs tests/test_expected_output.py tests/test_live_dandiset.py \
    | tee "${WORK_DIRECTORY}/pytest.log" || status=$?
for log in "${ACTUAL}"/*/*/logs/* "${ACTUAL}"/*/*/logs/*/*; do
    [ -f "$log" ] || continue
    echo "::group::${log#"${ACTUAL}/"}"
    cat "$log"
    echo "::endgroup::"
done
# The four tests skip without the image, which must not pass for a run.
if [ "$status" -ne 0 ] || ! grep -q " 4 passed" "${WORK_DIRECTORY}/pytest.log"; then
    echo "End-to-end tests failed." >&2
    exit 1
fi
echo "End-to-end tests passed."
