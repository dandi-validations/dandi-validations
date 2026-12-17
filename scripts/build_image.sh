#!/bin/bash
# Build the dandi-validation image of containers/dandi-validation, tagged as given, in up to three
# attempts.
#
# The build pulls its base images from Docker Hub and GHCR, whose token services sometimes refuse
# anonymous pulls for a while, as Docker Hub's did with a 401 in the Daily tests of 2026-12-16.
# A build that fails for its own reasons fails three times, a minute and a half later.
#
# Usage: scripts/build_image.sh IMAGE:TAG

set -euo pipefail

REFERENCE="${1:?Usage: scripts/build_image.sh IMAGE:TAG}"
CONTAINER_DIRECTORY="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/containers/dandi-validation"
ATTEMPTS=3

for attempt in $(seq "$ATTEMPTS"); do
    if docker build --tag "$REFERENCE" "$CONTAINER_DIRECTORY"; then
        exit 0
    fi
    if [ "$attempt" -lt "$ATTEMPTS" ]; then
        delay=$((attempt * 30))
        echo "docker build failed (attempt ${attempt} of ${ATTEMPTS}). Trying again in ${delay} s." >&2
        sleep "$delay"
    fi
done
echo "docker build failed ${ATTEMPTS} times." >&2
exit 1
