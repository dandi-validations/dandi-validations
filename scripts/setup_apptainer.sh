#!/bin/bash
# Install Apptainer on an Ubuntu GitHub Actions runner, from the .deb of its GitHub release.
#
# The release is pinned by version and by the SHA-256 of its .deb, so every run tests with the same
# Apptainer. Installing from the Apptainer PPA instead needs Launchpad's API, whose timeouts have
# failed CI runs before any test ran.
set -euo pipefail

APPTAINER_VERSION="1.4.5"
APPTAINER_DEB_SHA256="70f19af846501acfbc2e42e7cfeee9ee11ddbbfa1c3502d0d99cde34e8e0af05"

if ! command -v apptainer > /dev/null; then
    download_directory="$(mktemp -d)"
    # apt reads the package as its own unprivileged user.
    chmod a+rx "$download_directory"
    deb="${download_directory}/apptainer_${APPTAINER_VERSION}_amd64.deb"
    curl --fail --silent --show-error --location --retry 5 --retry-all-errors --output "$deb" \
        "https://github.com/apptainer/apptainer/releases/download/v${APPTAINER_VERSION}/apptainer_${APPTAINER_VERSION}_amd64.deb"
    echo "${APPTAINER_DEB_SHA256}  ${deb}" | sha256sum --check --quiet -
    sudo apt-get update -q
    sudo apt-get install -y -q "$deb"
    rm -rf "$download_directory"
fi
# Ubuntu 24.04 restricts unprivileged user namespaces, which unprivileged Apptainer uses.
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
apptainer --version
