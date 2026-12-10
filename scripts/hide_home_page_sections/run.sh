#!/usr/bin/env bash
# Hide the Releases and Packages sections from the home page of every Dandiset repository.
#
# Needs only bash and curl, as a fresh Ubuntu on WSL has them. uv, Python, Playwright, Chromium
# and the browser profile that holds the GitHub session all go into a scratch directory, which is
# removed when this script ends, however it ends. Only Chromium's system libraries stay: if some
# are missing, Playwright installs them with apt, which asks for your password.
#
# It opens a browser window to sign in to GitHub (on WSL, through WSLg), then works through the
# repositories in a headless browser. Its arguments go to run.py, e.g.
#   bash run.sh --repositories 000003 --headed
# README.md beside it says how to clone, run and clean up.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sandbox="$(mktemp -d -t hide-home-page-sections-XXXXXX)"
cleanup() {
    # uv leaves some of its cache read-only.
    chmod -R u+w "$sandbox" 2> /dev/null || true
    rm -rf "$sandbox"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

export UV_CACHE_DIR="$sandbox/uv-cache"
export UV_PYTHON_INSTALL_DIR="$sandbox/python"
export PLAYWRIGHT_BROWSERS_PATH="$sandbox/browsers"

echo "Installing uv, Python, Playwright and Chromium into $sandbox"
curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$sandbox/bin" sh > /dev/null
"$sandbox/bin/uv" venv --quiet --python 3.13 "$sandbox/venv"
python="$sandbox/venv/bin/python"
"$sandbox/bin/uv" pip install --quiet --python "$python" playwright requests
"$python" -m playwright install chromium > /dev/null

browser_check='
import playwright.sync_api
with playwright.sync_api.sync_playwright() as driver:
    driver.chromium.launch().close()
'
if ! "$python" -c "$browser_check" 2> /dev/null; then
    echo "Chromium is missing system libraries. Playwright installs them with apt, which asks for your password."
    "$python" -m playwright install-deps chromium
fi

"$python" "$here/run.py" --profile "$sandbox/profile" --login
"$python" "$here/run.py" --profile "$sandbox/profile" "$@"
