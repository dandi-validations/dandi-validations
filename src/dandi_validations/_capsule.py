"""
Form the capsules of a Dandiset repository, one per image and version of dandi-validations.

Each Dandiset repository is a standalone (type 2) BIDS derivative dataset of its Dandiset. Its
``main`` branch holds its ``dataset_description.json`` and, in ``derivatives/capsules/``, one
submodule per capsule. ``derivatives/latest/`` holds a second submodule for the newest capsule that
completed a validation::

    https://github.com/dandi-validations/{dandiset_id}/   (main)
    ├── dataset_description.json  ← the derivative dataset that collects the capsules
    └── derivatives/
        ├── latest/
        │   └── pipeline-dandi+validate_tag-{tag}/  ← submodule, the newest successful capsule at that run's commit
        └── capsules/
            └── pipeline-dandi+validate_tag-{tag}/  ← submodule, this repository's branch {tag}
                ├── dataset_description.json  ← a study dataset with the provenance of its latest run
                ├── code/  ← the exact code and inputs of its latest run, and in envs/ the image's
                │            registration, which stays from run to run
                ├── logs/  ← all runtime records of that run, for success or failure
                ├── derivatives/  ← the validation results (only for a completed run)
                └── sourcedata/  ← the Dandiset's manifest, as downloaded from S3 (the run's input),
                                   and in {dandiset_id}/ the dataset the run mints from it and
                                   validates, with the dandiset.yaml it downloads (its output)

Both datasets hold only directories that BIDS names, so the BIDS validator accepts each of them,
validated on its own. It does not look into main's ``derivatives/``, nor into a capsule's
``code/``, ``logs/`` or ``sourcedata/``.

A capsule's path never changes, so links to it stay valid when newer capsules arrive.

``{tag}`` is the dandi-validation image's tag (its validator version code), followed by ``v`` and
the version of dandi-validations that formed the capsule. Each capsule is a DataLad dataset on the
branch named by that tag. It holds the latest validation of the Dandiset with that image and that
version of this code. A new run with both unchanged replaces its contents in a new commit on the
branch, so earlier runs remain in the branch's history, each with its ``datalad run`` record.

A capsule's lifecycle status is read from what it contains, as DANDI Compute does. It is
``pending`` with code only, ``stalled`` when submitted but nothing was logged, ``failed`` with logs
but no results, and ``successful`` with results under ``derivatives/``.
"""

import dataclasses
import datetime
import json
import os
import pathlib
import re
import shutil
import socket
import typing

from ._git import run
from ._globals import (
    BIDS_VERSION,
    CODEBASE_URL,
    DANDI_ARCHIVE_URL,
    DEFAULT_DANDISET_VERSION,
    DEFAULT_PARAMS_KEY,
    GITHUB_URL,
    ORGANIZATION,
    PROVENANCE_KEY,
)
from ._manifest import ManifestFile, fetch_assets_jsonld, locate_dandiset_yaml, parse_assets_jsonld, source_digest
from ._pipeline import (
    CAPSULE_CODE_DIRECTORY,
    TEMPLATES_DIRECTORY,
    ParameterSet,
    Pipeline,
    load_parameters,
    load_pipeline,
)
from ._registry import resolve_digest
from ._templates import render_template
from ._version_code import parse_version_code

__all__ = [
    "CAPSULES_DIRECTORY",
    "CAPSULE_NAME_RE",
    "CAPSULE_STATUSES",
    "CODE",
    "DANDISET_YAML",
    "DATASET_DESCRIPTION",
    "DERIVATIVES",
    "ENVIRONMENTS",
    "INTERMEDIATE",
    "LATEST",
    "LEGACY_CAPSULES_DIRECTORIES",
    "LEGACY_LATEST",
    "LOGS",
    "RUN_RECORD",
    "SOURCEDATA",
    "SUBMITTED_MARKER_PREFIX",
    "Capsule",
    "CapsulePlan",
    "CapsuleStatus",
    "PrepareResult",
    "capsule_inputs",
    "capsule_name",
    "capsule_status",
    "github_run_url",
    "is_up_to_date",
    "plan_capsule",
    "prepare_capsule",
    "ran_on",
    "read_dataset_description",
    "read_provenance",
    "up_to_date_reason",
    "write_capsule",
]

