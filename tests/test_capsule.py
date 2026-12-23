"""
Behavior of capsules: where they are, what they are formed from, and when they are run again.

What a capsule contains is shown, file by file, by the expected output (see tests/README.md and
test_expected_output.py). Each capsule here is claimed as a job claims it, without running it.
"""

import dataclasses
import datetime
import os
import pathlib
import shutil
import subprocess
import sys
import tomllib

import generic_stamped_capsule
import pytest

from dandi_validations import (
    Capsule,
    Pipeline,
    build_specification,
    load_pipeline,
    plan_capsule,
    read_dataset_description,
    read_provenance,
    write_specification,
)

from .conftest import DANDISET_YAML_URL, NOW, PACKAGE_DIRECTORY, claim_capsule, git

CLAIM_MARKER = "code/submitted_date-2026+11+05_time-00+00+00"

# Plans a capsule with whichever copy of the package comes first on the path, and prints the
# version of dandi-validations that its provenance records.
RECORD_CODEBASE_VERSION = """\
import datetime
import pathlib
import sys

from dandi_validations import build_specification, plan_capsule

plan = plan_capsule(
    repository_root=pathlib.Path(sys.argv[1]),
    dandiset_id="000123",
    assets_jsonld=pathlib.Path(sys.argv[2]).read_bytes(),
    dandiset_yaml_url=sys.argv[3],
)
specification = build_specification(
    plan=plan,
    image="dandi-validation.sif",
    image_digest=None,
    manifest_location=sys.argv[2],
    now=datetime.datetime.now(tz=datetime.UTC),
)
print(specification["dataset_description"]["DandiValidations"]["codebase_version"])
"""


def _claimed(
    *,
    root: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
    force: bool = False,
    now: datetime.datetime = NOW,
    pipeline: Pipeline | None = None,
) -> Capsule:
    capsule = claim_capsule(
        root=root,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
        force=force,
        now=now,
        pipeline=pipeline,
    )
    assert capsule is not None
    return capsule


def _capsules(root: pathlib.Path, /) -> list[pathlib.Path]:
    return sorted((root / "derivatives" / "capsules").iterdir())


def _complete(capsule: Capsule, /) -> None:
    capsule.logs_directory.mkdir(exist_ok=True)
    (capsule.logs_directory / "run.json").write_text("{}")
    capsule.derivatives_directory.mkdir()
    (capsule.derivatives_directory / "validation.jsonl").write_text("")


def _generated_by(description: dict, name: str, /) -> dict:
    return next(entry for entry in description["GeneratedBy"] if entry["Name"] == name)


