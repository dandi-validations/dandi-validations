import dataclasses
import datetime
import importlib.resources
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import tempfile
import unittest.mock

import pytest

from dandi_validations import Capsule, Pipeline, load_pipeline, run_job, sync_repository

DANDISET_YAML_URL = "https://dandiarchive.s3.amazonaws.com/dandisets/000123/draft/dandiset.yaml?versionId=v1"

# The example Dandiset of the integration tests (see tests/README.md).
TESTS_DIRECTORY = pathlib.Path(__file__).parent
# The installed package, for the files it holds beside its modules.
PACKAGE_DIRECTORY = pathlib.Path(str(importlib.resources.files("dandi_validations")))
EXAMPLE_DANDISET_ID = "000006"
EXAMPLE_MANIFEST_DIRECTORY = TESTS_DIRECTORY / "example_dandiset" / EXAMPLE_DANDISET_ID / "archive"
# The S3 version of the example's dandiset.yaml, which serves exactly the frozen copy beside its
# manifest, and which a job downloads when it mints the example's dataset.
EXAMPLE_DANDISET_YAML_URL = "https://dandiarchive.s3.amazonaws.com/dandisets/000006/draft/dandiset.yaml?versionId=UD1Ot2kW1A3j2_Wy5vSM9e4c75H6sf7g"

# The image the examples' expected repositories were made with, which stands in for the one that
# pipeline.json pins, so that a new image doesn't rename or change them. It is the first image that
# holds the dandi-validation command, which every capsule runs.
EXAMPLE_VERSION_CODE = "d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.1x0.1.0"
VERSION_CODE_VARIABLE = "DANDI_VALIDATIONS_VERSION_CODE"

BIDS_VALIDATOR = "bids-validator-deno"
# Where scripts/e2e_local.sh leaves the image it builds, for the tests that run it.
IMAGE_CACHE_VARIABLE = "DANDI_VALIDATIONS_IMAGE_CACHE"
# What stands in for the image when a test only claims a capsule, which names its image without reading it.
STAND_IN_IMAGE = b"a stand-in image"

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


@dataclasses.dataclass(frozen=True)
class ExampleDandiset:
    """
    Name a Dandiset whose repository, after one validation, is kept in tests to be read and compared with.

    Attributes
    ----------
    dandiset_id : str
        The Dandiset, whose inputs are in ``example_dandiset/{dandiset_id}/``. They are what a job
        reads, not a capsule: ``archive/`` is what the archive's S3 bucket serves for its draft, and
        ``main/`` is what its repository holds on main beside what the template gives it.
    dandiset_yaml_url : str
        The S3 version of its ``dandiset.yaml``, which serves exactly the frozen copy.
    expected_repository : pathlib.Path
        What its repository holds after one validation, branch by branch.

    """

    dandiset_id: str
    dandiset_yaml_url: str
    expected_repository: pathlib.Path

    @property
    def manifest_directory(self) -> pathlib.Path:
        """
        Locate the frozen manifest, as the archive's S3 bucket serves it in ``dandisets/{dandiset_id}/draft/``.

        Returns
        -------
        pathlib.Path
            The directory that holds ``assets.jsonld`` and ``dandiset.yaml``.

        """
        return TESTS_DIRECTORY / "example_dandiset" / self.dandiset_id / "archive"

    @property
    def code_directory(self) -> pathlib.Path:
        """
        Locate the steps that the Dandiset's repository adds to its capsules.

        Returns
        -------
        pathlib.Path
            What its main holds in ``code/``, which only a Dandiset with steps of its own has.

        """
        return TESTS_DIRECTORY / "example_dandiset" / self.dandiset_id / "main" / "code"


# The first is a Dandiset as most are: its capsule runs the image's command, and nothing else. The
# second adds a step of its own, with the script it runs.
EXAMPLES = (
    ExampleDandiset(
        dandiset_id=EXAMPLE_DANDISET_ID,
        dandiset_yaml_url=EXAMPLE_DANDISET_YAML_URL,
        expected_repository=TESTS_DIRECTORY / "expected_repository_1",
    ),
    ExampleDandiset(
        dandiset_id="000027",
        dandiset_yaml_url="https://dandiarchive.s3.amazonaws.com/dandisets/000027/draft/dandiset.yaml?versionId=Eem85nJe_XBDrYIvxP5PbjzDt89tDZJ3",
        expected_repository=TESTS_DIRECTORY / "expected_repository_2",
    ),
)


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


def validate_bids(dataset: pathlib.Path, /) -> list[str]:
    """
    Run the BIDS validator on a dataset.

    The test is skipped without the validator, which the ``test`` extra installs.

    Returns
    -------
    list[str]
        The dataset's errors, each as its code and location. Warnings are left out.

    """
    if shutil.which(BIDS_VALIDATOR) is None:
        pytest.skip(f"Needs {BIDS_VALIDATOR}, which the test extra installs.")
    with tempfile.TemporaryDirectory() as directory:
        report_file = pathlib.Path(directory) / "report.json"
        command = [BIDS_VALIDATOR, str(dataset), "--format", "json", "--outfile", str(report_file)]
        subprocess.run(command, check=False, capture_output=True)
        report = json.loads(report_file.read_text())
    issues = [issue for issue in report["issues"]["issues"] if issue["severity"] == "error"]
    return sorted(f"{issue['code']} {issue.get('location')}" for issue in issues)


