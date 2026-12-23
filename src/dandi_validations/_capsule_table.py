"""
Tabulate capsules, one row per capsule, read from the capsule itself.

The collect step builds this table for every Dandiset repository of the organization, as
``capsules.tsv``, which dandi-validations-records keeps. A BIDS-style ``capsules.json`` sidecar
describes its columns.
"""

import collections
import gzip
import hashlib
import io
import json
import pathlib

import generic_stamped_capsule

from ._capsule import (
    CODE,
    DERIVATIVES,
    LOGS,
    RUN_RECORD,
    SUBMITTED_MARKER_PREFIX,
    read_provenance,
)

__all__ = [
    "capsule_row",
    "capsule_table_bytes",
    "capsule_table_sidecar_bytes",
]

_STATUS_LEVELS: dict[generic_stamped_capsule.CapsuleStatus, str] = {
    "pending": "A code directory exists, but the capsule has not been submitted.",
    "stalled": "A submitted marker exists, but nothing has been logged since.",
    "failed": "Logs exist without results: the run failed, or is still in progress.",
    "successful": "A derivatives directory exists: the validation completed.",
    "unknown": "Nothing that would place the capsule in the lifecycle was observed.",
}
_STATUSES = generic_stamped_capsule.CAPSULE_STATUSES
_STATUS_LIST = f"{', '.join(_STATUSES[:-1])} or {_STATUSES[-1]}"

_CAPSULE_TABLE_COLUMNS = {
    "dandiset_id": "The six-digit Dandiset that was validated.",
    "capsule": "The capsule's directory: `pipeline-{pipeline}_tag-{image tag}v{codebase version}`.",
    "status": f"Lifecycle status of the capsule's latest run: {_STATUS_LIST}.",
    "dandiset_version": "The Dandiset version that was validated (e.g. draft).",
    "pipeline": "The pipeline that formed the capsule.",
    "version": "The dandi-validation image's tag: its validator version code.",
    "image_digest": "Digest of that dandi-validation image on GHCR.",
    "codebase": "The version of dandi-validations that formed the capsule.",
    "params": "Short MD5 of the parameter set file.",
    "params_key": "Name of the registered parameter set.",
    "source_digest": "SHA-256 over each asset's path, size and SHA-256.",
    "assets": "Number of assets in the manifest, each registered in the DataLad dataset that was validated.",
    "created_at": "When the capsule's latest run was formed (UTC).",
    "claimed_by": "The GitHub Actions run attempt (or host) that ran it.",
    "run_exit_code": "Exit code of the run (0 for a completed validation, whatever it found).",
    "wall_clock_seconds": "Wall-clock time of the run's steps, each a `datalad containers-run`, measured by duct.",
    "peak_rss_bytes": "Peak resident memory of the process tree of any of the run's steps, measured by duct.",
    "total_results": "Number of validation results recorded.",
    "critical": "Results of severity CRITICAL.",
    "error": "Results of severity ERROR.",
    "warning": "Results of severity WARNING.",
    "hint": "Results of severity HINT.",
    "info": "Results of severity INFO.",
    "files_streamed": "Files whose content was streamed (DANDI.FILE_CONTENT_STREAMED).",
    "files_missing_content": "Files that could not be streamed (DANDI.FILE_CONTENT_MISSING).",
    "files_with_issues": "Files with at least one CRITICAL, ERROR or WARNING result.",
    "results_sha256": (
        "SHA-256 of the results, `derivatives/validation.jsonl`, "
        "or of what `derivatives/validation.jsonl.gz` unpacks to when the capsule holds that alone."
    ),
    "results_gzipped": (
        "Whether the capsule holds its results gzipped, as `derivatives/validation.jsonl.gz`, "
        "beside `derivatives/validation.jsonl` or alone."
    ),
}
_RESULTS_GZIPPED_LEVELS = {
    "true": "The capsule holds `derivatives/validation.jsonl.gz`, which unpacks to `derivatives/validation.jsonl`.",
    "only": (
        "The capsule holds `derivatives/validation.jsonl.gz` alone, as `derivatives/validation.jsonl` would exceed "
        "GitHub's 100 MiB limit for a file, which capsules formed by version 0.17.0 on allow for."
    ),
    "false": "The capsule holds `derivatives/validation.jsonl` only, as capsules formed before version 0.14.0 do.",
}

_RESULTS = "validation.jsonl"
_GZIPPED_RESULTS = f"{_RESULTS}.gz"
_SEVERITIES = ("CRITICAL", "ERROR", "WARNING", "HINT", "INFO")
_ISSUE_SEVERITIES = {"CRITICAL", "ERROR", "WARNING"}
_STREAMED_ID = "DANDI.FILE_CONTENT_STREAMED"
_MISSING_ID = "DANDI.FILE_CONTENT_MISSING"


def _read_json(file_path: pathlib.Path, /) -> dict:
    if not file_path.exists():
        return {}
    try:
        return json.loads(file_path.read_text())
    except json.JSONDecodeError:
        return {}


