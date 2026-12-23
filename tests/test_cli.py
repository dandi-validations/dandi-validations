"""Behavior of the ``dandi-validations`` command line, run as a process."""

import os
import pathlib
import socket
import subprocess
import sys

import pytest
import yaml

from dandi_validations import load_pipeline, remote_heads, render_repository_template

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


@pytest.fixture
def offline() -> dict[str, str]:
    """Give an environment in which the command line cannot reach the archive's S3 bucket."""
    # Its proxy is a local port that nothing listens on, which refuses every request at once.
    with socket.socket() as placeholder:
        placeholder.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{placeholder.getsockname()[1]}"
    proxies = dict.fromkeys(("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"), proxy)
    return {**os.environ, **proxies, "NO_PROXY": "", "no_proxy": "", "_GITHUB_API_KEY": "github_pat_" + "0" * 36}


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (("ensure-repos", "--dandisets", "all"), "Listing"),
        (("ensure-repos", "--dandisets", EXAMPLE_DANDISET_ID), "Checking"),
        (("list-dandisets", "--dandisets", "all"), "Listing"),
        (("list-dandisets", "--dandisets", EXAMPLE_DANDISET_ID), "Checking"),
        (("dispatch", "--dandisets", EXAMPLE_DANDISET_ID), "Checking"),
        (("collect", "--dandisets", EXAMPLE_DANDISET_ID), "Checking"),
    ],
    ids=[
        "make every repository",
        "make one repository",
        "list every Dandiset",
        "list one Dandiset",
        "dispatch",
        "collect",
    ],
)
def test_a_command_stops_in_one_line_when_s3_cannot_be_reached(
    command: tuple[str, ...],
    expected: str,
    offline: dict[str, str],
) -> None:
    result = _command_line(*command, environment=offline)
    assert result.returncode == 1
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"error: {expected} Dandisets")
    assert "the archive's S3 bucket failed" in line


@pytest.mark.ai_generated
@pytest.mark.parametrize("command", ["ensure-repos", "dispatch"])
def test_classic_tokens_are_refused(command: str) -> None:
    environment = {**os.environ, "_GITHUB_API_KEY": "ghp_" + "0" * 36}
    result = _command_line(command, "--dandisets", "000006", environment=environment)
    assert result.returncode == 1
    assert "must be a fine-grained personal access token" in result.stderr


def _deployed_arguments(force: bool, /) -> list[str]:
    """Expand the command of the template's Validate workflow as the shell of a Dandiset repository's runner does."""
    files = render_repository_template(dandiset_id=EXAMPLE_DANDISET_ID, codebase_ref="main")
    workflow = yaml.safe_load(files[".github/workflows/validate.yml"])
    (step,) = [step for step in workflow["jobs"]["Validate"]["steps"] if "dandi-validations run" in step.get("run", "")]
    # What the expressions of the step's `env` give when the draft is dispatched.
    environment = {"DANDISET_VERSION": "draft", "FORCE": "--force" if force else ""}
    assert set(step["env"]) == set(environment)
    # A shell function of the command's name prints the arguments in place of running them.
    script = "dandi-validations() { printf '%s\\0' \"$@\"; }\n" + step["run"]
    expanded = subprocess.run(
        ["bash", "-euc", script],
        env={"PATH": os.environ["PATH"], **environment},
        capture_output=True,
        text=True,
        check=True,
    )
    return expanded.stdout.split("\0")[:-1]


@pytest.mark.ai_generated
@pytest.mark.parametrize("force", [False, True], ids=["as dispatched", "forced"])
def test_run_takes_the_flags_of_the_validate_workflow(world: World, force: bool) -> None:
    # The command of the Validate workflow that every Dandiset repository holds, as the repository
    # template renders it. Those copies call whichever version of this code main has, so its flags
    # must keep their meaning. --manifest and --claim keep the test offline and short.
    deployed = _deployed_arguments(force)
    assert ("--force" in deployed) == force
    # The run's memory is capped below the runner's, which a claim does not need.
    assert deployed[deployed.index("--reserve") + 1] == "2"
    result = _command_line(*deployed, "--manifest", str(world.manifest_directory), "--claim", cwd=world.runner)
    assert result.returncode == 0, result.stderr
    # A frozen manifest has no URL to record, so the git-annex branch is not pushed.
    assert set(remote_heads(root=world.runner, remote="origin")) == {"main", load_pipeline().capsule_tag}


@pytest.mark.ai_generated
@pytest.mark.network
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

    # A public Dandiset without a repository here is named, and fails the command, once the table of the others is
    # written.
    incomplete = tmp_path / "incomplete"
    result = _command_line("collect", "--dandisets", EXAMPLE_DANDISET_ID, "000003", "--output", str(incomplete))
    assert result.returncode == 1
    assert result.stdout.splitlines() == [str(incomplete / "capsules.tsv"), str(incomplete / "capsules.json")]
    assert "/000003 cannot be cloned: " in result.stderr
    assert len((incomplete / "capsules.tsv").read_text().splitlines()) == 2


@pytest.mark.ai_generated
@pytest.mark.network
@pytest.mark.parametrize("delete_branch", [False, True], ids=["branch kept", "branch deleted"])
def test_check_submodules_prints_what_does_not_resolve_and_fails(world: World, delete_branch: bool) -> None:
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
    pipeline = load_pipeline()
    if delete_branch:
        subprocess.run(
            ["git", "push", "--quiet", "origin", f":refs/heads/{pipeline.capsule_tag}"],
            cwd=world.runner,
            check=True,
        )

    # As the Check submodules workflow calls it.
    result = _command_line("check-submodules", "--dandisets", EXAMPLE_DANDISET_ID)
    assert result.returncode == int(delete_branch), result.stderr
    capsule = f"pipeline-{pipeline.name}_tag-{pipeline.capsule_tag}"
    expected = (
        [
            (
                f"{EXAMPLE_DANDISET_ID}: derivatives/capsules/{capsule} follows branch {pipeline.capsule_tag}, "
                f"which https://github.com/dandi-validations/{EXAMPLE_DANDISET_ID} no longer has"
            ),
        ]
        if delete_branch
        else []
    )
    assert result.stdout.splitlines() == expected


