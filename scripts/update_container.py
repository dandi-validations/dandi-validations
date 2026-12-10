"""
Prepare the pull request that mints a new dandi-validation image, for the Update container workflow.

The workflow re-resolves the six validators in ``containers/dandi-validation/pixi.lock``. When
their version code changes, these commands prepare the pull request.

- ``validators`` prints the six packages that make up the version code, in its order.
- ``propose --code CODE`` pins the new code in ``pipeline.json``, bumps the patch version of
  dandi-validations, which names the new capsules, and renames the capsule's directory in
  ``tests/README.md``.
- ``title`` and ``body`` print the title and the description of the pull request.
- ``changelog`` adds the pull request's entry to ``CHANGELOG.md``, once it has a number.

Usage: ``python scripts/update_container.py [--root ROOT] COMMAND ...``. Needs dandi-validations
installed.
"""

# A script of the repository, not a module of a package.
# ruff: noqa: INP001

import argparse
import json
import pathlib
import re
import sys

import dandi_validations

REPOSITORY_ROOT = pathlib.Path(__file__).resolve().parents[1]
PIPELINE_PATH = pathlib.Path("src/dandi_validations/pipeline.json")
PYPROJECT_PATH = pathlib.Path("pyproject.toml")
TESTS_README_PATH = pathlib.Path("tests/README.md")
CHANGELOG_PATH = pathlib.Path("CHANGELOG.md")
LOCK_PATH = pathlib.Path("containers/dandi-validation/pixi.lock")

UPCOMING_HEADING = "## Upcoming"
SUBSECTION_HEADING = "### 🔩 Dependency Updates"
_VERSION_RE = re.compile(r'^version = "(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"$', re.MULTILINE)
_PULL_REQUEST_RE = re.compile(r"/pull/(?P<number>\d+)$")


def changed_validators(*, previous: str, code: str) -> dict[str, tuple[str, str]]:
    """
    Name the validators whose version differs between two version codes.

    Parameters
    ----------
    previous : str
        The version code pinned now.
    code : str
        The new version code.

    Returns
    -------
    dict[str, tuple[str, str]]
        The previous and the new version of each validator that changed, in the code's order.

    """
    before = dandi_validations.parse_version_code(previous)
    after = dandi_validations.parse_version_code(code)
    return {name: (before[name], version) for name, version in after.items() if version != before[name]}


def _enumerate(items: list[str], /) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _version_match(text: str, /) -> re.Match[str]:
    matches = list(_VERSION_RE.finditer(text))
    if len(matches) != 1:
        message = f'Expected one `version = "MAJOR.MINOR.PATCH"` line, found {len(matches)}.'
        raise ValueError(message)
    return matches[0]


def bump_patch_version(text: str, /) -> str:
    """
    Bump the patch version of a ``pyproject.toml``.

    Parameters
    ----------
    text : str
        The text of the ``pyproject.toml``.

    Returns
    -------
    str
        The text with the bumped version.

    Raises
    ------
    ValueError
        If the text does not hold exactly one ``version = "MAJOR.MINOR.PATCH"`` line.

    """
    match = _version_match(text)
    version = f"{match['major']}.{match['minor']}.{int(match['patch']) + 1}"
    return f'{text[: match.start()]}version = "{version}"{text[match.end() :]}'


def read_version(text: str, /) -> str:
    """
    Read the version of a ``pyproject.toml``.

    Parameters
    ----------
    text : str
        The text of the ``pyproject.toml``.

    Returns
    -------
    str
        The version.

    Raises
    ------
    ValueError
        If the text does not hold exactly one ``version = "MAJOR.MINOR.PATCH"`` line.

    """
    match = _version_match(text)
    return f"{match['major']}.{match['minor']}.{match['patch']}"