# What a capsule holds at its root.
SOURCEDATA = "sourcedata"
CODE = "code"
LOGS = "logs"
DERIVATIVES = "derivatives"
INTERMEDIATE = "intermediate"
_CAPSULE_CONTENTS = (CODE, LOGS, DERIVATIVES, INTERMEDIATE, SOURCEDATA)
# The image is registered under code/, which BIDS does not look into. It is the capsule's, not one run's.
ENVIRONMENTS = "envs"
# What a job writes into code/ and logs/.
_RUN_SCRIPT = "run.sh"
_RUN_STEPS_SCRIPT = "run_steps.py"
_SUBMIT_SCRIPT = "submit.sh"
RUN_RECORD = "run.json"
SUBMITTED_MARKER_PREFIX = "submitted_date-"
# As the archive names it on S3, in dandisets/{dandiset_id}/{version}/.
_MANIFEST_PATH = "assets.jsonld"
DANDISET_YAML = "dandiset.yaml"
DATASET_DESCRIPTION = "dataset_description.json"
# Where main holds the capsules' submodules, and the second submodule of the newest successful capsule.
CAPSULES_DIRECTORY = f"{DERIVATIVES}/capsules"
LATEST = f"{DERIVATIVES}/latest"
# Where repositories formed before version 0.10.0 hold them, until their next run moves them: at
# main's root (the first ones), in capsules/ (before version 0.8.0), and directly in derivatives/.
LEGACY_CAPSULES_DIRECTORIES = ("", "capsules", DERIVATIVES)
LEGACY_LATEST = "latest"
CAPSULE_NAME_RE = re.compile(r"pipeline-(?P<pipeline_name>[A-Za-z0-9+]+)_tag-(?P<capsule_tag>[A-Za-z0-9_.+-]+)")

# A capsule's lifecycle, read from what it contains (see capsule_status).
CapsuleStatus = typing.Literal["pending", "stalled", "failed", "successful", "unknown"]
CAPSULE_STATUSES: tuple[CapsuleStatus, ...] = typing.get_args(CapsuleStatus)

# Stands in for the commit of dandi-validations, which the setup action resolves on a runner.
_CODEBASE_COMMIT_OVERRIDE_VARIABLE = "DANDI_VALIDATIONS_CODEBASE_COMMIT"
_TRACKED_PATH_IN_CODEBASE = f"src/{pathlib.Path(__file__).parent.name}/{pathlib.Path(__file__).name}"
_UNKNOWN_COMMIT = "unknown"


def capsule_name(*, pipeline_name: str, capsule_tag: str) -> str:
    """
    Name the directory of a capsule.

    Parameters
    ----------
    pipeline_name : str
        The pipeline's name.
    capsule_tag : str
        The capsule's tag: the image's version code, then ``v`` and the version of dandi-validations.

    Returns
    -------
    str
        The name, ``pipeline-{pipeline_name}_tag-{capsule_tag}``.

    """
    return f"pipeline-{pipeline_name}_tag-{capsule_tag}"


