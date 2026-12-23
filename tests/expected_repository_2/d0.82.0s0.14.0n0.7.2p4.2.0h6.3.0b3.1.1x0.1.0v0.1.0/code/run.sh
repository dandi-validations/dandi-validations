#!/bin/bash
# The run of this capsule, one recorded operation on each line.
# To run it again: `bash code/run.sh` in the capsule's directory, with the dandi-validations of its tag.
set -euo pipefail

dandi-validations setup --dandiset-id 000027 --dandiset-folder sourcedata/000027
dandi-validations validate --dandiset-folder sourcedata/000027
