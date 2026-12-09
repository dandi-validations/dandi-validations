#!/bin/bash
# End-to-end test of one validation job, without GitHub or GHCR.
#
# Builds the dandi-validation image locally with Docker (tagged by its version code) and converts
# it to a SIF with Apptainer. Then it runs one job exactly as the Validate workflow does.
#
# For Dandiset 000006, the example of tests/, that is tests/test_expected_output.py's container
# test. It runs the job against local stand-ins for GitHub and compares the repository with
# tests/expected_output, branch by branch. The normalized repository is left in
# WORK_DIRECTORY/actual, and the logs that test only shows are printed in collapsed groups.
#
# For any other Dandiset, it creates the repository from the template in a local bare "remote" and
# runs `dandi-validations run ... --push origin` on the archive's current manifest. Then it checks
# that the capsule succeeded, that every asset was streamed, and that a second run skips.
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
PINS="${REPOSITORY_ROOT}/src/dandi_validations/pipeline.json"

read_pin() {
    python -c 'import functools, json, sys; print(functools.reduce(dict.get, sys.argv[2].split("."), json.load(open(sys.argv[1]))))' "$PINS" "$1"
}
IMAGE="$(read_pin container.image)"
CODE="$(read_pin container.version)"
NAME="$(read_pin container.name)"
# The capsule's branch: the version code, then the version of dandi-validations.
TAG="$(python -c 'from dandi_validations import load_pipeline; print(load_pipeline().tag)')"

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
# The image is not in a registry, so record its local ID as its digest.
DANDI_VALIDATIONS_IMAGE_DIGEST="$(docker image inspect --format '{{.Id}}' "${IMAGE}:${CODE}" 2> /dev/null)" \
    || DANDI_VALIDATIONS_IMAGE_DIGEST="sha256:local"
export DANDI_VALIDATIONS_IMAGE_DIGEST