@dataclasses.dataclass(frozen=True)
class Capsule:
    """
    Locate a capsule in a clone of a Dandiset repository.

    Attributes
    ----------
    repository_root : pathlib.Path
        The root of the clone of the repository's main.
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    pipeline_name : str
        The pipeline's name.
    tag : str
        The capsule's tag: the image's version code, then ``v`` and the version of dandi-validations.
        It also names the capsule's branch.

    """

    repository_root: pathlib.Path
    dandiset_id: str
    pipeline_name: str
    tag: str

    @property
    def name(self) -> str:
        """
        Name the capsule's directory, which also names its submodule in main.

        Returns
        -------
        str
            The name.

        """
        return capsule_name(pipeline_name=self.pipeline_name, capsule_tag=self.tag)

    @property
    def submodule_path(self) -> str:
        """
        Locate the capsule's submodule in main, relative to main's root.

        Returns
        -------
        str
            The path, ``derivatives/capsules/{name}``.

        """
        return f"{CAPSULES_DIRECTORY}/{self.name}"

    @property
    def path(self) -> pathlib.Path:
        """
        Locate the capsule's worktree.

        Returns
        -------
        pathlib.Path
            The capsule's directory in the clone, at the path of its submodule.

        """
        return self.repository_root / self.submodule_path

    @property
    def code_directory(self) -> pathlib.Path:
        """
        Locate the capsule's ``code/`` directory.

        Returns
        -------
        pathlib.Path
            The directory.

        """
        return self.path / CODE

    @property
    def environments_directory(self) -> pathlib.Path:
        """
        Locate where the capsule registers its image, which stays from run to run.

        Returns
        -------
        pathlib.Path
            The directory, ``code/envs``.

        """
        return self.code_directory / ENVIRONMENTS

    @property
    def logs_directory(self) -> pathlib.Path:
        """
        Locate the capsule's ``logs/`` directory.

        Returns
        -------
        pathlib.Path
            The directory.

        """
        return self.path / LOGS

    @property
    def derivatives_directory(self) -> pathlib.Path:
        """
        Locate the capsule's ``derivatives/`` directory.

        Returns
        -------
        pathlib.Path
            The directory.

        """
        return self.path / DERIVATIVES

    @property
    def sourcedata_directory(self) -> pathlib.Path:
        """
        Locate the capsule's ``sourcedata/``: the Dandiset's manifest and the dataset minted from it.

        Returns
        -------
        pathlib.Path
            The directory.

        """
        return self.path / SOURCEDATA

    @property
    def manifest_path(self) -> pathlib.Path:
        """
        Locate the Dandiset's ``assets.jsonld`` manifest in the capsule's ``sourcedata/``.

        Returns
        -------
        pathlib.Path
            The manifest.

        """
        return self.sourcedata_directory / _MANIFEST_PATH

    @property
    def source_dataset_directory(self) -> pathlib.Path:
        """
        Locate the dataset of the Dandiset that the run mints from the manifest and validates.

        Returns
        -------
        pathlib.Path
            The directory, ``sourcedata/{dandiset_id}``.

        """
        return self.sourcedata_directory / self.dandiset_id

    @property
    def dandiset_yaml_path(self) -> pathlib.Path:
        """
        Locate the Dandiset's ``dandiset.yaml``, at the root of the dataset the run mints.

        Returns
        -------
        pathlib.Path
            The file.

        """
        return self.source_dataset_directory / DANDISET_YAML

    @property
    def submit_script_path(self) -> pathlib.Path:
        """
        Locate the capsule's ``submit.sh``.

        Returns
        -------
        pathlib.Path
            The script.

        """
        return self.code_directory / _SUBMIT_SCRIPT


def _has_files(directory: pathlib.Path, /) -> bool:
    return directory.is_dir() and any(path.is_file() or path.is_symlink() for path in directory.rglob("*"))


def capsule_status(capsule_directory: pathlib.Path, /) -> CapsuleStatus:
    """
    Read a capsule's lifecycle status from what it contains.

    Parameters
    ----------
    capsule_directory : pathlib.Path
        The capsule's directory.

    Returns
    -------
    CapsuleStatus
        One of ``pending``, ``stalled``, ``failed``, ``successful`` or ``unknown``.

    """
    code_directory = capsule_directory / CODE
    if _has_files(capsule_directory / DERIVATIVES):
        return "successful"
    if _has_files(capsule_directory / LOGS):
        return "failed"
    if code_directory.is_dir() and any(code_directory.glob(f"{SUBMITTED_MARKER_PREFIX}*")):
        return "stalled"
    if code_directory.is_dir():
        return "pending"
    return "unknown"


def _codebase_commit() -> str:
    commit = os.environ.get(_CODEBASE_COMMIT_OVERRIDE_VARIABLE)
    if commit:
        return commit
    module = pathlib.Path(__file__)
    try:
        # git answers for whichever work tree the installed package sits in, such as a clone of a
        # Dandiset repository with a virtual environment in it. Only a work tree that tracks this
        # package where the codebase keeps it is the codebase's.
        tracked = run(command=["git", "ls-files", "--full-name", "--", module.name], cwd=module.parent, check=False)
        if tracked.stdout.strip() != _TRACKED_PATH_IN_CODEBASE:
            return _UNKNOWN_COMMIT
        head = run(command=["git", "rev-parse", "HEAD"], cwd=module.parent, check=False)
    except OSError:
        return _UNKNOWN_COMMIT
    return head.stdout.strip() if head.returncode == 0 else _UNKNOWN_COMMIT


def _codebase_revision(codebase_version: str, /) -> str:
    return f"v{codebase_version}+{_codebase_commit()}"