def add_changelog_entry(text: str, /, *, entry: str) -> str:
    """
    Add an entry to the end of the Dependency Updates of the changelog's Upcoming section.

    The section and the subsection are made when the changelog lacks them.

    Parameters
    ----------
    text : str
        The text of the changelog.
    entry : str
        The entry, without its leading ``- ``.

    Returns
    -------
    str
        The text with the entry.

    """
    lines = text.splitlines()
    if UPCOMING_HEADING not in lines:
        first_release = next((index for index, line in enumerate(lines) if line.startswith("## ")), None)
        if first_release is None:
            _insert_after_last_line(lines, start=0, stop=len(lines), new=["", UPCOMING_HEADING])
        else:
            lines[first_release:first_release] = [UPCOMING_HEADING, ""]
    upcoming = lines.index(UPCOMING_HEADING)
    section_end = _next_heading(lines, start=upcoming + 1, prefixes=("## ",))
    item = f"- {entry}"
    if SUBSECTION_HEADING in lines[upcoming:section_end]:
        subsection = lines.index(SUBSECTION_HEADING, upcoming, section_end)
        subsection_end = _next_heading(lines, start=subsection + 1, prefixes=("## ", "### "))
        _insert_after_last_line(lines, start=subsection, stop=subsection_end, new=[item])
    else:
        _insert_after_last_line(lines, start=upcoming, stop=section_end, new=["", SUBSECTION_HEADING, "", item])
    return "\n".join(lines) + "\n"


def _next_heading(lines: list[str], /, *, start: int, prefixes: tuple[str, ...]) -> int:
    return next((index for index in range(start, len(lines)) if lines[index].startswith(prefixes)), len(lines))


def _insert_after_last_line(lines: list[str], /, *, start: int, stop: int, new: list[str]) -> None:
    # After the last line of the range that is not blank, so that the blank lines before the next
    # heading stay where they are. Never before the range's own heading.
    end = stop
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines[end:end] = new


def propose(*, root: pathlib.Path, code: str) -> str:
    """
    Pin a new version code, and bump the version of dandi-validations.

    Parameters
    ----------
    root : pathlib.Path
        The root of the repository.
    code : str
        The new version code.

    Returns
    -------
    str
        The new version of dandi-validations.

    Raises
    ------
    ValueError
        If the code is the one pinned now.

    """
    pipeline_path = root / PIPELINE_PATH
    pipeline = json.loads(pipeline_path.read_text())
    previous = pipeline["container"]["version"]
    if not changed_validators(previous=previous, code=code):
        message = f"{code} is the version code pinned now."
        raise ValueError(message)
    pipeline["container"]["version"] = code
    pipeline_path.write_text(json.dumps(pipeline, indent=2) + "\n")

    pyproject_path = root / PYPROJECT_PATH
    pyproject_path.write_text(bump_patch_version(pyproject_path.read_text()))

    # The code names the capsule's branch, and with it its directory in the expected output.
    readme_path = root / TESTS_README_PATH
    readme_path.write_text(readme_path.read_text().replace(previous, code))
    return read_version(pyproject_path.read_text())


def title(*, previous: str, code: str) -> str:
    """
    Name the pull request by what it updates.

    Parameters
    ----------
    previous : str
        The version code pinned now.
    code : str
        The new version code.

    Returns
    -------
    str
        The title, in the past tense.

    """
    changes = changed_validators(previous=previous, code=code)
    updates = [f"{name} to {after}" for name, (_, after) in changes.items()]
    return f"Updated {_enumerate(updates)} in the dandi-validation image"


def body(*, root: pathlib.Path, previous: str, code: str, regenerated: bool, run_url: str) -> str:
    """
    Describe the pull request.

    Parameters
    ----------
    root : pathlib.Path
        The root of the repository, with the update applied.
    previous : str
        The version code pinned now.
    code : str
        The new version code.
    regenerated : bool
        Whether the expected output of the tests was regenerated with the new image.
    run_url : str
        The URL of the workflow run that prepared the update.

    Returns
    -------
    str
        The description, in Markdown.

    """
    before = dandi_validations.parse_version_code(previous)
    after = dandi_validations.parse_version_code(code)
    rows = [
        f"| {name} | {before[name]} | {version if version == before[name] else f'**{version}**'} |"
        for name, version in after.items()
    ]
    image = json.loads((root / PIPELINE_PATH).read_text())["container"]["image"].lower()
    codebase_version = read_version((root / PYPROJECT_PATH).read_text())
    if regenerated:
        expected_output = (
            "- Regenerates `tests/expected_output/` with the new image, which this run built from the lock."
        )
    else:
        expected_output = (
            f"- ⚠️ Does **not** regenerate `tests/expected_output/`, since the end-to-end run with the new image "
            f"failed ([run]({run_url})). The EndToEnd job fails until it is regenerated with "
            "`DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1`, as `tests/README.md` describes."
        )
    lines = [
        f"A new release changes the version code of the `dandi-validation` image from `{previous}` to `{code}`.",
        "",
        "| Validator | Pinned now | New |",
        "| --- | --- | --- |",
        *rows,
        "",
        "This pull request:",
        "",
        (
            f"- Re-resolves only the six validators in `{LOCK_PATH}`, with `pixi update {' '.join(after)}`. "
            "The rest of the environment stays as it was."
        ),
        f"- Sets `container.version` in `{PIPELINE_PATH}` to `{code}`.",
        f"- Bumps dandi-validations to {codebase_version}, which names the new capsules.",
        expected_output,
        "",
        (
            f"Merging it runs **Build and publish container**, which mints `{image}:{code}`. "
            "Then **Dispatch all validations** validates every Dandiset into new capsules."
        ),
        "",
        (
            f"Opened by the **Update container** workflow ([run]({run_url})). "
            "If another release changes the version code before this is merged, the workflow replaces this branch."
        ),
    ]
    return "\n".join(lines) + "\n"


