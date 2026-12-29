#!/bin/bash
set -euo pipefail

dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006
dandi-validations validate --dandiset-folder sourcedata/000006