def _open_results(derivatives_directory: pathlib.Path, /) -> io.BufferedIOBase | None:
    results_file = derivatives_directory / _RESULTS
    if results_file.exists():
        return results_file.open("rb")
    # Results over GitHub's limit for a file are kept gzipped only.
    gzipped_results_file = derivatives_directory / _GZIPPED_RESULTS
    if gzipped_results_file.exists():
        return gzip.open(gzipped_results_file, "rb")
    return None


def _count_results(derivatives_directory: pathlib.Path, /) -> dict[str, int]:
    stream = _open_results(derivatives_directory)
    if stream is None:
        return {}
    severities: collections.Counter[str] = collections.Counter()
    issue_ids: collections.Counter[str] = collections.Counter()
    files_with_issues = set()
    with stream:
        for line in stream:
            if not line.strip():
                continue
            record = json.loads(line)
            severity = record.get("severity") or "NONE"
            severities[severity] += 1
            issue_ids[record.get("id") or ""] += 1
            if severity in _ISSUE_SEVERITIES and record.get("path"):
                files_with_issues.add(record["path"])
    counts = {
        "total_results": severities.total(),
        "files_streamed": issue_ids[_STREAMED_ID],
        "files_missing_content": issue_ids[_MISSING_ID],
        "files_with_issues": len(files_with_issues),
    }
    counts.update({severity.lower(): severities[severity] for severity in _SEVERITIES})
    return counts


def _describe_results(derivatives_directory: pathlib.Path, /) -> dict[str, str]:
    stream = _open_results(derivatives_directory)
    if stream is None:
        return {}
    with stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    gzipped = (derivatives_directory / _GZIPPED_RESULTS).exists()
    plain = (derivatives_directory / _RESULTS).exists()
    return {"results_sha256": digest, "results_gzipped": ("true" if plain else "only") if gzipped else "false"}


def _claimed_by(capsule_directory: pathlib.Path, /) -> str:
    markers = sorted((capsule_directory / CODE).glob(f"{SUBMITTED_MARKER_PREFIX}*"))
    return markers[0].read_text().strip() if markers else ""


def capsule_row(capsule_directory: pathlib.Path, /) -> dict:
    """
    Tabulate a capsule from its provenance, logs and results.

    The counts of results are read from ``derivatives/validation.jsonl``, which a reader can check
    against the row's SHA-256 of it, and the row says whether its gzipped copy,
    ``derivatives/validation.jsonl.gz``, is there too. Results over GitHub's 100 MiB limit for a
    file are kept gzipped only, which the row gives as ``only``, and are then read, and their
    SHA-256 taken, from what the gzipped copy unpacks to.

    Parameters
    ----------
    capsule_directory : pathlib.Path
        The capsule's directory.

    Returns
    -------
    dict
        The capsule's row, with a value (possibly empty) for every column.

    """
    provenance = read_provenance(capsule_directory)
    # A capsule formed before its run had steps holds duct's records of its single run in logs/.
    usage = generic_stamped_capsule.run_usage(capsule_directory)
    run = _read_json(capsule_directory / LOGS / RUN_RECORD)

    row: dict[str, object] = dict.fromkeys(_CAPSULE_TABLE_COLUMNS, "")
    row.update({key: provenance[key] for key in _CAPSULE_TABLE_COLUMNS if key in provenance})
    row["capsule"] = capsule_directory.name
    row["status"] = generic_stamped_capsule.capsule_status(capsule_directory)
    row["claimed_by"] = _claimed_by(capsule_directory)
    row["run_exit_code"] = run.get("exit_code", "")
    row["wall_clock_seconds"] = usage["wall_clock_seconds"] if usage["wall_clock_seconds"] is not None else ""
    row["peak_rss_bytes"] = usage["peak_rss_bytes"] if usage["peak_rss_bytes"] is not None else ""
    row.update(_count_results(capsule_directory / DERIVATIVES))
    row.update(_describe_results(capsule_directory / DERIVATIVES))
    return row


def _format(value: object, /) -> str:
    text = "n/a" if value in ("", None) else str(value)
    return text.replace("\t", " ").replace("\n", " ")


def capsule_table_bytes(rows: list[dict], /) -> bytes:
    """
    Write capsule rows as a BIDS-style TSV.

    Parameters
    ----------
    rows : list[dict]
        The rows.

    Returns
    -------
    bytes
        The TSV, with a header, and ``n/a`` for empty values.

    """
    lines = ["\t".join(_CAPSULE_TABLE_COLUMNS)]
    lines.extend("\t".join(_format(row.get(column)) for column in _CAPSULE_TABLE_COLUMNS) for row in rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


def capsule_table_sidecar_bytes() -> bytes:
    """
    Describe the columns of the capsule table, as a BIDS-style JSON sidecar.

    Returns
    -------
    bytes
        The sidecar.

    """
    sidecar: dict[str, dict] = {
        column: {"Description": description} for column, description in _CAPSULE_TABLE_COLUMNS.items()
    }
    sidecar["status"]["Levels"] = {status: _STATUS_LEVELS[status] for status in _STATUSES}
    sidecar["results_gzipped"]["Levels"] = _RESULTS_GZIPPED_LEVELS
    return (json.dumps(sidecar, indent=2) + "\n").encode("utf-8")
