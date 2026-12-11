"""
Tabulate the issues that capsules found, one row per issue, over the capsules of one capsule tag.

The collect step builds this table beside the capsule table, as ``issues.tsv``, which
dandi-validations-records keeps. Its rows are sorted by how many Dandisets have each issue, so
the first ones are the most common issues. A BIDS-style ``issues.json`` sidecar describes its
columns.
"""

import collections
import json
import pathlib
import re

from ._capsule import DERIVATIVES, read_provenance

__all__ = [
    "capsule_issues",
    "issue_name",
    "issue_table_bytes",
    "issue_table_sidecar_bytes",
]

# INFO results record what a validation did, such as streaming a file, not a problem it found.
_ISSUE_SEVERITIES = ("CRITICAL", "ERROR", "WARNING", "HINT")
# pynwb names the object in each of its IDs, as in
# "pynwb.VectorIndex/description (units/spike_times_index): argument missing".
_PYNWB_OBJECT = re.compile(r"^(?P<type>pynwb\.\S+) \([^()]*\): (?P<message>.*)$")
# Some of its messages also quote what the file holds there.
_QUOTED_DATA = re.compile(r"(?P<found>got non-array data) '.*'$")
_EXAMPLE_DANDISETS = 5

_ISSUE_TABLE_COLUMNS = {
    "issue": "The issue: its ID, less the object and the data that pynwb names in its IDs.",
    "severity": (
        "The severity of its results, as `dandi validate` reports it: CRITICAL, ERROR, WARNING or HINT. Results of "
        "severity INFO, which record what the validation did, are not issues."
    ),
    "validator": "The validator that reported it.",
    "standard": "The standard it was reported against.",
    "dandisets": "Number of Dandisets with at least one result of it.",
    "share_of_dandisets": "Fraction of the Dandisets whose capsule of this tag succeeded that have it.",
    "results": "Number of its results.",
    "files": "Number of files with at least one result of it.",
    "ids": "Number of distinct IDs of its results.",
    "example_id": "The ID with the most results.",
    "example_dandisets": "Up to five of the Dandisets with the most results of it, separated by commas.",
}


def issue_name(issue_id: str, /) -> str:
    """
    Name the issue that a result's ID reports, so that results of one issue share a name.

    pynwb names the object of each issue in its ID, and in some messages quotes the data it found
    there. Both are dropped, so that one issue in many objects or files is counted once. Every other
    ID is its own name.

    Parameters
    ----------
    issue_id : str
        The ``id`` of a result.

    Returns
    -------
    str
        The name of its issue.

    """
    match = _PYNWB_OBJECT.match(issue_id)
    if match is None:
        return issue_id
    message = _QUOTED_DATA.sub(r"\g<found>", match["message"])
    return f"{match['type']}: {message}"


def capsule_issues(capsule_directory: pathlib.Path, /) -> list[dict]:
    """
    Count the issues in a capsule's results, read from ``derivatives/validation.jsonl``.

    Parameters
    ----------
    capsule_directory : pathlib.Path
        The capsule's directory.

    Returns
    -------
    list[dict]
        One entry per issue, with its ``issue``, ``severity``, ``validator`` and ``standard``, the
        number of its ``results`` and of the ``files`` they are in, and the number of results of each
        of its IDs (``ids``). Each also names its ``capsule`` and its ``dandiset_id``. A capsule
        without results has none.

    """
    results_file = capsule_directory / DERIVATIVES / "validation.jsonl"
    if not results_file.exists():
        return []
    found: dict[tuple[str, str, str, str], dict] = {}
    with results_file.open() as stream:
        for line in stream:
            if not line.strip():
                continue
            record = json.loads(line)
            severity = record.get("severity")
            if severity not in _ISSUE_SEVERITIES:
                continue
            origin = record.get("origin") or {}
            issue_id = record.get("id") or ""
            key = (issue_name(issue_id), severity, origin.get("validator") or "", origin.get("standard") or "")
            entry = found.setdefault(key, {"results": 0, "paths": set(), "ids": collections.Counter()})
            entry["results"] += 1
            entry["ids"][issue_id] += 1
            if record.get("path"):
                entry["paths"].add(record["path"])
    dandiset_id = read_provenance(capsule_directory).get("dandiset_id", "")
    return [
        {
            "capsule": capsule_directory.name,
            "dandiset_id": dandiset_id,
            "issue": issue,
            "severity": severity,
            "validator": validator,
            "standard": standard,
            "results": entry["results"],
            "files": len(entry["paths"]),
            "ids": dict(entry["ids"]),
        }
        for (issue, severity, validator, standard), entry in found.items()
    ]


def _format(value: object, /) -> str:
    text = "n/a" if value in ("", None) else str(value)
    return text.replace("\t", " ").replace("\n", " ")


def _issue_rows(*, issues: list[dict], validated: int) -> list[dict]:
    groups: dict[tuple[str, str, str, str], dict] = {}
    for found in issues:
        key = (found["issue"], found["severity"], found["validator"], found["standard"])
        group = groups.setdefault(key, {"by_dandiset": collections.Counter(), "files": 0, "ids": collections.Counter()})
        group["by_dandiset"][found["dandiset_id"]] += found["results"]
        group["files"] += found["files"]
        group["ids"].update(found["ids"])
    rows = []
    for (issue, severity, validator, standard), group in groups.items():
        by_dandiset, ids = group["by_dandiset"], group["ids"]
        examples = sorted(by_dandiset, key=lambda dandiset_id: (-by_dandiset[dandiset_id], dandiset_id))
        rows.append(
            {
                "issue": issue,
                "severity": severity,
                "validator": validator,
                "standard": standard,
                "dandisets": len(by_dandiset),
                "share_of_dandisets": round(len(by_dandiset) / validated, 4) if validated else "",
                "results": by_dandiset.total(),
                "files": group["files"],
                "ids": len(ids),
                "example_id": min(ids, key=lambda issue_id: (-ids[issue_id], issue_id)),
                "example_dandisets": ",".join(examples[:_EXAMPLE_DANDISETS]),
            },
        )
    rows.sort(key=lambda row: (-row["dandisets"], -row["results"], row["issue"], row["severity"]))
    return rows


def issue_table_bytes(*, issues: list[dict], validated: int) -> bytes:
    """
    Tabulate the issues of the capsules of one capsule tag as a BIDS-style TSV.

    Parameters
    ----------
    issues : list[dict]
        The issues of each capsule, from ``capsule_issues``.
    validated : int
        How many Dandisets were validated with the tag: those whose capsule is successful.

    Returns
    -------
    bytes
        The TSV, with a header and one row per issue, the most common first, and ``n/a`` for empty
        values.

    """
    lines = ["\t".join(_ISSUE_TABLE_COLUMNS)]
    lines.extend(
        "\t".join(_format(row[column]) for column in _ISSUE_TABLE_COLUMNS)
        for row in _issue_rows(issues=issues, validated=validated)
    )
    return ("\n".join(lines) + "\n").encode("utf-8")


def issue_table_sidecar_bytes() -> bytes:
    """
    Describe the columns of the issue table, as a BIDS-style JSON sidecar.

    Returns
    -------
    bytes
        The sidecar.

    """
    sidecar = {column: {"Description": description} for column, description in _ISSUE_TABLE_COLUMNS.items()}
    return (json.dumps(sidecar, indent=2) + "\n").encode("utf-8")
