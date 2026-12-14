#!/bin/bash
# Validate a Dandiset by streaming, following the recipe at the top of dandi/dandi-cli#1956.
#
# This script runs INSIDE the dandi-validation image: submit.sh hands it to
# `datalad containers-run`, which executes it through Apptainer and records the run. It is copied
# into every job capsule's code/ directory, so the capsule holds the exact code that ran. Its
# steps that are written in Python are in run_steps.py, which is copied beside it.
#
# Usage: run.sh CAPSULE_DIRECTORY DANDISET_ID PARAMETERS_FILE DANDISET_YAML_URL
#
#   1. Mint a DataLad dataset of the Dandiset in the capsule's sourcedata/DANDISET_ID/, from the
#      archive's S3 manifest, sourcedata/assets.jsonld. Each asset is annexed in the capsule by its
#      SHA-256 key, with the URL of its blob on S3, and nothing is downloaded. An asset whose blob
#      the manifest gives no SHA-256 digest is left out, and reported as an error in step 4. An
#      asset without a blob (e.g., a Zarr asset) cannot be streamed, and fails the run.
#   2. Download the Dandiset's dandiset.yaml into the dataset, from DANDISET_YAML_URL, since
#      dandi validate finds the Dandiset's root by it. `datalad containers-run` records the dataset
#      as an output of the run, and the manifest as its input.
#   3. Run `dandi validate --missing-file-content=stream` on it, so that the content-dependent
#      validators (pynwb, nwbinspector) read only what they need, straight from S3.
#   4. Write the results (JSON Lines, as dandi validate writes them) to the capsule's derivatives/
#      directory, with a gzipped copy of them, and dandi validate's --summary of them: the counts by
#      severity, validator and standard. The summary is also printed to the logs. The results end
#      with one for each file left out in step 1 (DANDI_VALIDATIONS.FILE_SHA256_MISSING). Results
#      over GitHub's 100 MiB limit for a file are written gzipped only.
#
# `dandi validate` exits 1 whenever it reports an error-level issue, which is a successful
# validation here. It writes --output only once every file has been validated, so the
# presence of that file is what marks a completed run; anything else exits non-zero.

set -euo pipefail

CAPSULE_DIRECTORY="$1"
DANDISET_ID="$2"
PARAMETERS_FILE="$3"
DANDISET_YAML_URL="$4"

SOURCEDATA_DIRECTORY="${CAPSULE_DIRECTORY}/sourcedata"
MANIFEST="${SOURCEDATA_DIRECTORY}/assets.jsonld"
INTERMEDIATE_DIRECTORY="${CAPSULE_DIRECTORY}/intermediate"
OUTPUT_DIRECTORY="${CAPSULE_DIRECTORY}/derivatives"
SOURCE_DATASET="${SOURCEDATA_DIRECTORY}/${DANDISET_ID}"
RESULTS_FILE="${INTERMEDIATE_DIRECTORY}/validation.jsonl"
SUMMARY_FILE="${INTERMEDIATE_DIRECTORY}/validation_summary.txt"

RUN_STEPS="$(dirname "${BASH_SOURCE[0]}")/run_steps.py"
run_step() {
    python "$RUN_STEPS" "$@"
}
MISSING_FILE_CONTENT="$(run_step parameter "$PARAMETERS_FILE" missing_file_content)"
JOBS="$(run_step parameter "$PARAMETERS_FILE" jobs)"
MIN_SEVERITY="$(run_step parameter "$PARAMETERS_FILE" min_severity)"

export DANDI_NO_ET=1

rm -rf "$INTERMEDIATE_DIRECTORY" "$OUTPUT_DIRECTORY" "$SOURCE_DATASET"
mkdir -p "$INTERMEDIATE_DIRECTORY"

# Apptainer binds the host's home directory, and with it the host's git configuration (signing
# programs, hooks, ...). git and git-annex run here with a configuration of their own.
export GIT_CONFIG_GLOBAL="${INTERMEDIATE_DIRECTORY}/gitconfig"
export GIT_CONFIG_NOSYSTEM=1
git config --global user.name "dandi-validations"
git config --global user.email "dandi-validations@users.noreply.github.com"
# git-annex in the image cannot use the network (it has no /etc/protocols), and it would probe the
# capsule's git remotes for an annex. They hold none: the content is on S3.
for remote in $(git -C "$CAPSULE_DIRECTORY" remote); do
    git config --global "remote.${remote}.annex-ignore" true
done

echo "=== dandi-validation image ==="
run_step image-versions /opt/dandi-validation/versions.json || echo "(no version record in this image)"

echo "=== Minting the DataLad dataset of Dandiset ${DANDISET_ID} from its S3 manifest ==="
# Each asset that is streamed becomes a flat record of the fields `datalad addurls` needs. The
# files are left unsaved, so that `datalad containers-run` saves them in the run's own commit.
streamed="$(run_step count-streamed "$MANIFEST")"
registered=0
mkdir -p "$SOURCE_DATASET"
if [ "$streamed" -gt 0 ]; then
    run_step addurls-records "$MANIFEST" | datalad addurls -d "$CAPSULE_DIRECTORY" --nosave --exclude-autometa '.*' \
        --key 'et:SHA256-s{size}--{sha256}' \
        - '{url}' "sourcedata/${DANDISET_ID}/{path}"
    # addurls only logs a URL it failed to register, and a file without one cannot be streamed.
    registered="$(git -C "$SOURCE_DATASET" annex find --in=web | wc -l)"
