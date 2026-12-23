"""
The expected output of a job on Dandiset 000006, whose S3 manifest is frozen in tests/example_dandiset.

The job runs a frozen image too (EXAMPLE_VERSION_CODE of conftest.py), so a new image pinned in
pipeline.json changes nothing here.

``tests/expected_output`` holds, branch by branch, what the Dandiset's repository holds after one
validation. ``main/`` is the repository's main branch. The branch named by the capsule's tag holds
the capsule, with ``code/``, ``logs/``, ``derivatives/`` and ``sourcedata/`` side by side. The jobs
run against local stand-ins for GitHub. See tests/README.md.

To regenerate the expected output after an intended change, run these tests with
``DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1`` and review the diff. Only the test that runs
the container writes ``logs/``, ``derivatives/`` and ``code/envs/``.
"""

import difflib
import gzip
import itertools
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from dandi_validations import Capsule, load_pipeline, read_dataset_description, run_job

from .conftest import (
    EXAMPLE_DANDISET_ID,
    EXAMPLE_DANDISET_YAML_URL,
    EXAMPLE_MANIFEST_DIRECTORY,
    IMAGE_CACHE_VARIABLE,
    NOW,
    TESTS_DIRECTORY,
    World,
    git,
    require_image,
    validate_bids,
)

EXPECTED_OUTPUT_DIRECTORY = TESTS_DIRECTORY / "expected_output"
# Where to leave a copy of the repository the run made, as compared, e.g. for CI to upload.
ACTUAL_OUTPUT_VARIABLE = "DANDI_VALIDATIONS_ACTUAL_OUTPUT"

REGENERATE = os.environ.get("DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT") == "1"

# What the run writes into a claimed capsule, and main's second submodule for it once it succeeds.
# Then what it changes: `datalad containers-add` registers the image in the capsule's DataLad
# configuration, and main's .gitmodules names the submodule in derivatives/latest/.
CAPSULE_RUN_OUTPUTS = ("logs/", "derivatives/", "code/envs/", f"sourcedata/{EXAMPLE_DANDISET_ID}/")
MAIN_RUN_OUTPUTS = ("derivatives/latest/",)
CHANGED_BY_RUN = (".datalad/config", ".gitmodules")
# generic-stamped-capsule adds the image's key to the capsule's provenance once it has the image.
CAPSULE_CHANGED_BY_RUN = ("dataset_description.json",)
# These logs hold progress output and samples taken while the run goes. Their expected copies show
# one run, and only their presence is checked.
# Each step of the run is in its own directory of logs.
STEPS = ("image", "validate", "summarize")
SHOWCASE_LOGS = (
    *(f"logs/{step}/{name}" for step in STEPS for name in ("duct_stdout", "duct_stderr", "duct_usage.jsonl")),
    "logs/run.log",
    f"logs/source-{EXAMPLE_DANDISET_ID}.log",
)
# Measurements and host details in the other logs, which show as "<varies>". A "*" stands for
# each item of a list.
_DUCT_INFO_FIELDS = (
    "system",
    "execution_summary.wall_clock_time",
    "execution_summary.peak_rss",
    "execution_summary.average_rss",
    "execution_summary.peak_vsz",
    "execution_summary.average_vsz",
    "execution_summary.peak_pmem",
    "execution_summary.average_pmem",
    "execution_summary.peak_pcpu",
    "execution_summary.average_pcpu",
    "execution_summary.num_samples",
    "execution_summary.num_reports",
    "execution_summary.start_time",
    "execution_summary.end_time",
)
VARYING_LOG_FIELDS = {
    **{f"logs/{step}/duct_info.json": _DUCT_INFO_FIELDS for step in STEPS},
    "logs/run.json": ("started_at", "finished_at", "host", "image", "steps.*.started_at", "steps.*.finished_at"),
}
VARIES = "<varies>"

_DATASET_ID_RE = re.compile(
    r"((?:^|\s)(?:datalad-)?id = )[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.MULTILINE,
)
# Where the run's files are, in the results and logs, which a version bump would otherwise rename.
_CAPSULE_PATH_RE = re.compile(rf'"[^"\s]*?/(sourcedata/(?={EXAMPLE_DANDISET_ID}[/"]))')
_ANNEX_OBJECT_RE = re.compile(r"\.git/annex/objects/\S+")
# Only the image's key depends on how it was built. The Dandiset's files and manifest have theirs
# from the frozen example, so sourcedata/ shows them as they are.
IMAGE_DIRECTORY = "code/envs/"
# How the expected output shows a submodule, which names the branch it pins.
_SUBMODULE_RE = re.compile(r"Subproject commit <head of branch (?P<branch>\S+)>\n")
GZIPPED_SUFFIX = ".gz"


