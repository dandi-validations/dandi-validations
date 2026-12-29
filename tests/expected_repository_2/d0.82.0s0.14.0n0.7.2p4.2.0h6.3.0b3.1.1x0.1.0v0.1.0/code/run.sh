#!/bin/bash
set -euo pipefail

generic-stamped-capsule dandi-validations setup --dandiset-id 000027 --dandiset-folder sourcedata/000027
generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000027
