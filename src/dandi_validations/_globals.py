"""Hold the constants shared across DANDI Validations."""

import re

__all__ = [
    "ALL_DANDISETS",
    "ASSETS_JSONLD_URL_TEMPLATE",
    "BIDS_VERSION",
    "CODEBASE_URL",
    "DANDISET_ID_RE",
    "DANDISET_YAML_URL_TEMPLATE",
    "DANDI_API_URL",
    "DANDI_ARCHIVE_URL",
    "DEFAULT_BRANCH",
    "DEFAULT_DANDISET_VERSION",
    "DEFAULT_PARAMS_KEY",
    "GITHUB_HOST",
    "GITHUB_URL",
    "ORGANIZATION",
    "PROVENANCE_KEY",
    "S3_BASE_URL",
    "USER_AGENT",
    "VALIDATE_WORKFLOW_FILE",
]

GITHUB_HOST = "github.com"
GITHUB_URL = f"https://{GITHUB_HOST}"
ORGANIZATION = "dandi-validations"
CODEBASE_URL = f"{GITHUB_URL}/{ORGANIZATION}/dandi-validations"
USER_AGENT = "dandi-validations"

DEFAULT_BRANCH = "main"
VALIDATE_WORKFLOW_FILE = "validate.yml"

DANDI_API_URL = "https://api.dandiarchive.org/api"
DANDI_ARCHIVE_URL = "https://dandiarchive.org"
S3_BASE_URL = "https://dandiarchive.s3.amazonaws.com"

# The strategy at the top of dandi/dandi-cli#1956 builds the dataset to validate from these
# manifests. Every asset gets its SHA-256 git-annex key and its S3 URL, and nothing is downloaded.
ASSETS_JSONLD_URL_TEMPLATE = S3_BASE_URL + "/dandisets/{dandiset_id}/{dandiset_version}/assets.jsonld"
DANDISET_YAML_URL_TEMPLATE = S3_BASE_URL + "/dandisets/{dandiset_id}/{dandiset_version}/dandiset.yaml"

PROVENANCE_KEY = "DandiValidations"

DANDISET_ID_RE = re.compile(r"^\d{6}$")
# Stands for every Dandiset where a selection of them is given.
ALL_DANDISETS = "all"

DEFAULT_PARAMS_KEY = "default"
DEFAULT_DANDISET_VERSION = "draft"

BIDS_VERSION = "1.10.1"
