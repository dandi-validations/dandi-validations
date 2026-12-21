"""
Collect the capsules of every Dandiset repository into a capsule table.

Each repository's main is cloned shallowly, then each capsule branch its submodules point at.
Every capsule becomes one row of ``capsules.tsv``, which dandi-validations-records keeps.
"""

import concurrent.futures
import logging
import pathlib
import subprocess
import tempfile

from ._branches import registered_submodules
from ._capsule import CAPSULE_NAME_RE, LATEST, LEGACY_LATEST
from ._capsule_table import capsule_row, capsule_table_bytes, capsule_table_sidecar_bytes
from ._globals import GITHUB_URL, ORGANIZATION

__all__ = [
    "IncompleteCollectionError",
    "collect_capsules",
    "write_records",
]

_log = logging.getLogger(__name__)

_CLONE_URL_TEMPLATE = GITHUB_URL + "/{organization}/{repository}"
# How many repositories are read at once.
_WORKERS = 8


class IncompleteCollectionError(RuntimeError):
    """
    Signal that some repositories or capsules could not be read, after the table of the others is written.

    Parameters
    ----------
    problems : list[str]
        One line for each repository or capsule that could not be read.
    written : list[pathlib.Path]
        The files written for the others.

    """

    def __init__(self, *, problems: list[str], written: list[pathlib.Path]) -> None:
        self.problems = problems
        self.written = written
        super().__init__("\n".join(problems))


def _clone(*, url: str, destination: pathlib.Path, branch: str | None = None) -> str | None:
    command = ["git", "clone", "--quiet", "--depth", "1"]
    if branch is not None:
        command += ["--branch", branch, "--single-branch"]
    result = subprocess.run([*command, url, str(destination)], capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return None
    problem = f"{url}{f' ({branch})' if branch else ''} cannot be cloned: {' '.join(result.stderr.split())}"
    _log.warning(problem)
    return problem


def _submodule_branches(main: pathlib.Path, /) -> dict[str, str]:
    settings = registered_submodules(main)
    return {entry["path"]: entry["branch"] for entry in settings.values() if "path" in entry and "branch" in entry}


def _collect_repository(
    *,
    dandiset_id: str,
    work_directory: pathlib.Path,
    organization: str,
) -> tuple[list[dict], list[str]]:
    """
    Tabulate the capsules of one Dandiset repository.

    Parameters
    ----------
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    work_directory : pathlib.Path
        Where to clone the repository.
    organization : str
        The organization that holds the repository.

    Returns
    -------
    rows : list[dict]
        One row per capsule that could be read.
    problems : list[str]
        One line for the repository, or for each capsule, that could not be read.

    """
    main = work_directory / dandiset_id
    url = _CLONE_URL_TEMPLATE.format(organization=organization, repository=dandiset_id)
    problem = _clone(url=url, destination=main)
    if problem is not None:
        return [], [problem]
    rows = []
    problems = []
    for path, branch in sorted(_submodule_branches(main).items()):
        destination = main / path
        # latest/ holds a second submodule for a capsule that main holds too.
        if path.startswith((f"{LATEST}/", f"{LEGACY_LATEST}/")) or not CAPSULE_NAME_RE.fullmatch(destination.name):
            continue
        if destination.exists():
            # git leaves an empty directory for an uninitialized submodule.
            destination.rmdir()
        problem = _clone(url=url, destination=destination, branch=branch)
        if problem is not None:
            problems.append(problem)
            continue
        # One damaged capsule must not stop the collection of the others.
        try:
            rows.append(capsule_row(destination))
        except Exception as error:  # noqa: BLE001
            problem = f"{url} ({branch}) cannot be read: {error}"
            _log.warning(problem)
            problems.append(problem)
    return rows, problems


def _write_table(*, rows: list[dict], output_directory: pathlib.Path) -> list[pathlib.Path]:
    output_directory.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda row: (row.get("dandiset_id", ""), row["capsule"]))
    contents = {"capsules.tsv": capsule_table_bytes(rows), "capsules.json": capsule_table_sidecar_bytes()}
    written = []
    for name, content in contents.items():
        path = output_directory / name
        path.write_bytes(content)
        written.append(path)
    return written


def _capsule_tag(row: dict, /) -> str:
    match = CAPSULE_NAME_RE.fullmatch(row["capsule"])
    return match.group("capsule_tag") if match else row.get("version") or "unknown"


def write_records(
    *,
    rows: list[dict],
    output_directory: pathlib.Path,
    by_capsule_tag: bool = False,
) -> list[pathlib.Path]:
    """
    Write the capsule table and its sidecar.

    Parameters
    ----------
    rows : list[dict]
        The capsule rows.
    output_directory : pathlib.Path
        Where to write ``capsules.tsv`` and ``capsules.json``.
    by_capsule_tag : bool, default=False
        Whether to write one table per capsule tag instead, each in a directory named by the tag.

    Returns
    -------
    list[pathlib.Path]
        The files written.

    """
    if not by_capsule_tag:
        return _write_table(rows=rows, output_directory=output_directory)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(_capsule_tag(row), []).append(row)
    written = []
    for tag, tag_rows in sorted(groups.items()):
        written += _write_table(rows=tag_rows, output_directory=output_directory / tag)
    return written


def collect_capsules(
    *,
    dandiset_ids: list[str],
    output_directory: pathlib.Path,
    organization: str = ORGANIZATION,
    by_capsule_tag: bool = False,
) -> list[pathlib.Path]:
    """
    Tabulate the capsules of many Dandiset repositories into one capsule table, or one per capsule tag.

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to read.
    output_directory : pathlib.Path
        Where to write ``capsules.tsv`` and ``capsules.json``.
    organization : str, default="dandi-validations"
        The organization that holds the repositories.
    by_capsule_tag : bool, default=False
        Whether to write one table per capsule tag, each in a directory of ``output_directory`` named
        by the tag.

    Returns
    -------
    list[pathlib.Path]
        The files written.

    Raises
    ------
    IncompleteCollectionError
        When a repository or a capsule could not be read, after the table of the others is written.

    """
    with tempfile.TemporaryDirectory(prefix="dandi-validations-collect-") as temporary_directory:
        work_directory = pathlib.Path(temporary_directory)
        with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as executor:
            tables = list(
                executor.map(
                    lambda dandiset_id: _collect_repository(
                        dandiset_id=dandiset_id,
                        work_directory=work_directory,
                        organization=organization,
                    ),
                    dandiset_ids,
                ),
            )
    rows = [row for table, _ in tables for row in table]
    problems = [problem for _, found in tables for problem in found]
    written = write_records(rows=rows, output_directory=output_directory, by_capsule_tag=by_capsule_tag)
    if problems:
        raise IncompleteCollectionError(problems=problems, written=written)
    return written
