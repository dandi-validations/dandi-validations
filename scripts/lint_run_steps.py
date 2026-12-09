"""
Check the shell of every ``run:`` step with shellcheck.

actionlint checks the ``run:`` steps of workflows, and only where it finds shellcheck. This checks
them wherever it runs, and reads what actionlint does not: composite actions, and the workflow
of the repository template, which it renders first.

Usage: ``python scripts/lint_run_steps.py FILE...`` with workflows, composite actions or templates
of them. Needs ``shellcheck`` on the path, which the ``shellcheck-py`` package provides.
"""

import dataclasses
import pathlib
import re
import subprocess
import sys

import jinja2
import jinja2.meta
import yaml

# What shellcheck reports only because an expression of GitHub Actions was blanked out, which
# actionlint leaves out for the same reason.
EXCLUDED_CODES = ("SC1091", "SC2043", "SC2050", "SC2154", "SC2157", "SC2194")
CHECKED_SHELLS = ("bash", "sh")
# The directory whose workflows are Jinja templates of workflows.
TEMPLATE_DIRECTORY_NAME = "repository_template"
_EXPRESSION_RE = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
_JINJA = jinja2.Environment(autoescape=False, keep_trailing_newline=True)  # noqa: S701
_REPORT_RE = re.compile(r"^-:(?P<line>\d+):(?P<column>\d+): (?P<message>.*)$")


@dataclasses.dataclass(frozen=True)
class RunStep:
    """
    Hold the script of one ``run:`` step.

    Attributes
    ----------
    script : str
        The script.
    first_line : int
        The line of the file that holds the script's first line.
    indentation : int
        How many columns the file has before each line of the script.
    shell : str
        The shell that runs it.

    """

    script: str
    first_line: int
    indentation: int
    shell: str


def read(path: pathlib.Path, /) -> str:
    """
    Read a workflow or a composite action, rendering it first if it is a template.

    Parameters
    ----------
    path : pathlib.Path
        The file. One of the repository template is rendered with a placeholder for every
        variable. Any other is read as it is, since Jinja would take its expressions of GitHub
        Actions for variables, which a template wraps in ``{% raw %}``.

    Returns
    -------
    str
        The text, whose lines are those of the file.

    """
    text = path.read_text()
    if TEMPLATE_DIRECTORY_NAME not in path.parts:
        return text
    names = jinja2.meta.find_undeclared_variables(_JINJA.parse(text))
    return _JINJA.from_string(text).render(dict.fromkeys(names, "placeholder"))


def _mapping_items(node: yaml.Node | None, /) -> dict[str, yaml.Node]:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}


def _steps(document: yaml.Node | None, /) -> list[yaml.Node]:
    root = _mapping_items(document)
    step_lists = [_mapping_items(root.get("runs")).get("steps")]
    step_lists += [_mapping_items(job).get("steps") for job in _mapping_items(root.get("jobs")).values()]
    return [step for steps in step_lists if isinstance(steps, yaml.SequenceNode) for step in steps.value]


def find_run_steps(text: str, /) -> list[RunStep]:
    """
    Find the ``run:`` steps of a workflow or a composite action.

    Parameters
    ----------
    text : str
        The file's text, rendered.

    Returns
    -------
    list[RunStep]
        The steps, in the file's order.

    """
    lines = text.splitlines()
    run_steps = []
    for step in _steps(yaml.compose(text)):
        items = _mapping_items(step)
        run = items.get("run")
        if not isinstance(run, yaml.ScalarNode):
            continue
        shell = items.get("shell")
        if run.style in {"|", ">"}:
            # A block scalar starts on the line after its indicator, indented.
            first_line = run.start_mark.line + 2
            indentation = len(lines[first_line - 1]) - len(lines[first_line - 1].lstrip(" "))
        else:
            first_line = run.start_mark.line + 1
            indentation = run.start_mark.column
        run_steps.append(
            RunStep(
                script=run.value,
                first_line=first_line,
                indentation=indentation,
                shell=shell.value if isinstance(shell, yaml.ScalarNode) else "bash",
            ),
        )
    return run_steps


def check(*, path: pathlib.Path, step: RunStep) -> list[str]:
    """
    Run shellcheck on one step.

    Parameters
    ----------
    path : pathlib.Path
        The file that holds the step, for the report.
    step : RunStep
        The step.

    Returns
    -------
    list[str]
        What shellcheck reports, each as ``path:line:column: message``, with the file's own lines
        and columns. In a template, a column after a variable on the same line is that of the
        rendered line.

    """
    # An expression keeps its length, so that the columns still point into the file.
    script = _EXPRESSION_RE.sub(lambda match: "_" * len(match.group()), step.script)
    command = [
        "shellcheck",
        "--norc",
        "--format=gcc",
        f"--shell={step.shell}",
        f"--exclude={','.join(EXCLUDED_CODES)}",
        "-",
    ]
    result = subprocess.run(command, input=script, capture_output=True, text=True, check=False)
    reports = []
    for line in result.stdout.splitlines():
        match = _REPORT_RE.match(line)
        if match is None:
            reports.append(f"{path}:{step.first_line}: {line}")
            continue
        file_line = step.first_line + int(match["line"]) - 1
        file_column = step.indentation + int(match["column"])
        reports.append(f"{path}:{file_line}:{file_column}: {match['message']}")
    if result.returncode != 0 and not reports:
        reports.append(f"{path}:{step.first_line}: shellcheck failed: {result.stderr.strip()}")
    return reports


def main(argv: list[str] | None = None, /) -> int:
    """
    Check the ``run:`` steps of the files given.

    Parameters
    ----------
    argv : list[str] or None, default=None
        The files, if not those of this process.

    Returns
    -------
    int
        The exit code, which is 1 when shellcheck reports anything.

    """
    paths = [pathlib.Path(argument) for argument in (sys.argv[1:] if argv is None else argv)]
    reports = []
    checked = 0
    for path in paths:
        for step in find_run_steps(read(path)):
            if step.shell not in CHECKED_SHELLS:
                continue
            checked += 1
            reports += check(path=path, step=step)
    print("\n".join(reports) if reports else f"shellcheck found nothing in {checked} run steps of {len(paths)} files.")
    return 1 if reports else 0


if __name__ == "__main__":
    sys.exit(main())
