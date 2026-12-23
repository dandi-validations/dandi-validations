"""
Collect the capsules of every Dandiset repository into a capsule table.

generic-stamped-capsule's ``collect`` clones each repository's main shallowly, then each capsule
branch its submodules point at, and reads every capsule into one row of ``capsules.tsv``, which
dandi-validations-records keeps. A repository or capsule it cannot clone or read is left out of the
table, which is written all the same, and then named by ``IncompleteCollectionError``.
"""

import pathlib

import generic_stamped_capsule

from ._capsule import CAPSULE_NAME_RE, LATEST, LEGACY_LATEST
from ._capsule_table import capsule_row, capsule_table_bytes, capsule_table_sidecar_bytes
from ._globals import GITHUB_URL, ORGANIZATION

__all__ = [
    "IncompleteCollectionError",
    "collect_capsules",
    "write_records",
]

IncompleteCollectionError = generic_stamped_capsule.IncompleteCollectionError

_CLONE_URL_TEMPLATE = GITHUB_URL + "/{organization}/{repository}"
# How many repositories are read at once.
_WORKERS = 8


def _is_capsule(path: str, /) -> bool:
    # latest/ holds a second submodule for a capsule that main holds too.
    if path.startswith((f"{LATEST}/", f"{LEGACY_LATEST}/")):
        return False
    return CAPSULE_NAME_RE.fullmatch(pathlib.PurePosixPath(path).name) is not None


def _read_capsule(capsule_directory: pathlib.Path, _location: generic_stamped_capsule.CapsuleLocation) -> dict:
    return capsule_row(capsule_directory)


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
        When a repository or a capsule could not be cloned or read, once the table of the others is
        written. It names each one in ``problems``, and holds the files written in ``written``.

    """
    collection = generic_stamped_capsule.collect(
        read=_read_capsule,
        superdatasets=[
            _CLONE_URL_TEMPLATE.format(organization=organization, repository=dandiset_id)
            for dandiset_id in dandiset_ids
        ],
        include=_is_capsule,
        # Each capsule is a branch of its Dandiset's repository, which the submodules of main point at.
        same_repository=True,
        workers=_WORKERS,
    )
    written = write_records(rows=collection.rows, output_directory=output_directory, by_capsule_tag=by_capsule_tag)
    collection.raise_if_incomplete(written=written)
    return written