@pytest.mark.ai_generated
def test_capsule_has_its_own_study_dataset_description(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    capsule = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    description = read_dataset_description(capsule.path)
    assert description["DatasetType"] == "study"
    assert description["Name"].startswith("DANDI Validations: dandi validate of Dandiset 000123 with ")
    assert read_provenance(capsule.path) == description["DandiValidations"]
    # generic-stamped-capsule's own provenance of the run sits beside it.
    assert description["StampedCapsule"]["name"] == "dandi+validate"
    assert _generated_by(description, "dandi validate")["Version"] == load_pipeline().dandi_cli_commit
    # The repository's own dataset_description.json is left to the template.
    assert not (git_repository / "dataset_description.json").exists()


@pytest.mark.ai_generated
def test_capsule_keeps_what_the_dataset_to_validate_is_minted_from(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    capsule = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    assert capsule.manifest_path == capsule.path / "sourcedata" / "000123.assets.jsonld"
    assert capsule.manifest_path.read_bytes() == assets_jsonld
    # The manifest, and the URL of the dandiset.yaml it does not list. The run mints the dataset
    # from them, beside them, which a claimed capsule has yet to hold.
    files_manifest = capsule.sourcedata_directory / "000123.files.jsonl"
    assert sorted(capsule.sourcedata_directory.iterdir()) == [capsule.manifest_path, files_manifest]
    assert dandiset_yaml_url in files_manifest.read_text()
    assert sorted(path.name for path in capsule.code_directory.iterdir() if not path.name.startswith("submitted_")) == [
        "capsule.toml",
        "check_image.py",
        "pipeline-dandi+validate_desc-default_parameters.json",
        "summarize.py",
    ]
    # A manifest that was not downloaded from S3 has no URL, so none is recorded.
    assert read_provenance(capsule.path)["sourcedata"] == {
        "path": "sourcedata",
        "manifest": "sourcedata/000123.assets.jsonld",
        "dandiset_yaml": "sourcedata/000123/dandiset.yaml",
        "dandiset_yaml_url": dandiset_yaml_url,
        "dataset": "sourcedata/000123",
    }


@pytest.mark.ai_generated
def test_the_specification_mints_the_dandiset_and_validates_it_streaming(
    tmp_path: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    pipeline = load_pipeline()
    plan = plan_capsule(
        repository_root=tmp_path,
        dandiset_id="000123",
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    assert not isinstance(plan, str)

    specification = build_specification(
        plan=plan,
        image="https://example.org/dandi-validation.sif",
        image_digest="sha256:" + "0" * 64,
        manifest_location="https://example.org/assets.jsonld?versionId=v1",
        time_limit_minutes=330,
        now=NOW,
    )

    assert specification["sources"] == [
        {
            "name": "000123",
            "manifest": "https://example.org/assets.jsonld?versionId=v1",
            "format": "dandi",
            "url": "https://dandiarchive.org/dandiset/000123/draft",
            "version": "draft",
            "files": [{"path": "dandiset.yaml", "url": dandiset_yaml_url}],
        },
    ]
    params_file = "pipeline-dandi+validate_desc-default_parameters.json"
    assert specification["run"] == {
        "code": ["check_image.py", "summarize.py", params_file],
        # dandi validate streams the assets itself, so only the dandiset.yaml is downloaded.
        "stream": "adapter",
        "fetch": ["sourcedata/000123/dandiset.yaml"],
        "timeout": 330,
        "gzip": ["derivatives/validation.jsonl"],
        "size_limit": 100 * 1024 * 1024,
    }
    # Each step is a command in the image, configured here, with the parameters of the set.
    assert specification["steps"] == [
        {
            "name": "image",
            "command": [
                "python",
                "code/check_image.py",
                "logs/container_versions.json",
                pipeline.version_code,
            ],
            "outputs": ["logs/container_versions.json"],
        },
        {
            "name": "validate",
            "command": [
                "dandi",
                "validate",
                "--missing-file-content=stream",
                "--jobs",
                "8",
                "--min-severity",
                "INFO",
                "--format",
                "json_lines",
                "--output",
                "derivatives/validation.jsonl",
                "--summary",
                "sourcedata/000123",
            ],
            "outputs": ["derivatives/validation.jsonl"],
            "exit_codes": [0, 1],
            "creates": ["derivatives/validation.jsonl"],
        },
        {
            "name": "summarize",
            "command": [
                "python",
                "code/summarize.py",
                "derivatives/validation.jsonl",
                "derivatives/validation_summary.txt",
            ],
            "inputs": ["derivatives/validation.jsonl"],
            "outputs": ["derivatives/validation_summary.txt"],
        },
    ]

    # Written out, it is a specification of generic-stamped-capsule, with the files it names.
    spec_file = write_specification(specification=specification, plan=plan, directory=tmp_path / "operation")
    assert tomllib.loads(spec_file.read_text()) == specification
    spec = generic_stamped_capsule.load_spec(spec_file)
    assert spec.inputs == ["code/check_image.py", "code/summarize.py", f"code/{params_file}", "sourcedata/000123"]
    assert [step.name for step in spec.operation.steps] == ["image", "validate", "summarize"]
    assert sorted(path.name for path in spec_file.parent.iterdir()) == [
        "capsule.toml",
        "check_image.py",
        params_file,
        "summarize.py",
    ]
    assert spec.dataset_description["DandiValidations"]["assets"] == 2


@pytest.mark.ai_generated
def test_reruns_replace_the_capsule_in_place(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    first = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)

    # A failed run (logs, no results) is retried in the same capsule.
    first.logs_directory.mkdir()
    (first.logs_directory / "run.json").write_text("{}")
    assert generic_stamped_capsule.capsule_status(first.path) == "failed"
    retry = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    assert retry.path == first.path
    assert not retry.logs_directory.exists()
    assert generic_stamped_capsule.capsule_status(retry.path) == "stalled"

    # A successful capsule is not run again for the same inputs, on any day, unless forced.
    _complete(retry)
    assert generic_stamped_capsule.capsule_status(retry.path) == "successful"
    later = NOW + datetime.timedelta(days=3)
    skipped = claim_capsule(
        root=git_repository,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
        now=later,
    )
    assert skipped is None
    forced = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url, force=True)
    assert forced.path == first.path
    assert not forced.derivatives_directory.exists()

    # Changed content is validated again, in the same capsule, and its provenance replaced.
    _complete(forced)
    before = read_provenance(forced.path)["source_digest"]
    changed_assets = assets_jsonld.replace(b"b" * 64, b"d" * 64)
    changed = _claimed(root=git_repository, assets_jsonld=changed_assets, dandiset_yaml_url=dandiset_yaml_url)
    assert changed.path == first.path
    assert generic_stamped_capsule.capsule_status(changed.path) == "stalled"
    assert read_provenance(changed.path)["source_digest"] != before
    assert _capsules(git_repository) == [first.path]


@pytest.mark.ai_generated
def test_reruns_keep_the_image_registered_in_code(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    first = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    assert first.environments_directory == first.path / "code" / "envs"
    # The run registers the image there, and may leave other files in code/.
    image = first.environments_directory / "dandi-validation" / "image"
    image.parent.mkdir(parents=True)
    image.write_text("the image")
    (first.code_directory / "left-behind").mkdir()
    (first.code_directory / "left-behind" / "file.txt").write_text("from the run before")

    later = NOW + datetime.timedelta(days=1)
    _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url, now=later)
    assert image.read_text() == "the image"
    assert sorted(path.name for path in first.code_directory.iterdir()) == [
        "capsule.toml",
        "check_image.py",
        "envs",
        "pipeline-dandi+validate_desc-default_parameters.json",
        "submitted_date-2026+11+06_time-20+31+05",
        "summarize.py",
    ]


@pytest.mark.ai_generated
def test_each_image_has_its_own_capsule(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    pipeline = load_pipeline()
    newer_code = "d0.83.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2"
    newer = dataclasses.replace(pipeline, version_code=newer_code)
    first = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    second = _claimed(
        root=git_repository,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
        pipeline=newer,
    )
    assert first.path != second.path
    assert _capsules(git_repository) == sorted([first.path, second.path])
    assert read_provenance(first.path)["version"] == pipeline.version_code
    assert read_provenance(second.path)["version"] == newer_code
    container = _generated_by(read_dataset_description(second.path), "DANDI Validations: Container")
    assert container["Container"]["Tag"] == newer_code


@pytest.mark.ai_generated
def test_each_codebase_version_has_its_own_capsule(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    pipeline = load_pipeline()
    newer = dataclasses.replace(pipeline, codebase_version="99.0.0")
    first = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    second = _claimed(
        root=git_repository,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
        pipeline=newer,
    )
    assert first.path != second.path
    assert second.tag == f"{pipeline.version_code}v99.0.0"
    assert second.path.name == f"pipeline-dandi+validate_tag-{pipeline.version_code}v99.0.0"
    assert read_provenance(second.path)["branch"] == second.tag
    assert read_provenance(second.path)["codebase"] == "v99.0.0"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("package_path", "surroundings", "records_commit"),
    [
        # A checkout of the codebase, which an editable install runs from.
        ("src/dandi_validations", "a repository that tracks the package", True),
        # A copy installed inside some other repository, such as in its virtual environment.
        (".venv/site-packages/dandi_validations", "a repository", False),
        ("vendored/dandi_validations", "a repository that tracks the package", False),
        # A copy installed outside any repository.
        ("site-packages/dandi_validations", "no repository", False),
    ],
)
def test_only_a_commit_of_the_codebase_is_recorded(
    tmp_path: pathlib.Path,
    assets_jsonld: bytes,
    package_path: str,
    surroundings: str,
    records_commit: bool,
) -> None:
    root = tmp_path / "surroundings"
    package_directory = root / package_path
    shutil.copytree(PACKAGE_DIRECTORY, package_directory, ignore=shutil.ignore_patterns("__pycache__"))
    expected_commit = "unknown"
    if surroundings != "no repository":
        git("init", "--quiet", "-b", "main", str(root), cwd=tmp_path)
        (root / "README.md").write_text("Some repository.\n")
        git("add", "README.md", *([package_path] if "tracks the package" in surroundings else []), cwd=root)
        git("commit", "--quiet", "-m", "Start", cwd=root)
        if records_commit:
            expected_commit = git("rev-parse", "HEAD", cwd=root).strip()

    manifest = tmp_path / "assets.jsonld"
    manifest.write_bytes(assets_jsonld)
    dandiset_repository = tmp_path / "000123"
    dandiset_repository.mkdir()
    environment = {name: value for name, value in os.environ.items() if name != "DANDI_VALIDATIONS_CODEBASE_COMMIT"}
    recorded = subprocess.run(
        [sys.executable, "-c", RECORD_CODEBASE_VERSION, str(dandiset_repository), str(manifest), DANDISET_YAML_URL],
        env={**environment, "PYTHONPATH": str(package_directory.parent)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert recorded.partition("+")[2] == expected_commit


@pytest.mark.ai_generated
def test_nothing_to_stream(git_repository: pathlib.Path, dandiset_yaml_url: str) -> None:
    plan = plan_capsule(
        repository_root=git_repository,
        dandiset_id="000123",
        assets_jsonld=b"[]",
        dandiset_yaml_url=dandiset_yaml_url,
    )
    assert isinstance(plan, str)
    assert "no assets" in plan
    assert claim_capsule(root=git_repository, assets_jsonld=b"[]", dandiset_yaml_url=dandiset_yaml_url) is None


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("contents", "expected_status"),
    [
        ([], "unknown"),
        (["code/"], "pending"),
        ([CLAIM_MARKER], "stalled"),
        # An empty logs directory is not a log.
        ([CLAIM_MARKER, "logs/"], "stalled"),
        ([CLAIM_MARKER, "logs/run.log"], "failed"),
        ([CLAIM_MARKER, "logs/run.log", "derivatives/validation.jsonl"], "successful"),
    ],
)
def test_capsule_status_levels(tmp_path: pathlib.Path, contents: list[str], expected_status: str) -> None:
    capsule = tmp_path / "pipeline-dandi+validate_tag-x"
    for relative in contents:
        path = capsule / relative
        if relative.endswith("/"):
            path.mkdir(parents=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
    assert generic_stamped_capsule.capsule_status(capsule) == expected_status