def labels(world: World, /) -> dict[str, str]:
    """
    Name what differs from run to run, as the expected output shows it.

    Returns
    -------
    dict[str, str]
        The placeholder of each commit, and of the directory the world is in.

    """
    names = {str(world.github.parent): "<tmp>"}
    for branch, sha in _heads(world.repository).items():
        if branch != "main":
            names[sha] = f"<head of branch {branch}>"
    image_cache = os.environ.get(IMAGE_CACHE_VARIABLE)
    if image_cache:
        names[image_cache] = "<image cache>"
    # generic-stamped-capsule's record of the run digests its inputs, the image's path among them,
    # and names the image's key, which depends on how it was built.
    pipeline = load_pipeline()
    capsule = Capsule(
        repository_root=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        pipeline_name=pipeline.name,
        tag=pipeline.capsule_tag,
    )
    stamped = read_dataset_description(capsule.path).get("StampedCapsule", {})
    if "identity" in stamped:
        names[stamped["identity"]] = "<identity of the run>"
    for field in ("key", "sha256"):
        if field in stamped.get("container", {}):
            names[stamped["container"][field]] = f"<{field} of the image>"
    return names


def _heads(repository: pathlib.Path, /) -> dict[str, str]:
    output = git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", cwd=repository)
    return dict(line.split(" ", 1) for line in output.splitlines())


def normalize(*, text: str, names: dict[str, str]) -> str:
    """
    Replace what differs from run to run with the placeholders the expected output shows.

    Returns
    -------
    str
        The text, with placeholders.

    """
    for value, name in sorted(names.items(), key=lambda item: -len(item[0])):
        text = text.replace(value, name)
    text = _DATASET_ID_RE.sub(r"\1<datalad dataset id>", text)
    return _CAPSULE_PATH_RE.sub(r'"<capsule>/\1', text)


def _vary(value: object, /) -> object:
    if isinstance(value, dict):
        return {key: _vary(item) for key, item in value.items()}
    return VARIES


def _normalize_log(*, path: str, text: str) -> str:
    """Show a JSON log indented, with its measurements and host details as ``<varies>``."""
    content = json.loads(text)
    for field in VARYING_LOG_FIELDS.get(path, ()):
        *parents, key = field.split(".")
        holders = [content]
        for name in parents:
            holders = [item for holder in holders for item in (holder if name == "*" else [holder[name]])]
        for holder in holders:
            holder[key] = _vary(holder[key])
    return json.dumps(content, indent=2) + "\n"


def _sort_results(text: str, /) -> str:
    """Order results by file, then issue ID, since ``dandi validate --jobs`` writes them as its workers finish."""
    lines = [line for line in text.splitlines() if line.strip()]
    keys = {line: (json.loads(line).get("path") or "", json.loads(line).get("id") or "", line) for line in lines}
    return "".join(line + "\n" for line in sorted(lines, key=keys.__getitem__))


def _blob(*, repository: pathlib.Path, sha: str) -> bytes:
    return subprocess.run(["git", "cat-file", "blob", sha], cwd=repository, capture_output=True, check=True).stdout


def _show_gzipped(*, repository: pathlib.Path, path: str, sha: str, plain_sha: str | None) -> str:
    """Show a gzipped copy by the file it copies when it unpacks to exactly that file, else by what it unpacks to."""
    content = gzip.decompress(_blob(repository=repository, sha=sha))
    if plain_sha is not None and content == _blob(repository=repository, sha=plain_sha):
        return f"<{pathlib.PurePosixPath(path).stem}, gzipped>\n"
    return content.decode()


