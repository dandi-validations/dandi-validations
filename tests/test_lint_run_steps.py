"""
Behavior of ``scripts/lint_run_steps.py``, which checks the shell of every ``run:`` step.

It runs as the pre-commit hook runs it, as a script. It needs shellcheck, which the ``test`` extra
installs, and is skipped without it.
"""

import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

from .conftest import PACKAGE_DIRECTORY, TESTS_DIRECTORY

REPOSITORY_ROOT = TESTS_DIRECTORY.parent
LINTER = REPOSITORY_ROOT / "scripts" / "lint_run_steps.py"
PRE_COMMIT_CONFIGURATION = REPOSITORY_ROOT / ".pre-commit-config.yaml"

WORKFLOW = """\
name: Example
on: push
jobs:
  Example:
    runs-on: ubuntu-latest
    env:
      FORCE: ${{ inputs.force && '--force' || '' }}
    steps:
      - name: One line
        run: echo $FORCE
      - name: Several lines
        run: |
          set -euo pipefail
          echo "${{ github.actor }}"
          dandi-validations dispatch $FORCE
      - name: Another shell
        shell: python
        run: print($FORCE)
"""

ACTION = """\
name: Example
runs:
  using: composite
  steps:
    - name: Install
      shell: bash
      run: |
        bash "${{ github.action_path }}/install.sh"
        cd $HOME
"""

TEMPLATE = """\
name: Validate
jobs:
  Validate:
    runs-on: ubuntu-latest
    steps:
      - name: Validate Dandiset {{ dandiset_id }}
        env:
          FORCE: {% raw %}${{ inputs.force && '--force' || '' }}{% endraw %}
        run: |
          dandi-validations run $FORCE --dandiset {{ dandiset_id }}
"""


@pytest.fixture(autouse=True)
def shellcheck() -> None:
    """Skip the test without shellcheck."""
    if shutil.which("shellcheck") is None:
        pytest.skip("Needs shellcheck, which the test extra installs.")


def _lint(*paths: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(LINTER), *map(str, paths)], capture_output=True, text=True, check=False)


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("relative_path", "content", "expected_reports"),
    [
        # An unquoted variable in a one-line step and in a block, at the line and column of the
        # file. The expression of GitHub Actions and the step of another shell are left alone.
        (".github/workflows/example.yml", WORKFLOW, ["10:19 SC2086", "15:38 SC2086"]),
        # A composite action, which actionlint does not read.
        (".github/actions/example/action.yml", ACTION, ["9:9 SC2164", "9:12 SC2086"]),
        # A workflow of the repository template, rendered first.
        ("repository_template/dot-github/workflows/validate.yml", TEMPLATE, ["10:33 SC2086"]),
    ],
    ids=["workflow", "composite action", "template"],
)
def test_a_finding_is_reported_where_the_file_has_it(
    tmp_path: pathlib.Path,
    relative_path: str,
    content: str,
    expected_reports: list[str],
) -> None:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True)
    path.write_text(content)
    result = _lint(path)
    assert result.returncode == 1
    reports = [report.removeprefix(f"{path}:") for report in result.stdout.splitlines()]
    # Each is `line:column: severity: message [code]`.
    assert [f"{report.split(': ')[0]} {report[-7:-1]}" for report in reports] == expected_reports


@pytest.mark.ai_generated
def test_quoted_steps_pass(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "workflow.yml"
    path.write_text(WORKFLOW.replace("$FORCE", '"$FORCE"'))
    result = _lint(path)
    assert result.returncode == 0
    assert result.stdout == "shellcheck found nothing in 2 run steps of 1 files.\n"


@pytest.mark.ai_generated
def test_every_run_step_of_this_repository_passes() -> None:
    files = [
        *sorted((REPOSITORY_ROOT / ".github" / "workflows").glob("*.yml")),
        *sorted((REPOSITORY_ROOT / ".github" / "actions").glob("*/action.yml")),
        *sorted((PACKAGE_DIRECTORY / "repository_template" / "dot-github" / "workflows").glob("*.yml")),
    ]
    result = _lint(*files)
    assert result.returncode == 0, result.stdout
    # The workflows, the three composite actions and the template's workflow.
    assert len(files) >= 12


@pytest.mark.ai_generated
def test_both_shellcheck_hooks_pin_one_version() -> None:
    # pre-commit.ci moves the `rev` of a hook, and not the `additional_dependencies` of a local one.
    configuration = yaml.safe_load(PRE_COMMIT_CONFIGURATION.read_text())
    (revision,) = [
        repository["rev"] for repository in configuration["repos"] if repository["repo"].endswith("/shellcheck-py")
    ]
    (run_step_hook,) = [
        hook
        for repository in configuration["repos"]
        if repository["repo"] == "local"
        for hook in repository["hooks"]
        if hook["id"] == "shellcheck-run-steps"
    ]
    pins = [dependency for dependency in run_step_hook["additional_dependencies"] if "shellcheck" in dependency]
    assert pins == [f"shellcheck-py=={revision.removeprefix('v')}"]
