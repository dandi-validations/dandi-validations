"""
How the two commands of a capsule's ``code/run.sh`` behave, each a recorded operation of the capsule.

``setup`` runs here for real, since minting downloads nothing: it only asks S3 about the
``dandiset.yaml``, which the manifest does not describe. ``validate`` runs the image, so it runs in
the tests of the expected repositories and of a live Dandiset, whose jobs run the script.
"""

import importlib.metadata
import json
import pathlib
import subprocess
import sys

import click
import generic_stamped_capsule
import pytest

import dandi_validations
from dandi_validations import Capsule, load_pipeline, run_job, setup_dandiset, validate_dandiset

from .conftest import EXAMPLE_DANDISET_ID, NOW, World, claim_capsule, git


def _claimed(*, root: pathlib.Path, assets_jsonld: bytes, dandiset_yaml_url: str) -> Capsule:
    capsule = claim_capsule(root=root, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
    assert capsule is not None
    return capsule


@pytest.mark.ai_generated
@pytest.mark.network
def test_setup_mints_the_dandiset_in_its_folder_as_a_recorded_run(world: World) -> None:
    # The example's job, claimed. Its dandiset.yaml is at the S3 version that its capsule names.
    exit_code = run_job(
        path=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        manifest_directory=world.manifest_directory,
        claim_only=True,
        now=NOW,
    )
    assert exit_code == 0
    pipeline = load_pipeline()
    capsule = world.runner / "derivatives" / "capsules" / f"pipeline-{pipeline.name}_tag-{pipeline.capsule_tag}"
    folder = capsule / "sourcedata" / EXAMPLE_DANDISET_ID
    assert not folder.exists()

    setup_dandiset(dandiset_id=EXAMPLE_DANDISET_ID, dandiset_folder=folder)

    assert git("log", "-1", "--format=%s", cwd=capsule).strip() == (
        f"[DATALAD RUNCMD] Mint sourcedata/{EXAMPLE_DANDISET_ID} from sourcedata/{EXAMPLE_DANDISET_ID}.assets.jsonld"
    )
    # Every asset, and the dandiset.yaml, is a link to its annexed key, and none is downloaded.
    manifest = json.loads((world.manifest_directory / "assets.jsonld").read_text())
    minted = sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_symlink())
    assert minted == sorted(["dandiset.yaml", *(asset["path"] for asset in manifest)])
    assert [path for path in folder.rglob("*") if path.is_symlink() and path.exists()] == []
    assert (capsule / "logs" / f"source-{EXAMPLE_DANDISET_ID}.log").is_file()

    # A folder that is minted from the manifest the capsule holds is left alone.
    head = git("rev-parse", "HEAD", cwd=capsule)
    setup_dandiset(dandiset_id=EXAMPLE_DANDISET_ID, dandiset_folder=folder)
    assert git("rev-parse", "HEAD", cwd=capsule) == head


@pytest.mark.ai_generated
def test_setup_refuses_a_folder_that_is_not_the_dandisets(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
    tmp_path: pathlib.Path,
) -> None:
    capsule = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)

    with pytest.raises(generic_stamped_capsule.CapsuleError, match="is not the folder of Dandiset 000999"):
        setup_dandiset(dandiset_id="000999", dandiset_folder=capsule.path / "sourcedata" / "000999")
    with pytest.raises(generic_stamped_capsule.CapsuleError, match="is not the folder of Dandiset 000999"):
        setup_dandiset(dandiset_id="000999", dandiset_folder=capsule.path / "sourcedata" / "000123")
    # A folder outside a capsule, and one that the capsule does not hold in sourcedata/.
    for folder in (tmp_path / "nowhere" / "000123", capsule.path / "000123"):
        with pytest.raises(generic_stamped_capsule.CapsuleError, match="is not a Dandiset's folder in a capsule"):
            setup_dandiset(dandiset_id="000123", dandiset_folder=folder)