def materialize(*, repository: pathlib.Path, ref: str, destination: pathlib.Path, names: dict[str, str]) -> None:
    """
    Write the files of a ref as GitHub shows them.

    Files hold their content, symbolic links show as ``-> target``, and submodules as
    ``Subproject commit <commit>``. JSON logs are indented, and results sorted. A gzipped copy of
    a file shows as ``<name, gzipped>`` when it unpacks to exactly that file.
    """
    output = git("ls-tree", "-r", "-z", ref, cwd=repository)
    entries = [entry.split("\t", 1) for entry in filter(None, output.split("\0"))]
    blobs = {path: info.split(" ")[2] for info, path in entries}
    for info, path in entries:
        mode, _, sha = info.split(" ")
        if mode == "160000":
            content = f"Subproject commit {sha}\n"
        elif path.endswith(GZIPPED_SUFFIX):
            plain_sha = blobs.get(path.removesuffix(GZIPPED_SUFFIX))
            content = _show_gzipped(repository=repository, path=path, sha=sha, plain_sha=plain_sha)
        elif mode == "120000":
            content = f"-> {git('cat-file', 'blob', sha, cwd=repository)}\n"
        else:
            content = git("cat-file", "blob", sha, cwd=repository)
        content = normalize(text=content, names=names)
        if path.startswith(IMAGE_DIRECTORY):
            content = _ANNEX_OBJECT_RE.sub(".git/annex/objects/<annex key of the image>", content)
        if path.startswith("logs/") and path.endswith(".json"):
            content = _normalize_log(path=path, text=content)
        if path == "derivatives/validation.jsonl":
            content = _sort_results(content)
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


def _branch_path(relative: pathlib.Path, /) -> str:
    return pathlib.PurePosixPath(*relative.parts[1:]).as_posix()


def _is_run_output(relative: pathlib.Path, /) -> bool:
    # main and the capsule each hold a derivatives/, for the capsules and for the results.
    run_outputs = MAIN_RUN_OUTPUTS if relative.parts[0] == "main" else CAPSULE_RUN_OUTPUTS
    return _branch_path(relative).startswith(run_outputs)


def _is_changed_by_run(relative: pathlib.Path, /) -> bool:
    path = _branch_path(relative)
    return path.startswith(CHANGED_BY_RUN) or (relative.parts[0] != "main" and path in CAPSULE_CHANGED_BY_RUN)


def _regenerate(*, actual: pathlib.Path, expected: pathlib.Path, claimed: bool) -> None:
    if not claimed:
        if expected.exists():
            shutil.rmtree(expected)
        shutil.copytree(actual, expected)
        return
    for path in actual.rglob("*"):
        relative = path.relative_to(actual)
        if path.is_file() and not _is_changed_by_run(relative):
            (expected / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, expected / relative)


def _difference(*, actual: pathlib.Path, expected: pathlib.Path, relative: pathlib.Path) -> str | None:
    actual_content = (actual / relative).read_text()
    expected_content = (expected / relative).read_text()
    if actual_content == expected_content:
        return None
    diff = difflib.unified_diff(
        expected_content.splitlines(),
        actual_content.splitlines(),
        fromfile=f"expected/{relative}",
        tofile=f"actual/{relative}",
        lineterm="",
    )
    return "\n".join(itertools.islice(diff, 60))


def assert_matches_expected(*, actual: pathlib.Path, expected: pathlib.Path, claimed: bool = False) -> None:
    """
    Compare a materialized repository with the expected output, file by file.

    With ``claimed``, the capsule has been claimed but not run. It is compared with what the
    expected output holds besides the run's outputs, and the files the run changes are only
    checked to be there. Regenerating then writes only what the claimed capsule holds.

    Raises
    ------
    AssertionError
        If the files differ, showing the start of each difference so that it can be read from a
        CI runner's log.

    """
    if REGENERATE:
        _regenerate(actual=actual, expected=expected, claimed=claimed)

    actual_files = {path.relative_to(actual) for path in actual.rglob("*") if path.is_file()}
    expected_files = {path.relative_to(expected) for path in expected.rglob("*") if path.is_file()}
    if claimed:
        expected_files = {path for path in expected_files if not _is_run_output(path)}
    assert actual_files == expected_files, (
        f"File trees differ.\nMissing: {sorted(map(str, expected_files - actual_files))}\n"
        f"Unexpected: {sorted(map(str, actual_files - expected_files))}"
    )
    checked = sorted(
        path
        for path in expected_files
        if not _branch_path(path).startswith(SHOWCASE_LOGS) and not (claimed and _is_changed_by_run(path))
    )
    differences = [
        difference
        for relative in checked
        if (difference := _difference(actual=actual, expected=expected, relative=relative)) is not None
    ]
    if differences:
        message = f"{len(differences)} files differ from {expected}:\n" + "\n".join(differences)
        raise AssertionError(message)


def _materialize_branches(*, world: World, names: dict[str, str], destination: pathlib.Path) -> None:
    for branch in ("main", load_pipeline().capsule_tag):
        materialize(repository=world.repository, ref=branch, destination=destination / branch, names=names)