def github_run_url() -> str | None:
    """
    Locate the GitHub Actions run that this process is part of.

    Returns
    -------
    str or None
        The URL of the run, or ``None`` outside GitHub Actions.

    """
    run_id = os.environ.get("GITHUB_RUN_ID")
    if run_id is None:
        return None
    server = os.environ.get("GITHUB_SERVER_URL", GITHUB_URL)
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return f"{server}/{repository}/actions/runs/{run_id}"


def _claim_identifier() -> str:
    if os.environ.get("GITHUB_RUN_ID"):
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
        return f"{github_run_url()}/attempts/{attempt}"
    return f"local:{socket.gethostname()}:{os.getpid()}"


def read_dataset_description(directory: pathlib.Path, /) -> dict:
    """
    Read the ``dataset_description.json`` of a dataset.

    Parameters
    ----------
    directory : pathlib.Path
        The dataset's directory.

    Returns
    -------
    dict
        Its content, or an empty dictionary when it has none.

    """
    file_path = directory / DATASET_DESCRIPTION
    return json.loads(file_path.read_text()) if file_path.exists() else {}


def read_provenance(capsule_directory: pathlib.Path, /) -> dict:
    """
    Read the provenance of a capsule's latest run from its ``dataset_description.json``.

    Parameters
    ----------
    capsule_directory : pathlib.Path
        The capsule's directory.

    Returns
    -------
    dict
        The provenance, or an empty dictionary when the capsule has none.

    """
    return read_dataset_description(capsule_directory).get(PROVENANCE_KEY, {})


def _capsule_dataset_description(*, capsule: Capsule, pipeline: Pipeline, provenance: dict) -> dict:
    """
    Describe a capsule as a BIDS study dataset of its latest run.

    A study dataset holds the raw data it was derived from under ``sourcedata/`` and the results
    under ``derivatives/``. Here the raw data is the Dandiset, as the archive's S3 manifest that
    the run validated describes it.

    Parameters
    ----------
    capsule : Capsule
        The capsule.
    pipeline : Pipeline
        The pipeline of its latest run.
    provenance : dict
        The provenance of its latest run.

    Returns
    -------
    dict
        The content of the capsule's ``dataset_description.json``.

    """
    digest = provenance["image_digest"]
    source_datasets = [
        {
            "URL": f"{DANDI_ARCHIVE_URL}/dandiset/{capsule.dandiset_id}/{provenance['dandiset_version']}",
            "Version": provenance["dandiset_version"],
        },
    ]
    return {
        "Name": f"DANDI Validations: dandi validate of Dandiset {capsule.dandiset_id} with {pipeline.image_reference}",
        "BIDSVersion": BIDS_VERSION,
        "DatasetType": "study",
        "GeneratedBy": [
            {
                "Name": "dandi validate",
                "Description": (
                    "DANDI CLI validation, streaming the content of annexed files through datalad-fuse "
                    f"adapters ({provenance['dandi_cli']['reference']})."
                ),
                "Version": pipeline.dandi_cli_commit,
                "CodeURL": pipeline.dandi_cli_code_url,
            },
            {
                "Name": "DANDI Validations: Container",
                "Description": (
                    "The dandi-validation image, tagged by its validator version code, run through Apptainer "
                    "with datalad containers-run."
                ),
                "Version": pipeline.version_code,
                "CodeURL": f"{pipeline.image_reference}@{digest}" if digest else pipeline.image_reference,
                "Container": {
                    "Type": "docker",
                    "Tag": pipeline.version_code,
                    "URI": pipeline.docker_url(digest),
                },
            },
            {
                "Name": "DANDI Validations: Code",
                "Description": "Orchestration of validation jobs on GitHub Actions.",
                "Version": provenance["codebase_version"],
                "CodeURL": CODEBASE_URL,
            },
        ],
        "SourceDatasets": source_datasets,
        PROVENANCE_KEY: provenance,
    }


