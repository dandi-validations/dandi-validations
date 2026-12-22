"""Read the pinned pipeline (container image and dandi-cli commit) and its registered parameter sets."""

import dataclasses
import hashlib
import importlib.metadata
import json
import os
import pathlib

from ._globals import CODEBASE_URL
from ._version_code import build_capsule_tag

__all__ = [
    "CAPSULE_CODE_DIRECTORY",
    "REPOSITORY_TEMPLATE_DIRECTORY",
    "TEMPLATES_DIRECTORY",
    "ParameterSet",
    "Pipeline",
    "load_parameters",
    "load_pipeline",
]

_PACKAGE_DIRECTORY = pathlib.Path(__file__).parent
_PIPELINE_FILE_PATH = _PACKAGE_DIRECTORY / "pipeline.json"
_PARAMS_DIRECTORY = _PACKAGE_DIRECTORY / "params"
TEMPLATES_DIRECTORY = _PACKAGE_DIRECTORY / "templates"
CAPSULE_CODE_DIRECTORY = _PACKAGE_DIRECTORY / "capsule_code"
REPOSITORY_TEMPLATE_DIRECTORY = _PACKAGE_DIRECTORY / "repository_template"
_CODEBASE_VERSION_OVERRIDE_VARIABLE = "DANDI_VALIDATIONS_CODEBASE_VERSION"
_VERSION_CODE_OVERRIDE_VARIABLE = "DANDI_VALIDATIONS_VERSION_CODE"


@dataclasses.dataclass(frozen=True)
class Pipeline:
    """
    Describe what a job runs: the container, the dandi-cli inside it, and the code that runs it.

    Attributes
    ----------
    name : str
        The pipeline's name, as in the capsule's name (``dandi+validate``).
    container_name : str
        The container's name in DataLad (``dandi-validation``).
    container_image : str
        The image, with its registry.
    version_code : str
        The image's validator version code, which is its tag in the registry.
    dandi_cli_repository : str
        The URL of dandi-cli's repository.
    dandi_cli_commit : str
        The dandi-cli commit installed in the image.
    dandi_cli_reference : str
        Where that commit comes from (e.g., a pull request).
    codebase_version : str
        The version of dandi-validations that forms and runs the job.

    """

    name: str
    container_name: str
    container_image: str
    version_code: str
    dandi_cli_repository: str
    dandi_cli_commit: str
    dandi_cli_reference: str
    codebase_version: str

    @property
    def capsule_tag(self) -> str:
        """
        Name the capsule of a job by its image and the version of dandi-validations.

        Returns
        -------
        str
            The capsule's tag, ``<version code>v<codebase version>``, which names its branch.

        """
        return build_capsule_tag(version_code=self.version_code, codebase_version=self.codebase_version)

    @property
    def image_reference(self) -> str:
        """
        Name the image by its tag.

        Returns
        -------
        str
            The image's reference, ``<image>:<tag>``.

        """
        return f"{self.container_image}:{self.version_code}"

    @property
    def sif_tag(self) -> str:
        """
        Name the image as an Apptainer SIF, in the registry and among the releases.

        Returns
        -------
        str
            The SIF's tag, ``sif-<version code>``.

        """
        return f"sif-{self.version_code}"

    @property
    def sif_url(self) -> str:
        """
        Locate the image as an Apptainer SIF, which the build workflow publishes with ORAS.

        Returns
        -------
        str
            The ``oras://`` URL of the SIF.

        """
        return f"oras://{self.container_image}:{self.sif_tag}"

    @property
    def sif_release_url(self) -> str:
        """
        Locate the same SIF where it downloads without a token, which git-annex needs.

        The build workflow publishes it, with its SHA-256 at the same URL plus ``.sha256``, as the
        release ``sif-<version code>`` of this codebase's repository.

        Returns
        -------
        str
            The ``https://`` URL of the SIF.

        """
        return f"{CODEBASE_URL}/releases/download/{self.sif_tag}/{self.container_name}_{self.version_code}.sif"

    @property
    def dandi_cli_code_url(self) -> str:
        """
        Locate the dandi-cli code installed in the image.

        Returns
        -------
        str
            The URL of the commit's tree on GitHub.

        """
        return f"{self.dandi_cli_repository}/tree/{self.dandi_cli_commit}"

    def docker_url(self, digest: str | None = None, /) -> str:
        """
        Locate the OCI image, by digest when it is known.

        Parameters
        ----------
        digest : str or None, default=None
            The image's digest.

        Returns
        -------
        str
            The ``docker://`` URL of the image.

        """
        if digest:
            return f"docker://{self.container_image}@{digest}"
        return f"docker://{self.image_reference}"


def load_pipeline() -> Pipeline:
    """
    Read the pinned pipeline, run by the installed version of dandi-validations.

    The ``DANDI_VALIDATIONS_CODEBASE_VERSION`` environment variable stands in for the installed
    version, and ``DANDI_VALIDATIONS_VERSION_CODE`` for the pinned image's version code, e.g. so
    that the tests' expected output does not change with every release or every new image.

    Returns
    -------
    Pipeline
        The pipeline.

    """
    content = json.loads(_PIPELINE_FILE_PATH.read_text())
    return Pipeline(
        name=content["pipeline"],
        container_name=content["container"]["name"],
        container_image=content["container"]["image"].lower(),
        version_code=os.environ.get(_VERSION_CODE_OVERRIDE_VARIABLE) or content["container"]["version"],
        dandi_cli_repository=content["dandi_cli"]["repository"],
        dandi_cli_commit=content["dandi_cli"]["commit"],
        dandi_cli_reference=content["dandi_cli"].get("reference", ""),
        codebase_version=(
            os.environ.get(_CODEBASE_VERSION_OVERRIDE_VARIABLE) or importlib.metadata.version("dandi-validations")
        ),
    )


@dataclasses.dataclass(frozen=True)
class ParameterSet:
    """
    Describe a registered parameter set for ``dandi validate``.

    Attributes
    ----------
    key : str
        The name of the set, as in its file ``params/{key}.json``.
    file_path : pathlib.Path
        The set's file.
    values : dict
        The parameters.

    """

    key: str
    file_path: pathlib.Path
    values: dict

    @property
    def identifier(self) -> str:
        """
        Identify the content of the set, so that editing a parameter set forms new jobs.

        Returns
        -------
        str
            The first seven hexadecimal digits of the file's MD5.

        """
        return hashlib.md5(self.file_path.read_bytes(), usedforsecurity=False).hexdigest()[:7]


def load_parameters(key: str, /) -> ParameterSet:
    """
    Read a registered parameter set.

    Parameters
    ----------
    key : str
        The name of the set.

    Returns
    -------
    ParameterSet
        The parameter set.

    Raises
    ------
    ValueError
        If no parameter set of that name is registered.

    """
    file_path = _PARAMS_DIRECTORY / f"{key}.json"
    if not file_path.exists():
        registered = sorted(path.stem for path in _PARAMS_DIRECTORY.glob("*.json"))
        message = f"Parameter set {key!r} is not registered. Registered parameter sets: {registered}."
        raise ValueError(message)
    return ParameterSet(key=key, file_path=file_path, values=json.loads(file_path.read_text()))