@pytest.mark.ai_generated
def test_validate_needs_a_folder_that_is_set_up(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
    tmp_path: pathlib.Path,
) -> None:
    capsule = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)

    with pytest.raises(
        generic_stamped_capsule.CapsuleError,
        match=r"is not set up\. Run `generic-stamped-capsule dandi-validations setup ",
    ):
        validate_dandiset(dandiset_folder=capsule.path / "sourcedata" / "000123")
    with pytest.raises(generic_stamped_capsule.CapsuleError, match="is not a Dandiset's folder in a capsule"):
        validate_dandiset(dandiset_folder=tmp_path / "nowhere" / "000123")


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "arguments",
    [
        ("setup", "--dandiset-id", "000123", "--dandiset-folder", "sourcedata/000123"),
        ("validate", "--dandiset-folder", "sourcedata/000123"),
    ],
)
def test_the_commands_say_in_one_line_what_is_not_a_capsule(tmp_path: pathlib.Path, arguments: tuple[str, ...]) -> None:
    # As a capsule's code/run.sh runs them: on the framework's command line, in this package's group.
    result = subprocess.run(
        [sys.executable, "-m", "generic_stamped_capsule", "dandi-validations", *arguments],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith("error: ")
    assert "sourcedata/000123 is not a Dandiset's folder in a capsule" in line


@pytest.mark.ai_generated
def test_the_commands_are_a_group_that_the_framework_offers() -> None:
    (entry_point,) = importlib.metadata.entry_points(
        group=generic_stamped_capsule.PLUGIN_ENTRY_POINT_GROUP,
        name="dandi-validations",
    )

    assert entry_point.load() is dandi_validations.commands
    assert isinstance(dandi_validations.commands, click.Group)
    assert sorted(dandi_validations.commands.commands) == ["setup", "validate"]
    # They are a capsule's, not a job's: the package's own command line does not offer them.
    for command in ("setup", "validate"):
        result = subprocess.run(
            [sys.executable, "-m", "dandi_validations", command, "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 2
        assert "invalid choice" in result.stderr


@pytest.mark.ai_generated
def test_a_dandiset_identifier_that_is_not_one_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = generic_stamped_capsule.main(
        ["dandi-validations", "setup", "--dandiset-id", "27", "--dandiset-folder", "sourcedata/27"],
    )

    assert exit_code == 2
    assert "'27' is not a six-digit Dandiset identifier." in capsys.readouterr().err


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("arguments", "environment", "expected_reserve"),
    [
        ([], {}, 0),
        # A job says what the machine keeps free in the environment, since run.sh is the capsule's.
        ([], {"DANDI_VALIDATIONS_MEMORY_RESERVE_GIB": "1.5"}, 1.5),
        (["--reserve", "2"], {"DANDI_VALIDATIONS_MEMORY_RESERVE_GIB": "1.5"}, 2),
    ],
)
def test_validate_reads_the_memory_to_keep_free_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    environment: dict[str, str],
    expected_reserve: float,
) -> None:
    calls: list[dict[str, object]] = []

    def stand_in(**keywords: object) -> int:
        calls.append(keywords)
        return 3

    monkeypatch.setattr("dandi_validations._commands.validate_dandiset", stand_in)
    monkeypatch.delenv("DANDI_VALIDATIONS_MEMORY_RESERVE_GIB", raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    exit_code = generic_stamped_capsule.main(
        ["dandi-validations", "validate", "--dandiset-folder", "sourcedata/000123", *arguments],
    )

    # The command's exit code is that of the run.
    assert exit_code == 3
    assert calls == [{"dandiset_folder": pathlib.Path("sourcedata/000123"), "memory_reserve_gib": expected_reserve}]


@pytest.mark.ai_generated
def test_a_claimed_capsule_holds_its_run_as_two_commands(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    capsule = _claimed(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)

    script = capsule.code_directory / "run.sh"
    assert script.read_text().splitlines() == [
        "#!/bin/bash",
        "set -euo pipefail",
        "",
        "generic-stamped-capsule dandi-validations setup --dandiset-id 000123 --dandiset-folder sourcedata/000123",
        "generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000123",
    ]
    # The script is tracked with the capsule's code, and is one of the inputs that its run records.
    assert "code/run.sh" in git("ls-files", "code", cwd=capsule.path).splitlines()
    spec = generic_stamped_capsule.load_spec(capsule.code_directory / "capsule.toml")
    assert spec.inputs[0] == "code/run.sh"