@dataclasses.dataclass(frozen=True)
class CapsulePlan:
    """
    Describe what a capsule's next run validates, before anything is written.

    Attributes
    ----------
    capsule : Capsule
        The capsule.
    pipeline : Pipeline
        The pipeline to run.
    parameters : ParameterSet
        The parameter set to run with.
    inputs : dict
        The inputs that identify the run.
    assets_jsonld : ManifestFile
        The Dandiset's manifest.
    dandiset_yaml_url : str
        Where the run downloads the Dandiset's ``dandiset.yaml`` from.
    number_of_assets : int
        How many assets the manifest lists, each of which the run registers.

    """

    capsule: Capsule
    pipeline: Pipeline
    parameters: ParameterSet
    inputs: dict
    assets_jsonld: ManifestFile
    dandiset_yaml_url: str
    number_of_assets: int


@dataclasses.dataclass(frozen=True)
class PrepareResult:
    """
    Report what preparing a capsule did.

    Attributes
    ----------
    capsule : Capsule or None
        The capsule that was written, if any.
    reason : str
        What was done, or why nothing was.

    """

    capsule: Capsule | None
    reason: str


def plan_capsule(
    *,
    repository_root: pathlib.Path,
    dandiset_id: str,
    dandiset_version: str = DEFAULT_DANDISET_VERSION,
    params_key: str = DEFAULT_PARAMS_KEY,
    pipeline: Pipeline | None = None,
    assets_jsonld: bytes | None = None,
    dandiset_yaml_url: str | None = None,
) -> CapsulePlan | str:
    """
    Read a Dandiset's manifest and work out the capsule of the pinned image and this code's version.

    The inputs that identify a run are the Dandiset version, the image's version code, the
    parameter set, and the digest of the Dandiset's files (each asset's path, size and SHA-256).

    Parameters
    ----------
    repository_root : pathlib.Path
        The root of the clone of the repository's main.
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    dandiset_version : str, default="draft"
        The Dandiset version.
    params_key : str, default="default"
        The registered parameter set.
    pipeline : Pipeline or None, default=None
        The pipeline, if not the pinned one.
    assets_jsonld : bytes or None, default=None
        The manifest, if not the archive's current one.
    dandiset_yaml_url : str or None, default=None
        Where the run downloads ``dandiset.yaml`` from, if not the archive's current one.

    Returns
    -------
    CapsulePlan or str
        The plan, or the reason there is nothing to validate.

    """
    pipeline = pipeline if pipeline is not None else load_pipeline()
    parameters = load_parameters(params_key)
    manifest = (
        fetch_assets_jsonld(dandiset_id=dandiset_id, dandiset_version=dandiset_version)
        if assets_jsonld is None
        else ManifestFile(content=assets_jsonld)
    )
    if dandiset_yaml_url is None:
        dandiset_yaml_url = locate_dandiset_yaml(dandiset_id=dandiset_id, dandiset_version=dandiset_version)

    assets = parse_assets_jsonld(manifest.content)
    if not assets:
        return f"Dandiset {dandiset_id} ({dandiset_version}) has no assets."

    inputs = capsule_inputs(
        pipeline=pipeline,
        parameters=parameters,
        dandiset_version=dandiset_version,
        digest=source_digest(assets),
    )
    capsule = Capsule(
        repository_root=repository_root,
        dandiset_id=dandiset_id,
        pipeline_name=pipeline.name,
        tag=pipeline.capsule_tag,
    )
    return CapsulePlan(
        capsule=capsule,
        pipeline=pipeline,
        parameters=parameters,
        inputs=inputs,
        assets_jsonld=manifest,
        dandiset_yaml_url=dandiset_yaml_url,
        number_of_assets=len(assets),
    )


def capsule_inputs(*, pipeline: Pipeline, parameters: ParameterSet, dandiset_version: str, digest: str) -> dict:
    """
    Gather the inputs that identify a capsule's run.

    A successful capsule whose latest run had all of them is not run again.

    Parameters
    ----------
    pipeline : Pipeline
        The pipeline, whose image's version code is one of them.
    parameters : ParameterSet
        The parameter set.
    dandiset_version : str
        The Dandiset version.
    digest : str
        The digest of the Dandiset's files (see ``source_digest``).

    Returns
    -------
    dict
        The inputs, by the key of the provenance that records each.

    """
    return {
        "dandiset_version": dandiset_version,
        "version": pipeline.version_code,
        "params": parameters.identifier,
        "source_digest": digest,
    }


def ran_on(*, provenance: dict, inputs: dict) -> bool:
    """
    Check whether a capsule's latest run, whatever its outcome, had exactly these inputs.

    Parameters
    ----------
    provenance : dict
        The provenance of the capsule's latest run (see ``read_provenance``).
    inputs : dict
        The inputs (see ``capsule_inputs``).

    Returns
    -------
    bool
        Whether the provenance records each of them.

    """
    return all(provenance.get(field) == value for field, value in inputs.items())


