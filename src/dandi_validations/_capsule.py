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
                ├── code/  ← run.sh, the two commands that are its run, capsule.toml, the specification
                │            they read, its parameters, what the Dandiset's own steps run, if any, and
                │            in envs/ the image's registration
                ├── logs/  ← all runtime records of that run, for success or failure
                ├── derivatives/  ← the validation results (only for a completed run)
                └── sourcedata/  ← the Dandiset's manifest, as downloaded from S3, and in
                                   {dandiset_id}/ the dataset minted from it, which the run validates

A capsule is a capsule of generic-stamped-capsule: it is formed, minted, run and recorded by that
framework, from the specification that ``build_specification`` writes for each run. Its history
holds a ``[DATALAD RUNCMD]`` record of each step: one mints the Dandiset's dataset from its
manifest, one validates that dataset in the dandi-validation image, with the image's own
``dandi-validation`` command, one runs each step that the Dandiset's repository adds, and a last
one gzips the results.

Both datasets hold only directories that BIDS names, so the BIDS validator accepts each of them,
validated on its own. It does not look into main's ``derivatives/``, nor into a capsule's
``code/``, ``logs/`` or ``sourcedata/``.

A capsule's path never changes, so links to it stay valid when newer capsules arrive.

``{tag}`` is the dandi-validation image's tag (its validator version code), followed by ``v`` and
the version of dandi-validations that formed the capsule. Each capsule is a DataLad dataset on the
branch named by that tag. It holds the latest validation of the Dandiset with that image and that
version of this code. A new run with both unchanged replaces its contents in a new commit on the
branch, so earlier runs remain in the branch's history, each with its ``datalad run`` record.