fi
echo "Registered ${registered} of ${streamed} files with their S3 URLs (none downloaded)."
if [ "$registered" -ne "$streamed" ]; then
    echo "Not every file got its S3 URL, so the Dandiset cannot be streamed." >&2
    exit 1
fi
SHA256_MISSING_RESULTS="${INTERMEDIATE_DIRECTORY}/sha256_missing.jsonl"
run_step sha256-missing-results "$MANIFEST" "$SOURCE_DATASET" > "$SHA256_MISSING_RESULTS"
left_out="$(wc -l < "$SHA256_MISSING_RESULTS")"
if [ "$left_out" -gt 0 ]; then
    echo "Left out ${left_out} files that the manifest gives no SHA-256 digest. Each is reported as an error."
fi
# Only dandi validate needs it, to find the Dandiset's root, and it does not read its content.
run_step download "$DANDISET_YAML_URL" "${SOURCE_DATASET}/dandiset.yaml"

echo "=== Validating Dandiset ${DANDISET_ID} (--missing-file-content=${MISSING_FILE_CONTENT}, -J ${JOBS}) ==="
validate_status=0
dandi validate \
    --missing-file-content="$MISSING_FILE_CONTENT" \
    --jobs "$JOBS" \
    --min-severity "$MIN_SEVERITY" \
    --format json_lines \
    --output "$RESULTS_FILE" \
    --summary \
    "$SOURCE_DATASET" \
    || validate_status=$?
echo "dandi validate exited with ${validate_status}"

if [ ! -f "$RESULTS_FILE" ] || [ "$validate_status" -gt 1 ]; then
    echo "dandi validate did not complete; no results are recorded." >&2
    exit $(( validate_status == 0 ? 1 : validate_status ))
fi

# The results of dandi validate's own validation, then one for each file that was left out.
cat "$SHA256_MISSING_RESULTS" >> "$RESULTS_FILE"

echo "=== Summarizing results ==="
# Reloaded with --summary, dandi validate prints the summary last, after the results rendered as
# text, of which --max-per-group 0 shows none. Only the summary is kept.
summary_status=0
dandi validate \
    --load "$RESULTS_FILE" \
    --min-severity "$MIN_SEVERITY" \
    --max-per-group 0 \
    --summary \
    > "${INTERMEDIATE_DIRECTORY}/summary_output.txt" \
    || summary_status=$?
if [ "$summary_status" -gt 1 ]; then
    echo "dandi validate could not summarize the results (exit code ${summary_status})." >&2
    exit "$summary_status"
fi
sed -n '/^--- Validation Summary ---$/,$p' "${INTERMEDIATE_DIRECTORY}/summary_output.txt" > "$SUMMARY_FILE"

echo "=== Writing results ==="
# The results are kept in git, uncompressed, so that they can be read on GitHub, which refuses
# any file over 100 MiB. validation.jsonl.gz beside them is what programs download: GitHub serves
# a gzipped file as it is, where it compresses the plain one again each time one of its caches
# fetches it. Results too large to keep uncompressed are kept gzipped only, since they compress
# many times over. Only results too large even gzipped are not recorded, and the capsule is left
# failed. The gzipped copy is written aside first, since anything in derivatives/ marks success.
FILE_SIZE_LIMIT=104857600
GZIPPED_RESULTS_FILE="${RESULTS_FILE}.gz"
run_step gzip "$RESULTS_FILE" "$GZIPPED_RESULTS_FILE"
RESULTS_BYTES="$(stat -c %s "$RESULTS_FILE")"
GZIPPED_RESULTS_BYTES="$(stat -c %s "$GZIPPED_RESULTS_FILE")"
if [ "$GZIPPED_RESULTS_BYTES" -ge "$FILE_SIZE_LIMIT" ]; then
    echo "The results (${RESULTS_BYTES} bytes, ${GZIPPED_RESULTS_BYTES} gzipped) exceed GitHub's 100 MiB limit for a file even gzipped; they are not recorded." >&2
    exit 3
fi
mkdir -p "$OUTPUT_DIRECTORY"
if [ "$RESULTS_BYTES" -lt "$FILE_SIZE_LIMIT" ]; then
    cp "$RESULTS_FILE" "${OUTPUT_DIRECTORY}/validation.jsonl"
else
    echo "The results (${RESULTS_BYTES} bytes) exceed GitHub's 100 MiB limit for a file; they are recorded gzipped only (${GZIPPED_RESULTS_BYTES} bytes)."
fi
cp "$GZIPPED_RESULTS_FILE" "${OUTPUT_DIRECTORY}/validation.jsonl.gz"
cp "$SUMMARY_FILE" "${OUTPUT_DIRECTORY}/validation_summary.txt"
