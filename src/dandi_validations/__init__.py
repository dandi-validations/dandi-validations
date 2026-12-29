"""
Validate every Dandiset on its own GitHub Actions runner and record each run as a job capsule.

Each Dandiset gets a repository, ``dandi-validations/{dandiset_id}``, whose runner validates it
with streaming ``dandi validate`` in the ``dandi-validation`` image (dandi/dandi-cli#1956). Each
run is recorded in a capsule on the branch named by the image's validator version code
(dandi/dandi-archive#2987) and the version of dandi-validations. ``main`` holds a submodule for
each capsule branch in ``derivatives/capsules/``, and a second one for the newest successful
capsule in ``derivatives/latest/``.

The command line is the interface (``dandi-validations --help``). The names below are the
functions behind its commands, with what this repository's workflows, scripts and tests use of
them. Every other name is private to its module, whose ``__all__`` lists what it shares.

- ``run_job`` validates a Dandiset in a clone of its repository, as its Validate workflow does.
  generic-stamped-capsule forms, mints, runs and records the capsule, from the specification that
  ``build_specification`` writes, and ``pin_capsule`` pins it in main.
- ``plan_capsule``, ``read_provenance`` and ``capsule_row`` plan and read capsules.
- ``list_dandisets``, ``check_dandiset_ids``, ``dandisets_on_weekday``, ``ensure_repositories``,
  ``find_changes``, ``dispatch_validations``, ``collect_capsules`` and ``check_submodules`` select
  Dandisets and manage their repositories.
- ``build_version_code`` and ``parse_version_code`` handle the images' tags, and
  ``build_capsule_tag`` the capsules' tags.
- ``commands`` is the click group that this package adds to the ``generic-stamped-capsule`` command
  line, which a capsule's ``code/run.sh`` runs:
  ``generic-stamped-capsule dandi-validations setup|validate ...``.
"""

from ._branches import capsule_branches, prune_submodules, register_image_url, remote_heads
from ._capsule import (
    Capsule,
    CapsulePlan,
    build_specification,
    plan_capsule,
    read_dataset_description,
    read_provenance,
    write_specification,
)
from ._capsule_table import capsule_row
from ._check import check_submodules
from ._collect import IncompleteCollectionError, collect_capsules, write_records
from ._commands import commands
from ._manifest import (
    ManifestFile,
    ManifestNotFoundError,
    ManifestVersion,
    describe_manifest,
    fetch_assets_jsonld,
    locate_dandiset_yaml,
    parse_assets_jsonld,
    source_digest,
)
from ._pipeline import Pipeline, load_pipeline
from ._registry import ImageNotPublishedError, resolve_digest, wait_for_image
from ._repositories import (
    DandisetListingError,
    GitHub,
    InvalidDandisetError,
    check_dandiset_ids,
    dandisets_on_weekday,
    dispatch_validations,
    ensure_repositories,
    find_changes,
    list_dandisets,
    render_repository_template,
    sync_repository,
)
from ._run import pin_capsule, run_job, setup_dandiset, validate_dandiset
from ._steps import DandisetSteps, DandisetStepsError, load_dandiset_steps
from ._templates import render_template, template_placeholders
from ._version_code import (
    VersionCodeError,
    build_capsule_tag,
    build_version_code,
    parse_image_command_version,
    parse_version_code,
    read_image_command_version,
    versions_from_pixi_lock,
)

__all__ = [
    "Capsule",
    "CapsulePlan",
    "DandisetListingError",
    "DandisetSteps",
    "DandisetStepsError",
    "GitHub",
    "ImageNotPublishedError",
    "IncompleteCollectionError",
    "InvalidDandisetError",
    "ManifestFile",
    "ManifestNotFoundError",
    "ManifestVersion",
    "Pipeline",
    "VersionCodeError",
    "build_capsule_tag",
    "build_specification",
    "build_version_code",
    "capsule_branches",
    "capsule_row",
    "check_dandiset_ids",
    "check_submodules",
    "collect_capsules",
    "commands",
    "dandisets_on_weekday",
    "describe_manifest",
    "dispatch_validations",
    "ensure_repositories",
    "fetch_assets_jsonld",
    "find_changes",
    "list_dandisets",
    "load_dandiset_steps",
    "load_pipeline",
    "locate_dandiset_yaml",
    "parse_assets_jsonld",
    "parse_image_command_version",
    "parse_version_code",
    "pin_capsule",
    "plan_capsule",
    "prune_submodules",
    "read_dataset_description",
    "read_image_command_version",
    "read_provenance",
    "register_image_url",
    "remote_heads",
    "render_repository_template",
    "render_template",
    "resolve_digest",
    "run_job",
    "setup_dandiset",
    "source_digest",
    "sync_repository",
    "template_placeholders",
    "validate_dandiset",
    "versions_from_pixi_lock",
    "wait_for_image",
    "write_records",
    "write_specification",
]
