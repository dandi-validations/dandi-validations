import dataclasses
import datetime
import importlib.resources
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

import pytest

from dandi_validations import load_pipeline, sync_repository

DANDISET_YAML_URL = "https://dandiarchive.s3.amazonaws.com/dandisets/000123/draft/dandiset.yaml?versionId=v1"

# The example Dandiset of the integration tests (see tests/README.md).
TESTS_DIRECTORY = pathlib.Path(__file__).parent
# The installed package, for the files it holds beside its modules.
PACKAGE_DIRECTORY = pathlib.Path(str(importlib.resources.files("dandi_validations")))
EXAMPLE_DANDISET_ID = "000006"
EXAMPLE_MANIFEST_DIRECTORY = TESTS_DIRECTORY / "example_dandiset" / EXAMPLE_DANDISET_ID

BIDS_VALIDATOR = "bids-validator-deno"
# Where scripts/e2e_local.sh leaves the image it builds, for the tests that run it.
IMAGE_CACHE_VARIABLE = "DANDI_VALIDATIONS_IMAGE_CACHE"

# Everything a job would read from its clock or its environment, fixed.
NOW = datetime.datetime(2026, 11, 5, 20, 31, 5, tzinfo=datetime.UTC)
ENVIRONMENT = {
    "GIT_AUTHOR_NAME": "github-actions[bot]",
    "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "github-actions[bot]",
    "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
    "GIT_AUTHOR_DATE": NOW.isoformat(),
    "GIT_COMMITTER_DATE": NOW.isoformat(),
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": f"dandi-validations/{EXAMPLE_DANDISET_ID}",
    "GITHUB_RUN_ID": "1",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_WORKFLOW": "Validate",
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_SHA": "0" * 40,
    "RUNNER_NAME": "GitHub Actions 1",
    "RUNNER_OS": "Linux",
    "RUNNER_ARCH": "X64",
    "ImageOS": "ubuntu24",
    "ImageVersion": "20261101.1",
    "DANDI_VALIDATIONS_CODEBASE_COMMIT": "0" * 40,
    # The first release, so that the capsule's tag, branch and directory don't change with every release.
    "DANDI_VALIDATIONS_CODEBASE_VERSION": "0.1.0",
    "DANDI_VALIDATIONS_IMAGE_DIGEST": "sha256:" + "0" * 64,
}


def make_asset(
    *,
    path: str,
    sha256: str | None = "a" * 64,
    size: int = 10,
    encoding_format: str = "application/x-nwb",
) -> dict:
    """Describe an asset as the archive's ``assets.jsonld`` does."""
    identifier = f"id-{path.replace('/', '-')}"
    digest = {"dandi:dandi-etag": "etag-1"}
    if sha256 is not None:
        digest["dandi:sha2-256"] = sha256
    return {
        "path": path,
        "identifier": identifier,
        "contentSize": size,
        "encodingFormat": encoding_format,
        "contentUrl": [
            f"https://api.dandiarchive.org/api/assets/{identifier}/download/",
            f"https://dandiarchive.s3.amazonaws.com/blobs/abc/def/{identifier}",
        ],
        "digest": digest,
    }


def validate_bids(dataset: pathlib.Path, /) -> dict[str, list[str]]:
    """
    Run the BIDS validator on a dataset, and on each dataset directly under its ``derivatives/``.

    ``--recursive`` finds the datasets under ``derivatives/``, but reads no ``.bidsignore`` of
    theirs, so each of them is validated again on its own. The test is skipped without the
    validator, which the ``test`` extra installs.

    Returns
    -------
    dict[str, list[str]]
        The errors of each dataset validated, by its path in the dataset, which is ``/`` for the
        dataset itself. Warnings are left out.

    """
    if shutil.which(BIDS_VALIDATOR) is None:
        pytest.skip(f"Needs {BIDS_VALIDATOR}, which the test extra installs.")
    report = _bids_report(dataset=dataset, recursive=True)
    reports = {"/": report}
    for location in report.get("derivativesSummary", {}):
        reports[location] = _bids_report(dataset=dataset / location.strip("/"), recursive=False)
    errors = {}
    for location, dataset_report in reports.items():
        issues = [issue for issue in dataset_report["issues"]["issues"] if issue["severity"] == "error"]
        errors[location] = sorted(f"{issue['code']} {issue.get('location')}" for issue in issues)
    return errors


def _bids_report(*, dataset: pathlib.Path, recursive: bool) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        report_file = pathlib.Path(directory) / "report.json"
        command = [BIDS_VALIDATOR, str(dataset), "--format", "json", "--outfile", str(report_file)]
        if recursive:
            command.append("--recursive")
        subprocess.run(command, check=False, capture_output=True)
        return json.loads(report_file.read_text())


