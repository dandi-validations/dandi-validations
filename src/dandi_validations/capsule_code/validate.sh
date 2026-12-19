#!/bin/bash
# Validate a Dandiset by streaming, following the recipe at the top of dandi/dandi-cli#1956.
#
# This is the whole operation of a DANDI Validations capsule. It runs INSIDE the
# dandi-validation image: generic-stamped-capsule runs it with `datalad containers-run`, wrapped in
# duct, with the Dandiset's dataset as its input. That dataset was minted beforehand, in a run of
# its own, from the Dandiset's S3 manifest: each asset is annexed by its key, with the URL of its
# blob, and nothing is downloaded but its dandiset.yaml, by which dandi validate finds its root.
#
# Usage: validate.sh DANDISET_DIRECTORY PARAMETERS_FILE VERSION_CODE
#
#   1. Record the image's software in logs/container_versions.json, and refuse to go on unless its
#      six validators make up VERSION_CODE, the image's tag.
#   2. Run `dandi validate --missing-file-content=stream` on the Dandiset, so that the
#      content-dependent validators (pynwb, nwbinspector) read only what they need, straight from S3.
#   3. Write the results (JSON Lines, as dandi validate writes them) to derivatives/, with a gzipped
#      copy of them, and dandi validate's --summary of them: the counts by severity, validator and
#      standard. Results over GitHub's 100 MiB limit for a file are written gzipped only.
#
# `dandi validate` exits 1 whenever it reports an error-level issue, which is a successful
# validation here. It writes --output only once every file has been validated, so the presence of
# that file is what marks a completed run; anything else exits non-zero, and the framework then
# discards derivatives/, which leaves the capsule failed.

set -euo pipefail

DANDISET_DIRECTORY="$1"
PARAMETERS_FILE="$2"
VERSION_CODE="$3"

RESULTS_FILE="derivatives/validation.jsonl"
SUMMARY_OUTPUT="derivatives/summary_output.txt"
# GitHub refuses any file over 100 MiB.
FILE_SIZE_LIMIT=104857600

# Apptainer binds the host's home directory, and the image's Python would otherwise also import
# what the host's user installed there.
export PYTHONNOUSERSITE=1
export DANDI_NO_ET=1

parameter() {
    python -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$PARAMETERS_FILE" "$1"
}
MISSING_FILE_CONTENT="$(parameter missing_file_content)"
JOBS="$(parameter jobs)"
MIN_SEVERITY="$(parameter min_severity)"

echo "=== dandi-validation image ==="
mkdir -p logs
dandi-validation-versions > logs/container_versions.json
# The version code, as dandi-validations forms it: each validator's letter, then its release.
image_version_code="$(python - logs/container_versions.json <<'EOF'
import json
import sys

LETTERS = {"dandi": "d", "dandischema": "s", "nwbinspector": "n", "pynwb": "p", "hdmf": "h", "bids-validator-deno": "b"}
versions = json.load(open(sys.argv[1]))["validator_versions"]
print("".join(f"{letter}{versions[name].split('+', 1)[0]}" for name, letter in LETTERS.items()))
EOF
)"
if [ "$image_version_code" != "$VERSION_CODE" ]; then
    echo "The image's validators make up version code ${image_version_code}, not ${VERSION_CODE}." >&2
    exit 1
fi
echo "Version code ${image_version_code}"

echo "=== Validating ${DANDISET_DIRECTORY} (--missing-file-content=${MISSING_FILE_CONTENT}, -J ${JOBS}) ==="
mkdir -p derivatives
validate_status=0
dandi validate \
    --missing-file-content="$MISSING_FILE_CONTENT" \
    --jobs "$JOBS" \
    --min-severity "$MIN_SEVERITY" \
    --format json_lines \
    --output "$RESULTS_FILE" \
    --summary \
    "$DANDISET_DIRECTORY" \
    || validate_status=$?
echo "dandi validate exited with ${validate_status}"
if [ ! -f "$RESULTS_FILE" ] || [ "$validate_status" -gt 1 ]; then
    echo "dandi validate did not complete; no results are recorded." >&2
    exit $(( validate_status == 0 ? 1 : validate_status ))
fi

echo "=== Summarizing results ==="
# Reloaded with --summary, dandi validate prints the summary last, after the results rendered as
# text, of which --max-per-group 0 shows none. Only the summary is kept.
summary_status=0
dandi validate --load "$RESULTS_FILE" --min-severity "$MIN_SEVERITY" --max-per-group 0 --summary \
    > "$SUMMARY_OUTPUT" || summary_status=$?
if [ "$summary_status" -gt 1 ]; then
    echo "dandi validate could not summarize the results (exit code ${summary_status})." >&2
    exit "$summary_status"
fi
sed -n '/^--- Validation Summary ---$/,$p' "$SUMMARY_OUTPUT" > derivatives/validation_summary.txt
rm -f "$SUMMARY_OUTPUT"

echo "=== Writing results ==="
# The results are kept uncompressed, so that they can be read on GitHub. validation.jsonl.gz beside
# them is what programs download: GitHub serves a gzipped file as it is. The copy records neither
# the file's name nor a time, so the same results always give the same copy.
python - "$RESULTS_FILE" "${RESULTS_FILE}.gz" <<'EOF'
import gzip
import shutil
import sys

with open(sys.argv[1], "rb") as source, open(sys.argv[2], "wb") as raw:
    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=0) as compressed:
        shutil.copyfileobj(source, compressed)
EOF
results_bytes="$(stat -c %s "$RESULTS_FILE")"
gzipped_bytes="$(stat -c %s "${RESULTS_FILE}.gz")"
if [ "$gzipped_bytes" -ge "$FILE_SIZE_LIMIT" ]; then
    echo "The results (${results_bytes} bytes, ${gzipped_bytes} gzipped) exceed GitHub's 100 MiB limit for a file even gzipped; they are not recorded." >&2
    exit 3
fi
if [ "$results_bytes" -ge "$FILE_SIZE_LIMIT" ]; then
    echo "The results (${results_bytes} bytes) exceed GitHub's 100 MiB limit for a file; they are recorded gzipped only (${gzipped_bytes} bytes)."
    rm -f "$RESULTS_FILE"
fi