def changelog(*, root: pathlib.Path, previous: str, code: str, pull_request_url: str) -> None:
    """
    Add the pull request's entry to the changelog.

    Parameters
    ----------
    root : pathlib.Path
        The root of the repository.
    previous : str
        The version code pinned now.
    code : str
        The new version code.
    pull_request_url : str
        The URL of the pull request.

    Raises
    ------
    ValueError
        If the URL is not that of a pull request.

    """
    match = _PULL_REQUEST_RE.search(pull_request_url)
    if match is None:
        message = f"{pull_request_url!r} is not the URL of a pull request."
        raise ValueError(message)
    changes = changed_validators(previous=previous, code=code)
    updates = [f"{name} from {before} to {after}" for name, (before, after) in changes.items()]
    entry = (
        f"Updated {_enumerate(updates)} in the `dandi-validation` image, whose version code is now `{code}` "
        f"([#{match['number']}]({pull_request_url}))"
    )
    path = root / CHANGELOG_PATH
    path.write_text(add_changelog_entry(path.read_text(), entry=entry))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=pathlib.Path, default=REPOSITORY_ROOT, help="The root of the repository.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validators", help="Print the six packages of the version code.")
    propose_parser = commands.add_parser("propose", help="Pin a new version code and bump the version.")
    propose_parser.add_argument("--code", required=True, help="The new version code.")
    for name, description in [
        ("title", "Print the title of the pull request."),
        ("body", "Print the description of the pull request."),
        ("changelog", "Add the pull request's entry to the changelog."),
    ]:
        command = commands.add_parser(name, help=description)
        command.add_argument("--previous", required=True, help="The version code pinned now.")
        command.add_argument("--code", required=True, help="The new version code.")
        if name == "body":
            command.add_argument("--regenerated", action="store_true", help="The expected output was regenerated.")
            command.add_argument("--run", dest="run_url", required=True, help="The URL of the workflow run.")
        if name == "changelog":
            command.add_argument("--pull", dest="pull_request_url", required=True, help="The pull request's URL.")
    return parser


def _run(arguments: argparse.Namespace, /) -> str:
    root = arguments.root
    match arguments.command:
        case "validators":
            code = json.loads((root / PIPELINE_PATH).read_text())["container"]["version"]
            return " ".join(dandi_validations.parse_version_code(code))
        case "propose":
            return propose(root=root, code=arguments.code)
        case "title":
            return title(previous=arguments.previous, code=arguments.code)
        case "body":
            return body(
                root=root,
                previous=arguments.previous,
                code=arguments.code,
                regenerated=arguments.regenerated,
                run_url=arguments.run_url,
            ).rstrip("\n")
        case _:
            changelog(
                root=root,
                previous=arguments.previous,
                code=arguments.code,
                pull_request_url=arguments.pull_request_url,
            )
            return str(root / CHANGELOG_PATH)


def main(argv: list[str] | None = None, /) -> int:
    """
    Run a command.

    Parameters
    ----------
    argv : list[str] or None, default=None
        The arguments, if not those of this process.

    Returns
    -------
    int
        The exit code.

    """
    arguments = _build_parser().parse_args(argv)
    try:
        output = _run(arguments)
    except ValueError as error:
        # VersionCodeError is a ValueError too.
        sys.stderr.write(f"error: {error}\n")
        return 1
    sys.stdout.write(f"{output}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