def is_up_to_date(plan: CapsulePlan, /) -> bool:
    """
    Check whether a capsule's latest run succeeded on exactly the planned inputs.

    Parameters
    ----------
    plan : CapsulePlan
        The plan of the capsule's next run.

    Returns
    -------
    bool
        Whether the run can be skipped.

    """
    return capsule_status(plan.capsule.path) == "successful" and ran_on(
        provenance=read_provenance(plan.capsule.path),
        inputs=plan.inputs,
    )


def up_to_date_reason(capsule: Capsule, /) -> str:
    """
    Say why a capsule that is up to date is not run again.

    Parameters
    ----------
    capsule : Capsule
        The capsule.

    Returns
    -------
    str
        The reason, naming the capsule.

    """
    return f"{capsule.name} already validated these inputs; nothing to do (use --force to validate again)."


def write_capsule(*, plan: CapsulePlan, now: datetime.datetime | None = None) -> None:
    """
    Replace a capsule's code, source data and results with the next run's, and record its provenance.

    Only what a run writes is replaced. The capsule's dataset and history stay, and so does the
    registration of its image in ``code/envs/``.
    The Dandiset's manifest, the run's input, is written to ``sourcedata/`` as it was downloaded.
    Annexing it needs git-annex (see ``annex_manifest``). The run mints the dataset it validates
    from it in ``sourcedata/{dandiset_id}/``, and downloads the Dandiset's ``dandiset.yaml`` there.

    Parameters
    ----------
    plan : CapsulePlan
        The plan of the run.
    now : datetime.datetime or None, default=None
        When the run is formed, if not now.

    """
    now = now if now is not None else datetime.datetime.now(tz=datetime.UTC)
    capsule, pipeline = plan.capsule, plan.pipeline
    for name in _CAPSULE_CONTENTS:
        target = capsule.path / name
        if not target.exists():
            continue
        # git-annex leaves directories read-only.
        for path in target.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
        if target != capsule.code_directory:
            shutil.rmtree(target)
            continue
        for path in target.iterdir():
            if path == capsule.environments_directory:
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()

    image_digest = resolve_digest(image=pipeline.container_image, tag=pipeline.version_code)
    sourcedata = _write_sourcedata(
        capsule=capsule,
        assets_jsonld=plan.assets_jsonld,
        dandiset_yaml_url=plan.dandiset_yaml_url,
    )
    _write_code(
        capsule=capsule,
        pipeline=pipeline,
        image_digest=image_digest,
        parameters=plan.parameters,
        dandiset_version=plan.inputs["dandiset_version"],
        dandiset_yaml_url=plan.dandiset_yaml_url,
        now=now,
    )
    codebase_revision = _codebase_revision(pipeline.codebase_version)
    provenance = {
        "dandiset_id": capsule.dandiset_id,
        **plan.inputs,
        # The shape of the archive's `validatedRequiredVersions` (dandi/dandi-archive#2987).
        "validator_versions": parse_version_code(pipeline.version_code),
        "image": pipeline.image_reference,
        "image_digest": image_digest,
        "branch": capsule.tag,
        "sourcedata": sourcedata,
        "pipeline": pipeline.name,
        "params_key": plan.parameters.key,
        "assets": plan.number_of_assets,
        "dandi_cli": {
            "commit": pipeline.dandi_cli_commit,
            "code_url": pipeline.dandi_cli_code_url,
            "reference": pipeline.dandi_cli_reference or pipeline.dandi_cli_repository,
        },
        "codebase": codebase_revision.split("+")[0],
        "codebase_version": codebase_revision,
        "created_at": now.replace(microsecond=0).isoformat(),
    }
    description = _capsule_dataset_description(capsule=capsule, pipeline=pipeline, provenance=provenance)
    (capsule.path / DATASET_DESCRIPTION).write_text(json.dumps(description, indent=2) + "\n")