def require_image() -> str:
    """
    Skip the test unless Apptainer and the pinned image are there, as ``scripts/e2e_local.sh`` provides them.

    Returns
    -------
    str
        The directory that holds the image.

    """
    pipeline = load_pipeline()
    image_cache = os.environ.get(IMAGE_CACHE_VARIABLE, "")
    image = pathlib.Path(image_cache) / f"{pipeline.container_name}_{pipeline.version_code}.sif"
    if not image_cache or not image.is_file() or shutil.which("apptainer") is None:
        pytest.skip(f"Needs Apptainer and the image in ${IMAGE_CACHE_VARIABLE}, as scripts/e2e_local.sh provides.")
    return image_cache


def git(*arguments: str, cwd: pathlib.Path) -> str:
    """
    Run git.

    Returns
    -------
    str
        Its output.

    """
    return subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True).stdout


@dataclasses.dataclass(frozen=True)
class World:
    """
    Stand in for github.com locally, next to a runner's clone of a Dandiset's repository.

    Attributes
    ----------
    github : pathlib.Path
        The directory that stands in for https://github.com/.
    runner : pathlib.Path
        The runner's clone of the Dandiset's repository.
    dandiset_id : str
        The Dandiset, which is the example unless a test asks for another.

    """

    github: pathlib.Path
    runner: pathlib.Path
    dandiset_id: str = EXAMPLE_DANDISET_ID

    @property
    def repository(self) -> pathlib.Path:
        """Locate the Dandiset's repository, such as https://github.com/dandi-validations/000006."""
        return self.github / "dandi-validations" / self.dandiset_id

    @property
    def manifest_directory(self) -> pathlib.Path:
        """Locate the copy of the example's manifest, where the image can read its dandiset.yaml."""
        return self.github.parent / "example"


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the commits made by the code under test an identity, which CI runners lack."""
    for variable, value in {
        "GIT_AUTHOR_NAME": "dandi-validations tests",
        "GIT_AUTHOR_EMAIL": "tests@example.org",
        "GIT_COMMITTER_NAME": "dandi-validations tests",
        "GIT_COMMITTER_EMAIL": "tests@example.org",
    }.items():
        monkeypatch.setenv(variable, value)


@pytest.fixture(autouse=True)
def offline_image_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep capsule preparation from asking GHCR for the image's digest."""
    monkeypatch.setenv("DANDI_VALIDATIONS_IMAGE_DIGEST", "sha256:" + "0" * 64)


@pytest.fixture
def assets_jsonld() -> bytes:
    """Describe two assets."""
    assets = [
        make_asset(path="sub-02/sub-02_ses-1.nwb", sha256="b" * 64),
        make_asset(path="sub-01/sub-01_ses-1.nwb", sha256="c" * 64),
    ]
    return json.dumps(assets).encode()


@pytest.fixture
def dandiset_yaml_url() -> str:
    """Locate the Dandiset's dandiset.yaml, which the run downloads."""
    return DANDISET_YAML_URL


@pytest.fixture
def git_repository(tmp_path: pathlib.Path) -> pathlib.Path:
    """Start an empty git repository."""
    root = tmp_path / "000123"
    root.mkdir()
    subprocess.run(["git", "init", "--quiet", "-b", "main", str(root)], check=True)
    return root


def build_world(*, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, dandiset_id: str) -> World:
    """
    Stand in for github.com with local repositories, so jobs push nowhere real and are deterministic.

    git rewrites every https://github.com/ URL to a local directory, so the URLs the code records
    are the real ones.

    Returns
    -------
    World
        The stand-ins, with the Dandiset's repository synced from the template and cloned.

    """
    github = tmp_path / "github"
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[init]\n\tdefaultBranch = main\n"
        '[protocol "file"]\n\tallow = always\n'
        f'[url "file://{github}/"]\n\tinsteadOf = https://github.com/\n',
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for variable, value in ENVIRONMENT.items():
        monkeypatch.setenv(variable, value)
    monkeypatch.setenv("GITHUB_REPOSITORY", f"dandi-validations/{dandiset_id}")

    stand_ins = World(github=github, runner=tmp_path / "runner", dandiset_id=dandiset_id)
    stand_ins.repository.parent.mkdir(parents=True)
    git("init", "--quiet", "--bare", "-b", "main", str(stand_ins.repository), cwd=tmp_path)
    sync_work = tmp_path / "sync"
    sync_work.mkdir()
    url = f"https://github.com/dandi-validations/{dandiset_id}"
    sync_repository(dandiset_id=dandiset_id, remote_url=url, codebase_ref="main", work_directory=sync_work)
    git("clone", "--quiet", url, str(stand_ins.runner), cwd=tmp_path)
    return stand_ins


@pytest.fixture
def world(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """
    Stand in for github.com for the example, with a copy of its frozen manifest, so jobs run offline.

    Returns
    -------
    World
        The stand-ins, with the example's repository synced from the template and cloned.

    """
    stand_ins = build_world(tmp_path=tmp_path, monkeypatch=monkeypatch, dandiset_id=EXAMPLE_DANDISET_ID)
    shutil.copytree(EXAMPLE_MANIFEST_DIRECTORY, stand_ins.manifest_directory)
    return stand_ins
