#!/bin/bash
set -euo pipefail

dandi-validations setup --dandiset-id 000027 --dandiset-folder sourcedata/000027
dandi-validations validate --dandiset-folder sourcedata/000027