@pytest.mark.ai_generated
def test_version_code_reads_a_lock() -> None:
    result = _command_line("version-code", "--lock", str(PIXI_LOCK))
    assert result.returncode == 0, result.stderr
    assert result.stdout == load_pipeline().version_code + "\n"


@pytest.mark.ai_generated
@pytest.mark.network
def test_list_dandisets_lists_a_selection_once_and_in_order() -> None:
    result = _command_line("list-dandisets", "--dandisets", "000006", "000003", "000006")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "000003\n000006\n"


@pytest.mark.ai_generated
@pytest.mark.network
def test_a_limit_keeps_the_first_dandisets_of_a_selection() -> None:
    result = _command_line("list-dandisets", "--dandisets", "000006", "000003", "--limit", "1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "000003\n"


@pytest.mark.ai_generated
@pytest.mark.network
@pytest.mark.parametrize(("weekday", "expected"), [("thursday", "000003\n"), ("Sunday", "000006\n")])
def test_a_weekday_keeps_the_dandisets_whose_turn_comes_on_it(weekday: str, expected: str) -> None:
    result = _command_line("list-dandisets", "--dandisets", "000003", "000006", "--weekday", weekday)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.ai_generated
@pytest.mark.network
def test_a_dandiset_the_archive_does_not_list_is_refused_in_one_line() -> None:
    result = _command_line("list-dandisets", "--dandisets", "000006", "999999")
    assert result.returncode == 1
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line == (
        "error: The archive lists no public Dandiset 999999. "
        "A Dandiset that does not exist, is embargoed, or is empty cannot be selected."
    )


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        # An empty selection, as a variable that expands to nothing leaves it, selects nothing.
        (["list-dandisets", "--dandisets"], "expected at least one argument"),
        (["collect", "--dandisets"], "expected at least one argument"),
        # A command that changes something is told which Dandisets, or `all`.
        (["ensure-repos"], "the following arguments are required: --dandisets"),
        (["dispatch"], "the following arguments are required: --dandisets"),
        (["dispatch", "--dandisets"], "expected at least one argument"),
        # Identifiers have six digits.
        (["dispatch", "--dandisets", "6"], "'6' is not a six-digit Dandiset identifier"),
        (["ensure-repos", "--dandisets", "000006", "dandi"], "'dandi' is not a six-digit Dandiset identifier"),
        (["run", "--dandiset", "6"], "'6' is not a six-digit Dandiset identifier"),
        (["prepare", "--dandiset", "all"], "'all' is not a six-digit Dandiset identifier"),
        # A limit keeps the first that many, so it is at least 1.
        (["ensure-repos", "--dandisets", "all", "--limit", "0"], "'0' is not a whole number of at least 1"),
        (["dispatch", "--dandisets", "all", "--limit", "-1"], "'-1' is not a whole number of at least 1"),
        (["list-dandisets", "--limit=-5"], "'-5' is not a whole number of at least 1"),
        (["dispatch", "--dandisets", "all", "--limit", "2.5"], "'2.5' is not a whole number of at least 1"),
        (
            ["ensure-repos", "--dandisets", "all", "--limit", "000003,000005"],
            "'000003,000005' is not a whole number of at least 1",
        ),
        # A weekday is named in full.
        (["dispatch", "--dandisets", "all", "--weekday", "mon"], "invalid choice: 'mon'"),
        (["dispatch", "--dandisets", "all", "--weekday", "1"], "invalid choice: '1'"),
        # Only what gives a job something to validate is dispatched for.
        (["dispatch", "--dandisets", "all", "--only", "unchanged"], "invalid choice: 'unchanged'"),
        (["dispatch", "--dandisets", "all", "--only"], "expected at least one argument"),
    ],
)
def test_a_selection_that_is_empty_or_malformed_is_a_usage_error(arguments: list[str], message: str) -> None:
    result = _command_line(*arguments)
    assert result.returncode == 2
    assert message in result.stderr


@pytest.mark.ai_generated
def test_all_is_given_alone() -> None:
    result = _command_line("list-dandisets", "--dandisets", "all", "000006")
    assert result.returncode == 1
    assert result.stderr == "error: `all` stands for every Dandiset, so it is given alone.\n"


@pytest.mark.ai_generated
def test_a_job_whose_memory_cannot_be_capped_fails_in_one_line(world: World) -> None:
    result = _command_line(
        "run",
        "--dandiset",
        EXAMPLE_DANDISET_ID,
        "--manifest",
        str(world.manifest_directory),
        "--reserve",
        "1000000",
        cwd=world.runner,
    )
    assert result.returncode == 1
    assert result.stderr.splitlines()[-1] == (
        "error: This machine has no more than the 1e+06 GiB of memory to keep for the runner."
    )


@pytest.mark.ai_generated
@pytest.mark.network
def test_a_job_for_a_dandiset_without_a_public_manifest_fails_in_one_line(world: World) -> None:
    result = _command_line("run", "--dandiset", "999999", "--claim", cwd=world.runner)
    assert result.returncode == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith("error: https://dandiarchive.s3.amazonaws.com/dandisets/999999/draft/assets.jsonld")
    assert "does not exist, is embargoed, or is empty" in line