def check_out(*, expected: pathlib.Path, destination: pathlib.Path) -> list[str]:
    """
    Lay the expected output out as a clone of main with every submodule checked out.

    The expected output shows each submodule as a file that names the branch it pins. Each becomes
    a copy of that branch's directory.

    Returns
    -------
    list[str]
        The paths of the submodules, in the clone.

    """
    shutil.copytree(expected / "main", destination)
    submodules = []
    for path in sorted(path for path in destination.rglob("*") if path.is_file()):
        match = _SUBMODULE_RE.fullmatch(path.read_text())
        if match is None:
            continue
        path.unlink()
        shutil.copytree(expected / match["branch"], path)
        submodules.append(path.relative_to(destination).as_posix())
    return submodules


@pytest.mark.ai_generated
def test_expected_output_is_a_valid_bids_dataset(tmp_path: pathlib.Path) -> None:
    clone = tmp_path / EXAMPLE_DANDISET_ID
    submodules = check_out(expected=EXPECTED_OUTPUT_DIRECTORY, destination=clone)
    (tag,) = (branch.name for branch in EXPECTED_OUTPUT_DIRECTORY.iterdir() if branch.name != "main")
    capsule = f"derivatives/capsules/pipeline-dandi+validate_tag-{tag}"
    assert submodules == [capsule, f"derivatives/latest/pipeline-dandi+validate_tag-{tag}"]

    # main, and its capsule on its own, since main's derivatives/ holds it a level too deep for the
    # validator to find it.
    assert validate_bids(clone) == []
    assert validate_bids(clone / capsule) == []


@pytest.mark.ai_generated
def test_claimed_capsule_matches_expected_output(world: World, tmp_path: pathlib.Path) -> None:
    exit_code = run_job(
        path=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        push_to="origin",
        manifest_directory=world.manifest_directory,
        # The same job as the one that runs below, which its specification records.
        time_limit_minutes=60,
        claim_only=True,
        now=NOW,
    )
    assert exit_code == 0

    actual = tmp_path / "actual"
    _materialize_branches(world=world, names=labels(world), destination=actual)
    assert_matches_expected(actual=actual, expected=EXPECTED_OUTPUT_DIRECTORY, claimed=True)


@pytest.mark.ai_generated
@pytest.mark.container
def test_validated_capsule_matches_expected_output(
    world: World,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    image_cache = require_image()

    def validate() -> int:
        return run_job(
            path=world.runner,
            dandiset_id=EXAMPLE_DANDISET_ID,
            push_to="origin",
            time_limit_minutes=60,
            manifest_directory=world.manifest_directory,
            dandiset_yaml_url=EXAMPLE_DANDISET_YAML_URL,
            now=NOW,
        )

    assert validate() == 0

    names = {**labels(world), image_cache: "<image cache>", sys.prefix: "<python>"}
    actual = tmp_path / "actual"
    _materialize_branches(world=world, names=names, destination=actual)
    if os.environ.get(ACTUAL_OUTPUT_VARIABLE):
        shutil.copytree(actual, os.environ[ACTUAL_OUTPUT_VARIABLE], dirs_exist_ok=True)
    assert_matches_expected(actual=actual, expected=EXPECTED_OUTPUT_DIRECTORY)
    # The world pins the version of dandi-validations, which names the capsule's branch.
    assert "[DATALAD RUNCMD]" in git("log", "--format=%s", load_pipeline().capsule_tag, cwd=world.repository)
    # The run registered each file it minted in the clone's one git-annex, whose branch records
    # where each file downloads from for every clone.
    recorded = git("log", "--patch", "git-annex", cwd=world.repository)
    manifest = json.loads((EXAMPLE_MANIFEST_DIRECTORY / "assets.jsonld").read_text())
    blobs = [url for asset in manifest for url in asset["contentUrl"] if "/blobs/" in url]
    assert len(blobs) == len(manifest)
    assert [url for url in [*blobs, EXAMPLE_DANDISET_YAML_URL] if url not in recorded] == []
    # The run downloaded only the dandiset.yaml, which is the example's frozen copy.
    pipeline = load_pipeline()
    capsule = world.runner / "derivatives" / "capsules" / f"pipeline-{pipeline.name}_tag-{pipeline.capsule_tag}"
    dataset = capsule / "sourcedata" / EXAMPLE_DANDISET_ID
    assert (dataset / "dandiset.yaml").read_bytes() == (EXAMPLE_MANIFEST_DIRECTORY / "dandiset.yaml").read_bytes()
    assert [path for path in dataset.rglob("*.nwb") if path.exists()] == []

    # A second run finds the successful capsule and does nothing.
    with caplog.at_level(logging.INFO):
        assert validate() == 0
    assert "already validated these inputs" in caplog.text
