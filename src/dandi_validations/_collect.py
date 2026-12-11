"""
Collect the capsules of every Dandiset repository into a capsule table and an issue table.

Each repository's main is cloned shallowly, then each capsule branch its submodules point at.
Every capsule becomes one row of ``capsules.tsv``, and its results count towards the issues of
``issues.tsv``, which dandi-validations-records keeps.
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
from ._issue_table import capsule_issues, issue_table_bytes, issue_table_sidecar_bytes

__all__ = [
    "collect_capsules",
    "write_records",
]

_log = logging.getLogger(__name__)

_CLONE_URL_TEMPLATE = GITHUB_URL + "/{organization}/{repository}"
# How many repositories are read at once.
_WORKERS = 8


def _clone(*, url: str, destination: pathlib.Path, branch: str | None = None) -> bool:
    command = ["git", "clone", "--quiet", "--depth", "1"]
    if branch is not None:
        command += ["--branch", branch, "--single-branch"]
    result = subprocess.run([*command, url, str(destination)], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        _log.warning("Could not clone %s%s: %s", url, f" ({branch})" if branch else "", result.stderr.strip())
    return result.returncode == 0


def _submodule_branches(main: pathlib.Path, /) -> dict[str, str]:
    settings = registered_submodules(main)
    return {entry["path"]: entry["branch"] for entry in settings.values() if "path" in entry and "branch" in entry}


def _collect_repository(
    *,
    dandiset_id: str,
    work_directory: pathlib.Path,
    organization: str,
) -> tuple[list[dict], list[dict]]:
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
    tuple[list[dict], list[dict]]
        One row per capsule, and the issues of each capsule, or neither when the repository cannot be
        cloned.

    """
    main = work_directory / dandiset_id
    url = _CLONE_URL_TEMPLATE.format(organization=organization, repository=dandiset_id)
    if not _clone(url=url, destination=main):
        return [], []
    capsules = []
    for path, branch in sorted(_submodule_branches(main).items()):
        destination = main / path
        # latest/ holds a second submodule for a capsule that main holds too.
        if path.startswith((f"{LATEST}/", f"{LEGACY_LATEST}/")) or not CAPSULE_NAME_RE.fullmatch(destination.name):
            continue
        if destination.exists():
            # git leaves an empty directory for an uninitialized submodule.
            destination.rmdir()
        if _clone(url=url, destination=destination, branch=branch):
            capsules.append(destination)
    rows = [capsule_row(capsule) for capsule in capsules]
    issues = [found for capsule in capsules for found in capsule_issues(capsule)]
    return rows, issues


def _write_tables(*, rows: list[dict], issues: list[dict], output_directory: pathlib.Path) -> list[pathlib.Path]:
    output_directory.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda row: (row.get("dandiset_id", ""), row["capsule"]))
    validated = len({row.get("dandiset_id") for row in rows if row.get("status") == "successful"})
    contents = {
        "capsules.tsv": capsule_table_bytes(rows),
        "capsules.json": capsule_table_sidecar_bytes(),
        "issues.tsv": issue_table_bytes(issues=issues, validated=validated),
        "issues.json": issue_table_sidecar_bytes(),
    }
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
    issues: list[dict] | None = None,
    by_capsule_tag: bool = False,
) -> list[pathlib.Path]:
    """
    Write the capsule table, the issue table and their sidecars.

    Parameters
    ----------
    rows : list[dict]
        The capsule rows.
    output_directory : pathlib.Path
        Where to write ``capsules.tsv``, ``issues.tsv`` and their sidecars.
    issues : list[dict], optional
        The issues of those capsules, from ``capsule_issues``. Without them, the issue table has no rows.
    by_capsule_tag : bool, default=False
        Whether to write one pair of tables per capsule tag instead, each in a directory named by the tag.

    Returns
    -------
    list[pathlib.Path]
        The files written.

    """
    issues = issues or []
    if not by_capsule_tag:
        return _write_tables(rows=rows, issues=issues, output_directory=output_directory)
    groups: dict[str, tuple[list[dict], list[dict]]] = {}
    for row in rows:
        groups.setdefault(_capsule_tag(row), ([], []))[0].append(row)
    for found in issues:
        groups.setdefault(_capsule_tag(found), ([], []))[1].append(found)
    written = []
    for tag, (tag_rows, tag_issues) in sorted(groups.items()):
        written += _write_tables(rows=tag_rows, issues=tag_issues, output_directory=output_directory / tag)
    return written


def collect_capsules(
    *,
    dandiset_ids: list[str],
    output_directory: pathlib.Path,
    organization: str = ORGANIZATION,
    by_capsule_tag: bool = False,
) -> list[pathlib.Path]:
    """
    Tabulate the capsules of many Dandiset repositories and their issues, or do so per capsule tag.

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to read.
    output_directory : pathlib.Path
        Where to write ``capsules.tsv``, ``issues.tsv`` and their sidecars.
    organization : str, default="dandi-validations"
        The organization that holds the repositories.
    by_capsule_tag : bool, default=False
        Whether to write one pair of tables per capsule tag, each in a directory of ``output_directory``
        named by the tag.

    Returns
    -------
    list[pathlib.Path]
        The files written.

    """
    with tempfile.TemporaryDirectory(prefix="dandi-validations-collect-") as temporary_directory:
        work_directory = pathlib.Path(temporary_directory)
        with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as executor:
            collected = list(
                executor.map(
                    lambda dandiset_id: _collect_repository(
                        dandiset_id=dandiset_id,
                        work_directory=work_directory,
                        organization=organization,
                    ),
                    dandiset_ids,
                ),
            )
    rows = [row for repository_rows, _ in collected for row in repository_rows]
    issues = [found for _, repository_issues in collected for found in repository_issues]
    return write_records(rows=rows, output_directory=output_directory, issues=issues, by_capsule_tag=by_capsule_tag)
