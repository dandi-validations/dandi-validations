#!/bin/bash
# Install Apptainer on an Ubuntu GitHub Actions runner, without Launchpad.
#
# Ubuntu's own archive carries Apptainer from 26.04 on, which the runners use, so it is installed
# from there. On older releases, such as 24.04, the .deb of Apptainer's GitHub release is
# installed instead, pinned by version and by its SHA-256. That .deb needs libfuse3-3, which 26.04
# replaced with libfuse3-4. Neither way goes through the Apptainer PPA, which needs Launchpad's
# API, whose timeouts have failed CI runs before any test ran.
set -euo pipefail

APPTAINER_VERSION="1.4.5"
APPTAINER_DEB_SHA256="70f19af846501acfbc2e42e7cfeee9ee11ddbbfa1c3502d0d99cde34e8e0af05"

if ! command -v apptainer > /dev/null; then
    sudo apt-get update -q
    candidate="$(apt-cache policy apptainer | awk '/Candidate:/ {print $2}')"
    if [ -n "$candidate" ] && [ "$candidate" != "(none)" ]; then
        sudo apt-get install -y -q apptainer
    else
        download_directory="$(mktemp -d)"
        # apt reads the package as its own unprivileged user.
        chmod a+rx "$download_directory"
        deb="${download_directory}/apptainer_${APPTAINER_VERSION}_amd64.deb"
        curl --fail --silent --show-error --location --retry 5 --retry-all-errors --output "$deb" \
            "https://github.com/apptainer/apptainer/releases/download/v${APPTAINER_VERSION}/apptainer_${APPTAINER_VERSION}_amd64.deb"
        echo "${APPTAINER_DEB_SHA256}  ${deb}" | sha256sum --check --quiet -
        sudo apt-get install -y -q "$deb"
        rm -rf "$download_directory"
    fi
fi
# Ubuntu 24.04 restricts unprivileged user namespaces, which unprivileged Apptainer uses.
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
apptainer --version