def require_image() -> str:
    """
    Skip the test unless Apptainer and the image jobs run are there, as ``scripts/e2e_local.sh`` provides them.

    In the example's world, that is the example's image rather than the one pipeline.json pins.

    Returns
    -------
    str
        The directory that holds the image.

    """
    pipeline = load_pipeline()
    image_cache = os.environ.get(IMAGE_CACHE_VARIABLE, "")
    image = pathlib.Path(image_cache) / f"{pipeline.container_name}_{pipeline.version_code}.sif"
    stand_in = image.is_file() and image.stat().st_size == len(STAND_IN_IMAGE)
    if not image_cache or not image.is_file() or stand_in or shutil.which("apptainer") is None:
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


@pytest.fixture(autouse=True)
def offline_image_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a job from asking GitHub whether the image is published as a release, which it is taken not to be."""
    monkeypatch.setattr("dandi_validations._run._is_published", lambda _url: False)


def claim_capsule(
    *,
    root: pathlib.Path,
    assets_jsonld: bytes | None,
    dandiset_yaml_url: str,
    dandiset_id: str = "000123",
    force: bool = False,
    now: datetime.datetime = NOW,
    pipeline: Pipeline | None = None,
) -> Capsule | None:
    """
    Form and claim a capsule in a local clone of a Dandiset's repository, as a job does before it runs.

    Without ``assets_jsonld``, the job reads the manifest from the archive's S3 bucket, as it does
    on a runner.

    Returns
    -------
    Capsule or None
        The capsule, or None when the job had nothing to claim.

    """
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".git").exists():
        git("init", "--quiet", "-b", "main", str(root), cwd=root.parent)
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root, check=False).returncode != 0:
        git("commit", "--quiet", "--allow-empty", "-m", "Start main", cwd=root)
    manifest_directory = None
    if assets_jsonld is not None:
        manifest_directory = root.parent / f"manifest-{secrets.token_hex(4)}"
        manifest_directory.mkdir()
        (manifest_directory / "assets.jsonld").write_bytes(assets_jsonld)
    pipeline = pipeline or load_pipeline()
    capsule = Capsule(
        repository_root=root,
        dandiset_id=dandiset_id,
        pipeline_name=pipeline.name,
        tag=pipeline.capsule_tag,
    )

    def head() -> str:
        reference = f"refs/heads/{capsule.tag}"
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", reference],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout.strip()

    before = head()
    with unittest.mock.patch("dandi_validations._capsule.load_pipeline", return_value=pipeline):
        exit_code = run_job(
            path=root,
            dandiset_id=dandiset_id,
            force=force,
            manifest_directory=manifest_directory,
            dandiset_yaml_url=dandiset_yaml_url,
            claim_only=True,
            now=now,
        )
    assert exit_code == 0
    return capsule if head() != before else None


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


def build_example_world(*, example: ExampleDandiset, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """
    Stand in for github.com for an example, with a copy of its frozen manifest, so jobs run offline.

    Jobs run the examples' image, not the one pipeline.json pins. The example's own steps, if it
    has any, are committed to its repository's main, as its maintainers would.

    Returns
    -------
    World
        The stand-ins, with the example's repository synced from the template and cloned.

    """
    monkeypatch.setenv(VERSION_CODE_VARIABLE, EXAMPLE_VERSION_CODE)
    stand_ins = build_world(tmp_path=tmp_path, monkeypatch=monkeypatch, dandiset_id=example.dandiset_id)
    shutil.copytree(example.manifest_directory, stand_ins.manifest_directory)
    # The example's dandiset.yaml is the frozen copy's S3 version, wherever its manifest comes from.
    monkeypatch.setattr("dandi_validations._capsule.locate_dandiset_yaml", lambda **_: example.dandiset_yaml_url)
    if not os.environ.get(IMAGE_CACHE_VARIABLE):
        # A job that is only claimed names its image without reading it, so a stand-in keeps it
        # from asking GitHub where the image is published.
        image_cache = tmp_path / "images"
        image_cache.mkdir()
        (image_cache / f"dandi-validation_{EXAMPLE_VERSION_CODE}.sif").write_bytes(STAND_IN_IMAGE)
        monkeypatch.setenv(IMAGE_CACHE_VARIABLE, str(image_cache))
    if example.code_directory.is_dir():
        shutil.copytree(example.code_directory, stand_ins.runner / "code")
        git("add", "code", cwd=stand_ins.runner)
        git("commit", "--quiet", "-m", "Add the steps of this Dandiset's own", cwd=stand_ins.runner)
        git("push", "--quiet", "origin", "main", cwd=stand_ins.runner)
    return stand_ins


@pytest.fixture
def world(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """
    Stand in for github.com for the first example, with a copy of its frozen manifest, so jobs run offline.

    Returns
    -------
    World
        The stand-ins, with the example's repository synced from the template and cloned.

    """
    return build_example_world(example=EXAMPLES[0], tmp_path=tmp_path, monkeypatch=monkeypatch)