A capsule's lifecycle status is read from what it contains (see ``capsule_status`` of
generic-stamped-capsule). It is ``pending`` with code only, ``stalled`` when submitted but nothing
was logged, ``failed`` with logs but no results, and ``successful`` with results under
``derivatives/``.
"""

import dataclasses
import datetime
import json
import os
import pathlib
import re
import shutil

import generic_stamped_capsule

from ._git import run
from ._globals import (
    CODEBASE_URL,
    DANDI_ARCHIVE_URL,
    DEFAULT_DANDISET_VERSION,
    DEFAULT_PARAMS_KEY,
    PROVENANCE_KEY,
)
from ._manifest import ManifestFile, fetch_assets_jsonld, locate_dandiset_yaml, parse_assets_jsonld, source_digest
from ._pipeline import (
    ParameterSet,
    Pipeline,
    load_parameters,
    load_pipeline,
)
from ._steps import DandisetSteps, DandisetStepsError, load_dandiset_steps
from ._version_code import IMAGE_COMMAND, parse_image_command_version, parse_version_code

__all__ = [
    "CAPSULES_DIRECTORY",
    "CAPSULE_NAME_RE",
    "CODE",
    "DANDISET_YAML",
    "DATASET_DESCRIPTION",
    "DERIVATIVES",
    "ENVIRONMENTS",
    "LATEST",
    "LEGACY_CAPSULES_DIRECTORIES",
    "LEGACY_LATEST",
    "LOGS",
    "RUN_RECORD",
    "RUN_SCRIPT",
    "SCRIPT_COMMAND",
    "SOURCEDATA",
    "SPECIFICATION",
    "SUBMITTED_MARKER_PREFIX",
    "Capsule",
    "CapsulePlan",
    "build_run_script",
    "build_specification",
    "capsule_inputs",
    "capsule_name",
    "is_up_to_date",
    "plan_capsule",
    "ran_on",
    "read_dataset_description",
    "read_provenance",
    "up_to_date_reason",
    "write_specification",
]

# What a capsule holds at its root.
SOURCEDATA = "sourcedata"
CODE = "code"
LOGS = "logs"
DERIVATIVES = "derivatives"
# The image is registered under code/, which BIDS does not look into. It is the capsule's, not one run's.
ENVIRONMENTS = "envs"
RUN_RECORD = "run.json"
SUBMITTED_MARKER_PREFIX = "submitted_date-"
# As the archive names it on S3, in dandisets/{dandiset_id}/{version}/.
_MANIFEST_SUFFIX = "assets.jsonld"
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

# How the image is run, and the step that every capsule runs in it: the image's own command.
_CONTAINER_OPTIONS = ("--cleanenv",)
SPECIFICATION = "capsule.toml"
# The run of a capsule, as the two commands of this package that a job runs, one after the other.
RUN_SCRIPT = "run.sh"
# What each line of that script starts with: the framework's command line, and this package's group on it.
SCRIPT_COMMAND = "generic-stamped-capsule dandi-validations"
_VALIDATE_STEP = "validate"
# What that command writes, which the image's command and this code must agree on (a test checks it).
_RESULTS = f"{DERIVATIVES}/validation.jsonl"
_SUMMARY = f"{DERIVATIVES}/validation_summary.txt"
_CONTAINER_VERSIONS = f"{LOGS}/container_versions.json"
# GitHub refuses any file over 100 MiB. Results over it are kept gzipped only.
_GITHUB_FILE_SIZE_LIMIT = 100 * 1024 * 1024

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
            The manifest, ``sourcedata/{dandiset_id}.assets.jsonld``.

        """
        return self.sourcedata_directory / f"{self.dandiset_id}.{_MANIFEST_SUFFIX}"

    @property
    def source_dataset_directory(self) -> pathlib.Path:
        """
        Locate the dataset of the Dandiset that is minted from the manifest and validated.

        Returns
        -------
        pathlib.Path
            The directory, ``sourcedata/{dandiset_id}``.

        """
        return self.sourcedata_directory / self.dandiset_id

    @property
    def dandiset_yaml_path(self) -> pathlib.Path:
        """
        Locate the Dandiset's ``dandiset.yaml``, at the root of the dataset that is minted.

        Returns
        -------
        pathlib.Path
            The file.

        """
        return self.source_dataset_directory / DANDISET_YAML

    def relative(self, path: pathlib.Path, /) -> str:
        """
        Name a path of the capsule as the capsule's records do, relative to its root.

        Parameters
        ----------
        path : pathlib.Path
            A path inside the capsule.

        Returns
        -------
        str
            The path, relative to the capsule, in POSIX form.

        """
        return path.relative_to(self.path).as_posix()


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
        Where the Dandiset's ``dandiset.yaml`` is downloaded from, when its dataset is minted.
    number_of_assets : int
        How many assets the manifest lists, each of which is minted.
    steps : DandisetSteps or None
        The steps that the Dandiset's repository adds to its capsules, if any.

    """

    capsule: Capsule
    pipeline: Pipeline
    parameters: ParameterSet
    inputs: dict
    assets_jsonld: ManifestFile
    dandiset_yaml_url: str
    number_of_assets: int
    steps: DandisetSteps | None = None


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
    parameter set, the digest of the Dandiset's files (each asset's path, size and SHA-256), and
    the digest of the steps that the Dandiset's repository adds, in ``code/`` on its main.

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
        Where ``dandiset.yaml`` is downloaded from, if not the archive's current one.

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

    steps = load_dandiset_steps(repository_root)
    inputs = capsule_inputs(
        pipeline=pipeline,
        parameters=parameters,
        dandiset_version=dandiset_version,
        digest=source_digest(assets),
    )
    # A capsule without steps of its Dandiset's own records none, so adding, changing or removing
    # them all read as other inputs.
    inputs["steps"] = steps.digest if steps is not None else None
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
        steps=steps,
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
    return generic_stamped_capsule.capsule_status(plan.capsule.path) == "successful" and ran_on(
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


def _params_file_name(*, pipeline: Pipeline, parameters: ParameterSet) -> str:
    # Named as BIDS names a file: what it configures, which set it is, then what it is.
    return f"pipeline-{pipeline.name}_desc-{parameters.key}_parameters.json"


def _without_none(value: object, /) -> object:
    # TOML has no null, so a value that is not known is left out, as format_toml would leave it.
    if isinstance(value, dict):
        return {key: _without_none(item) for key, item in value.items() if item is not None}
    return value


def _provenance(*, plan: CapsulePlan, image_digest: str | None, now: datetime.datetime) -> dict:
    capsule, pipeline = plan.capsule, plan.pipeline
    codebase_revision = _codebase_revision(pipeline.codebase_version)
    provenance = {
        "dandiset_id": capsule.dandiset_id,
        **plan.inputs,
        # The shape of the archive's `validatedRequiredVersions` (dandi/dandi-archive#2987).
        "validator_versions": parse_version_code(pipeline.version_code),
        # The version of the image's own command, which validates the Dandiset.
        "image_version": parse_image_command_version(pipeline.version_code),
        "image": pipeline.image_reference,
        "image_digest": image_digest,
        "branch": capsule.tag,
        "sourcedata": {
            "path": SOURCEDATA,
            "manifest": capsule.relative(capsule.manifest_path),
            "manifest_url": plan.assets_jsonld.url,
            "dandiset_yaml": capsule.relative(capsule.dandiset_yaml_path),
            "dandiset_yaml_url": plan.dandiset_yaml_url,
            "dataset": capsule.relative(capsule.source_dataset_directory),
        },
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
    return _without_none(provenance)  # type: ignore[return-value]


def build_specification(
    *,
    plan: CapsulePlan,
    image: str,
    image_digest: str | None,
    manifest_location: str,
    time_limit_minutes: float = 0,
    now: datetime.datetime,
) -> dict:
    """
    Write the specification of a capsule's next run, for generic-stamped-capsule.

    Its run is ``code/run.sh`` (see ``build_run_script``), whose two commands read this
    specification. Its source is the Dandiset, minted from its manifest with its ``dandiset.yaml``
    beside its assets. Its operation is one command of the dandi-validation image, ``dandi-validation run``,
    which checks the image, validates the Dandiset, streaming the content of its assets itself
    (``dandi validate --missing-file-content=stream``), and summarizes the results, which are then
    gzipped. The steps that the Dandiset's repository adds run after it. Only the ``dandiset.yaml``
    is downloaded, by which dandi validate finds the Dandiset's root.

    Parameters
    ----------
    plan : CapsulePlan
        The plan of the run.
    image : str
        Where Apptainer gets the image: a SIF file, or a URL.
    image_digest : str or None
        The digest of the image on its registry, for the provenance.
    manifest_location : str
        Where the manifest was read from: the URL of its S3 version, or a file.
    time_limit_minutes : float, default=0
        Stop the run after this many minutes (0 for no limit).
    now : datetime.datetime
        When the run is formed.

    Returns
    -------
    dict
        The specification, as the TOML document of the capsule's ``code/capsule.toml``.

    """
    capsule, pipeline = plan.capsule, plan.pipeline
    params_file_name = _params_file_name(pipeline=pipeline, parameters=plan.parameters)
    dandiset_version = plan.inputs["dandiset_version"]
    return {
        "capsule": {
            "name": pipeline.name,
            "description": f"dandi validate (streaming) of Dandiset {capsule.dandiset_id} ({dandiset_version})",
        },
        "sources": [
            {
                "name": capsule.dandiset_id,
                "manifest": manifest_location,
                "format": "dandi",
                "url": f"{DANDI_ARCHIVE_URL}/dandiset/{capsule.dandiset_id}/{dandiset_version}",
                "version": dandiset_version,
                # dandi validate finds the Dandiset's root by it, and the manifest does not list it.
                "files": [{"path": DANDISET_YAML, "url": plan.dandiset_yaml_url}],
            },
        ],
        "container": {"name": pipeline.container_name, "image": image, "options": list(_CONTAINER_OPTIONS)},
        "run": {
            "code": [RUN_SCRIPT, params_file_name, *(path.name for path in (plan.steps.code if plan.steps else ()))],
            "stream": "adapter",
            "fetch": [capsule.relative(capsule.dandiset_yaml_path)],
            "timeout": time_limit_minutes,
            # The results are read on GitHub, and downloaded gzipped, which GitHub serves as they are.
            "gzip": [_RESULTS],
            "size_limit": _GITHUB_FILE_SIZE_LIMIT,
        },
        "steps": _steps(plan),
        "dataset_description": {
            "Name": (
                f"DANDI Validations: dandi validate of Dandiset {capsule.dandiset_id} with {pipeline.image_reference}"
            ),
            "GeneratedBy": [
                {
                    "Name": "dandi validate",
                    "Description": (
                        "DANDI CLI validation, streaming the content of annexed files through datalad-fuse "
                        f"adapters ({pipeline.dandi_cli_reference or pipeline.dandi_cli_repository})."
                    ),
                    "Version": pipeline.dandi_cli_commit,
                    "CodeURL": pipeline.dandi_cli_code_url,
                },
                {
                    "Name": "DANDI Validations: Container",
                    "Description": "The dandi-validation image, tagged by its validator version code.",
                    "Version": pipeline.version_code,
                    "CodeURL": (
                        f"{pipeline.image_reference}@{image_digest}" if image_digest else pipeline.image_reference
                    ),
                    "Container": {
                        "Type": "docker",
                        "Tag": pipeline.version_code,
                        "URI": pipeline.docker_url(image_digest),
                    },
                },
                {
                    "Name": "DANDI Validations: Code",
                    "Description": "Orchestration of validation jobs on GitHub Actions.",
                    "Version": _codebase_revision(pipeline.codebase_version),
                    "CodeURL": CODEBASE_URL,
                },
            ],
            PROVENANCE_KEY: _provenance(plan=plan, image_digest=image_digest, now=now),
        },
    }


def _steps(plan: CapsulePlan, /) -> list[dict]:
    params_file_name = _params_file_name(pipeline=plan.pipeline, parameters=plan.parameters)
    validate = {
        "name": _VALIDATE_STEP,
        "command": [
            IMAGE_COMMAND,
            "run",
            plan.capsule.dandiset_id,
            "--parameters",
            f"{CODE}/{params_file_name}",
            "--tag",
            plan.pipeline.version_code,
        ],
        "outputs": [_CONTAINER_VERSIONS, _RESULTS, _SUMMARY],
    }
    return [validate, *(plan.steps.steps if plan.steps else ())]


def build_run_script(plan: CapsulePlan, /) -> str:
    """
    Write the run of a capsule as the script that a job runs in it, ``code/run.sh``.

    Each of its two lines is a recorded operation of the capsule, run through the framework's
    command line with the group that this package adds to it (see ``_commands``): ``setup`` mints
    the Dandiset's dataset in its folder, and ``validate`` validates that folder in the image.
    Both read the rest from the capsule's specification, so the Dandiset is all that differs
    between the scripts of two capsules.

    Parameters
    ----------
    plan : CapsulePlan
        The plan of the run.

    Returns
    -------
    str
        The script.

    """
    capsule = plan.capsule
    folder = capsule.relative(capsule.source_dataset_directory)
    return (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        "\n"
        f"{SCRIPT_COMMAND} setup --dandiset-id {capsule.dandiset_id} --dandiset-folder {folder}\n"
        f"{SCRIPT_COMMAND} validate --dandiset-folder {folder}\n"
    )


def write_specification(*, specification: dict, plan: CapsulePlan, directory: pathlib.Path) -> pathlib.Path:
    """
    Write a run's specification with the files it names, as an operation's directory.

    Parameters
    ----------
    specification : dict
        The specification (see ``build_specification``).
    plan : CapsulePlan
        The plan of the run, whose parameter set the run reads, with what the steps of the
        Dandiset's own run.
    directory : pathlib.Path
        Where to write them.

    Returns
    -------
    pathlib.Path
        The specification's file, which ``generic_stamped_capsule.load_spec`` reads.

    Raises
    ------
    DandisetStepsError
        If the Dandiset's own code holds a file named as one that every capsule's ``code/`` holds.

    """
    directory.mkdir(parents=True, exist_ok=True)
    params_file_name = _params_file_name(pipeline=plan.pipeline, parameters=plan.parameters)
    shutil.copyfile(plan.parameters.file_path, directory / params_file_name)
    (directory / RUN_SCRIPT).write_text(build_run_script(plan))
    (directory / RUN_SCRIPT).chmod(0o755)
    for path in plan.steps.code if plan.steps else ():
        if path.name in {params_file_name, SPECIFICATION, RUN_SCRIPT}:
            message = f"A Dandiset's code/ cannot hold {path.name}, which every capsule's code/ holds."
            raise DandisetStepsError(message)
        shutil.copyfile(path, directory / path.name)
    specification_path = directory / SPECIFICATION
    specification_path.write_text(generic_stamped_capsule.format_toml(specification))
    return specification_path