def prepare_capsule(
    *,
    repository_root: pathlib.Path,
    dandiset_id: str,
    dandiset_version: str = DEFAULT_DANDISET_VERSION,
    params_key: str = DEFAULT_PARAMS_KEY,
    force: bool = False,
    now: datetime.datetime | None = None,
    pipeline: Pipeline | None = None,
    assets_jsonld: bytes | None = None,
    dandiset_yaml_url: str | None = None,
) -> PrepareResult:
    """
    Plan a capsule and write it, unless it already validated these inputs.

    No git is involved.

    Parameters
    ----------
    repository_root : pathlib.Path
        The root of the clone of the repository's main.
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    dandiset_version : str, default="draft"
        The Dandiset version.
    params_key : str, default="default"
        The registered parameter set.
    force : bool, default=False
        Whether to write the capsule even if it already validated these inputs.
    now : datetime.datetime or None, default=None
        When the run is formed, if not now.
    pipeline : Pipeline or None, default=None
        The pipeline, if not the pinned one.
    assets_jsonld : bytes or None, default=None
        The manifest, if not the archive's current one.
    dandiset_yaml_url : str or None, default=None
        Where the run downloads ``dandiset.yaml`` from, if not the archive's current one.

    Returns
    -------
    PrepareResult
        The capsule that was written, if any, and what was done.

    """
    plan = plan_capsule(
        repository_root=repository_root,
        dandiset_id=dandiset_id,
        dandiset_version=dandiset_version,
        params_key=params_key,
        pipeline=pipeline,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    if isinstance(plan, str):
        return PrepareResult(capsule=None, reason=plan)
    if not force and is_up_to_date(plan):
        return PrepareResult(capsule=None, reason=up_to_date_reason(plan.capsule))
    write_capsule(plan=plan, now=now)
    return PrepareResult(capsule=plan.capsule, reason=f"Formed {plan.capsule.name} for {plan.number_of_assets} assets.")


def _write_sourcedata(*, capsule: Capsule, assets_jsonld: ManifestFile, dandiset_yaml_url: str) -> dict:
    capsule.manifest_path.parent.mkdir(parents=True)
    capsule.manifest_path.write_bytes(assets_jsonld.content)
    return {
        "path": SOURCEDATA,
        "manifest": capsule.manifest_path.relative_to(capsule.path).as_posix(),
        "manifest_url": assets_jsonld.url,
        "dandiset_yaml": capsule.dandiset_yaml_path.relative_to(capsule.path).as_posix(),
        "dandiset_yaml_url": dandiset_yaml_url,
        "dataset": capsule.source_dataset_directory.relative_to(capsule.path).as_posix(),
    }


def _write_code(
    *,
    capsule: Capsule,
    pipeline: Pipeline,
    image_digest: str | None,
    parameters: ParameterSet,
    dandiset_version: str,
    dandiset_yaml_url: str,
    now: datetime.datetime,
) -> None:
    code_directory = capsule.code_directory
    code_directory.mkdir(parents=True, exist_ok=True)

    # Named as BIDS names a file: what it configures, which set it is, then what it is.
    params_file_path = code_directory / f"pipeline-{pipeline.name}_desc-{parameters.key}_parameters.json"
    shutil.copyfile(parameters.file_path, params_file_path)
    for name in (_RUN_SCRIPT, _RUN_STEPS_SCRIPT):
        shutil.copyfile(CAPSULE_CODE_DIRECTORY / name, code_directory / name)

    submit_script = render_template(
        template=(TEMPLATES_DIRECTORY / _SUBMIT_SCRIPT).read_text(),
        capsule_name=capsule.name,
        capsule_tag=capsule.tag,
        dandiset_id=capsule.dandiset_id,
        dandiset_version=dandiset_version,
        organization=ORGANIZATION,
        container_name=pipeline.container_name,
        version_code=pipeline.version_code,
        image_reference=pipeline.image_reference,
        image_digest=image_digest or "unknown",
        docker_url=pipeline.docker_url(image_digest),
        sif_url=pipeline.sif_url,
        sif_release_url=pipeline.sif_release_url,
        params_file_name=params_file_path.name,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    capsule.submit_script_path.write_text(submit_script)
    for name in (_SUBMIT_SCRIPT, _RUN_SCRIPT):
        (code_directory / name).chmod(0o755)

    marker_name = f"{SUBMITTED_MARKER_PREFIX}{now:%Y+%m+%d}_time-{now:%H+%M+%S}"
    (code_directory / marker_name).write_text(_claim_identifier() + "\n")
