#!/bin/bash
set -euo pipefail

generic-stamped-capsule dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006
generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000006