if [ -d "${REPOSITORY_ROOT}/tests/example_dandiset/${DANDISET_ID}" ]; then
    ACTUAL="${WORK_DIRECTORY}/actual"
    rm -rf "$ACTUAL"
    cd "$REPOSITORY_ROOT"
    status=0
    DANDI_VALIDATIONS_ACTUAL_OUTPUT="$ACTUAL" python -m pytest -m container -v -rs tests/test_expected_output.py \
        | tee "${WORK_DIRECTORY}/pytest.log" || status=$?
    # The test pins the version of dandi-validations, so the capsule's branch is not ${TAG} here.
    for log in "${ACTUAL}"/*/logs/*; do
        [ -f "$log" ] || continue
        echo "::group::logs/$(basename "$log")"
        cat "$log"
        echo "::endgroup::"
    done
    # The test skips without the image, which must not pass for a run.
    if [ "$status" -ne 0 ] || ! grep -q " 1 passed" "${WORK_DIRECTORY}/pytest.log"; then
        echo "End-to-end test failed." >&2
        exit 1
    fi
    echo "End-to-end test passed."
    exit 0
fi

REMOTE="${WORK_DIRECTORY}/remotes/${DANDISET_ID}.git"
CLONE="${WORK_DIRECTORY}/runner/${DANDISET_ID}"
rm -rf "$REMOTE" "$CLONE" "${WORK_DIRECTORY}/sync"
mkdir -p "$(dirname "$REMOTE")" "${WORK_DIRECTORY}/sync"
git init --quiet --bare -b main "$REMOTE"
python - "$DANDISET_ID" "$REMOTE" "${WORK_DIRECTORY}/sync" <<'EOF'
import pathlib, sys
from dandi_validations import sync_repository

dandiset_id, remote, work = sys.argv[1:]
sync_repository(dandiset_id=dandiset_id, remote_url=f"file://{remote}", codebase_ref="main", work_directory=pathlib.Path(work))
EOF
git clone --quiet "$REMOTE" "$CLONE"

cd "$CLONE"
dandi-validations run --dandiset "$DANDISET_ID" --push origin --timeout 60

python - "$IMAGE" "$CODE" "$TAG" "$DANDI_VALIDATIONS_IMAGE_DIGEST" "$REMOTE" "$DANDISET_ID" <<'EOF'
import json, pathlib, subprocess, sys

from dandi_validations import capsule_row, read_provenance

image, code, tag, digest, remote, dandiset_id = sys.argv[1:]


def git(*arguments):
    return subprocess.run(["git", "-C", remote, *arguments], capture_output=True, text=True, check=True).stdout


name = f"pipeline-dandi+validate_tag-{tag}"
submodule_path = f"capsules/{name}"
# main: the derivative dataset, the capsule's submodule pinned to its branch, and a second one in
# latest/, pinned to the run that succeeded.
pinned = ["160000", "commit", git("rev-parse", tag).strip()]
assert git("ls-tree", "main", submodule_path).split()[:3] == pinned
assert git("ls-tree", "main", f"latest/{name}").split()[:3] == pinned
assert f"branch = {tag}" in git("show", "main:.gitmodules")
assert json.loads(git("show", "main:dataset_description.json"))["DatasetType"] == "derivative"
# The branch named by the capsule's tag: the capsule at its root (a study dataset), its image's
# registration and its run record.
files = set(git("ls-tree", "-r", "--name-only", tag).split())
dataset = f"sourcedata/{dandiset_id}"
assert {"envs/dandi-validation/image", "code/submit.sh", "sourcedata/assets.jsonld", f"{dataset}/dandiset.yaml"} <= files
assert {"derivatives/validation.jsonl", "derivatives/validation_summary.txt"} <= files
assert {"logs/duct_info.json", "logs/container_versions.json", "logs/run.json", "logs/submit.log"} <= files
assert not any(path.startswith("pipeline-") for path in files), files
assert json.loads(git("show", f"{tag}:dataset_description.json"))["DatasetType"] == "study"
assert "[DATALAD RUNCMD]" in git("log", "--format=%s", tag)
capsule = pathlib.Path.cwd() / submodule_path
provenance = read_provenance(capsule)
# sourcedata/ holds the run's input, the manifest, and the dataset the run minted from it, with a
# link to the annexed key of every asset the manifest lists.
assert git("ls-tree", tag, "sourcedata/assets.jsonld").startswith("120000 ")
links = [line for line in git("ls-tree", "-r", tag, dataset).splitlines() if line.startswith("120000 ")]
manifest = json.loads((capsule / "sourcedata" / "assets.jsonld").read_text())
assert len(links) == len(manifest) == provenance["assets"], (len(links), len(manifest), provenance["assets"])
assert provenance["image"] == f"{image}:{code}" and provenance["image_digest"] == digest, provenance
# The git-annex branch records where the manifest's version, and every file validated, download from.
manifest_url = provenance["sourcedata"]["manifest_url"]
assert "?versionId=" in manifest_url, manifest_url
recorded = git("log", "--patch", "git-annex")
blobs = [url for asset in manifest for url in asset["contentUrl"] if "/blobs/" in url]
assert [url for url in [manifest_url, *blobs] if url not in recorded] == []
row = capsule_row(capsule)
assert row["status"] == "successful", row
assert row["files_streamed"] == row["assets"], (row["files_streamed"], row["assets"])
assert row["files_missing_content"] == 0, row
print(json.dumps({key: row[key] for key in ("total_results", "critical", "error", "warning", "hint", "info")}, indent=2))
EOF

git -C "$REMOTE" log --oneline main | head -n 5
git -C "$REMOTE" log --oneline "$TAG" | head -n 5

# A second run finds the successful capsule and does nothing.
dandi-validations run --dandiset "$DANDISET_ID" --push origin 2>&1 | grep -q "already validated"
echo "End-to-end test passed."
