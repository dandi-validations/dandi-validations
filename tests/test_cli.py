"""Behavior of the ``dandi-validations`` command line, run as a process."""

import os
import pathlib
import subprocess
import sys

import pytest

from dandi_validations import load_pipeline, remote_heads

from .conftest import EXAMPLE_DANDISET_ID, TESTS_DIRECTORY, World

PIXI_LOCK = TESTS_DIRECTORY.parent / "containers" / "dandi-validation" / "pixi.lock"


def _command_line(
    *arguments: str,
    cwd: pathlib.Path | None = None,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "dandi_validations", *arguments],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=environment,
        check=False,
    )


@pytest.mark.ai_generated
@pytest.mark.parametrize("command", ["ensure-repos", "dispatch"])
def test_classic_tokens_are_refused(command: str) -> None:
    environment = {**os.environ, "_GITHUB_API_KEY": "ghp_" + "0" * 36}
    result = _command_line(command, "--dandisets", "000006", environment=environment)
    assert result.returncode == 1
    assert "must be a fine-grained personal access token" in result.stderr


@pytest.mark.ai_generated
@pytest.mark.parametrize("force", [[], ["--force"]], ids=["as dispatched", "forced"])
def test_run_takes_the_flags_of_the_validate_workflow(world: World, force: list[str]) -> None:
    # The command of the Validate workflow that every Dandiset repository holds (see the repository
    # template). Those copies call whichever version of this code main has, so these flags must
    # keep their meaning. --manifest and --claim keep the test offline and short.
    deployed = [
        "run",
        "--dandiset",
        EXAMPLE_DANDISET_ID,
        "--version",
        "draft",
        "--push",
        "origin",
        "--branch",
        "main",
        "--timeout",
        "330",
        *force,
    ]
    result = _command_line(*deployed, "--manifest", str(world.manifest_directory), "--claim", cwd=world.runner)
    assert result.returncode == 0, result.stderr
    # A frozen manifest has no URL to record, so the git-annex branch is not pushed.
    assert set(remote_heads(root=world.runner, remote="origin")) == {"main", load_pipeline().capsule_tag}


@pytest.mark.ai_generated
def test_collect_writes_a_table_per_capsule_tag(world: World, tmp_path: pathlib.Path) -> None:
    claimed = _command_line(
        "run",
        "--dandiset",
        EXAMPLE_DANDISET_ID,
        "--push",
        "origin",
        "--manifest",
        str(world.manifest_directory),
        "--claim",
        cwd=world.runner,
    )
    assert claimed.returncode == 0, claimed.stderr

    records = tmp_path / "records"
    # As the Collect records workflow of dandi-validations-records calls it.
    result = _command_line("collect", "--dandisets", EXAMPLE_DANDISET_ID, "--output", str(records), "--tags")
    assert result.returncode == 0, result.stderr
    tag_directory = records / load_pipeline().capsule_tag
    assert result.stdout.splitlines() == [str(tag_directory / "capsules.tsv"), str(tag_directory / "capsules.json")]
    rows = (tag_directory / "capsules.tsv").read_text().splitlines()
    assert [row.split("\t")[0] for row in rows] == ["dandiset_id", EXAMPLE_DANDISET_ID]


@pytest.mark.ai_generated
def test_version_code_reads_a_lock() -> None:
    result = _command_line("version-code", "--lock", str(PIXI_LOCK))
    assert result.returncode == 0, result.stderr
    assert result.stdout == load_pipeline().version_code + "\n"


@pytest.mark.ai_generated
def test_list_dandisets_lists_a_selection_once_and_in_order() -> None:
    result = _command_line("list-dandisets", "--dandisets", "000006", "000003", "000006")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "000003\n000006\n"
