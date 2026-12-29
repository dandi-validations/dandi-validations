"""
The expected repositories of two Dandisets, each after one job on the inputs frozen in tests/example_dandiset.

``tests/expected_repository_1`` is Dandiset 000006, a Dandiset as most are: its capsule runs the
image's ``dandi-validation`` command, and its ``code/`` holds nothing but the specification and the
parameters. ``tests/expected_repository_2`` is Dandiset 000027, whose repository adds a step of its
own, with the script that it runs, in ``code/`` on its main.

The jobs run a frozen image too (EXAMPLE_VERSION_CODE of conftest.py), so a new image pinned in
pipeline.json changes nothing here.

Each holds, branch by branch, what the Dandiset's repository holds after one validation. ``main/``
is the repository's main branch. The branch named by the capsule's tag holds the capsule, with
``code/``, ``logs/``, ``derivatives/`` and ``sourcedata/`` side by side. The jobs run against local
stand-ins for GitHub. See tests/README.md.

To regenerate them after an intended change, run these tests with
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

import generic_stamped_capsule
import pytest

from dandi_validations import Capsule, load_pipeline, read_dataset_description, run_job

from .conftest import (
    EXAMPLES,
    IMAGE_CACHE_VARIABLE,
    NOW,
    ExampleDandiset,
    World,
    build_example_world,
    git,
    require_image,
    validate_bids,
)

# Where to leave a copy of the repository the run made, as compared, e.g. for CI to upload.
ACTUAL_OUTPUT_VARIABLE = "DANDI_VALIDATIONS_ACTUAL_OUTPUT"

REGENERATE = os.environ.get("DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT") == "1"

# What the run writes into a claimed capsule, and main's second submodule for it once it succeeds.
# Then what it changes: `datalad containers-add` registers the image in the capsule's DataLad
# configuration, and main's .gitmodules names the submodule in derivatives/latest/.
_CAPSULE_RUN_OUTPUT_RE = re.compile(r"(?:logs|derivatives|code/envs|sourcedata/\d{6})/")
MAIN_RUN_OUTPUTS = ("derivatives/latest/",)
CHANGED_BY_RUN = (".datalad/config", ".gitmodules")
# generic-stamped-capsule adds the image's key to the capsule's provenance once it has the image.
CAPSULE_CHANGED_BY_RUN = ("dataset_description.json",)
# These logs hold progress output and samples taken while the run goes. Their expected copies show
# one run, and only their presence is checked. Each step of the run has its own directory of logs.
_SHOWCASE_LOG_RE = re.compile(r"logs/(?:[^/]+/duct_(?:stdout|stderr|usage\.jsonl)|run\.log|source-\d{6}\.log)")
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
_DUCT_INFO_RE = re.compile(r"logs/[^/]+/duct_info\.json")
_RUN_RECORD_FIELDS = ("started_at", "finished_at", "host", "image", "steps.*.started_at", "steps.*.finished_at")
VARIES = "<varies>"

_DATASET_ID_RE = re.compile(
    r"((?:^|\s)(?:datalad-)?id = )[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.MULTILINE,
)
# Where the run's files are, in the results and logs, which a version bump would otherwise rename.
_CAPSULE_PATH_RE = re.compile(r'"[^"\s]*?/(sourcedata/(?=\d{6}[/"]))')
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
        dandiset_id=world.dandiset_id,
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
    fields: tuple[str, ...] = ()
    if _DUCT_INFO_RE.fullmatch(path):
        fields = _DUCT_INFO_FIELDS
    elif path == "logs/run.json":
        fields = _RUN_RECORD_FIELDS
    for field in fields:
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
    path = _branch_path(relative)
    if relative.parts[0] == "main":
        return path.startswith(MAIN_RUN_OUTPUTS)
    return _CAPSULE_RUN_OUTPUT_RE.match(path) is not None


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
        if not _SHOWCASE_LOG_RE.fullmatch(_branch_path(path)) and not (claimed and _is_changed_by_run(path))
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


@pytest.fixture(params=EXAMPLES, ids=lambda example: example.expected_repository.name)
def example(request: pytest.FixtureRequest) -> ExampleDandiset:
    """
    Take each example in turn.

    Returns
    -------
    ExampleDandiset
        The example.

    """
    chosen: ExampleDandiset = request.param
    return chosen


@pytest.fixture
def example_world(example: ExampleDandiset, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """
    Stand in for github.com for the example.

    Returns
    -------
    World
        The stand-ins (see ``build_example_world``).

    """
    return build_example_world(example=example, tmp_path=tmp_path, monkeypatch=monkeypatch)


def _capsule_code(example: ExampleDandiset, /) -> list[str]:
    (branch,) = (branch for branch in example.expected_repository.iterdir() if branch.name != "main")
    return sorted(path.name for path in (branch / "code").iterdir() if not path.name.startswith("submitted_"))


@pytest.mark.ai_generated
def test_a_capsule_holds_only_the_code_of_its_own_operation() -> None:
    parameters = "pipeline-dandi+validate_desc-default_parameters.json"
    plain, with_steps = EXAMPLES

    # What validates a Dandiset is in the image, and in this package. A capsule holds its run,
    # the two commands of run.sh, and what they read.
    assert _capsule_code(plain) == ["capsule.toml", "envs", parameters, "run.sh"]
    assert not plain.code_directory.exists()
    # A Dandiset's own steps are on its main, and each capsule holds what they run.
    assert _capsule_code(with_steps) == ["capsule.toml", "count_issues_by_file.py", "envs", parameters, "run.sh"]
    # The Dandiset is all that differs between the runs of two capsules.
    (plain_branch,) = (branch for branch in plain.expected_repository.iterdir() if branch.name != "main")
    (steps_branch,) = (branch for branch in with_steps.expected_repository.iterdir() if branch.name != "main")
    plain_run = (plain_branch / "code" / "run.sh").read_text()
    assert plain_run.splitlines()[-2:] == [
        "generic-stamped-capsule dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006",
        "generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000006",
    ]
    assert (steps_branch / "code" / "run.sh").read_text() == plain_run.replace("000006", "000027")
    assert sorted(path.name for path in (with_steps.expected_repository / "main" / "code").iterdir()) == [
        "count_issues_by_file.py",
        "steps.toml",
    ]
    (branch,) = (branch for branch in with_steps.expected_repository.iterdir() if branch.name != "main")
    assert (branch / "derivatives" / "issues_by_file.tsv").read_text().splitlines()[0].split("\t") == [
        "path",
        "critical",
        "error",
        "warning",
        "hint",
    ]


@pytest.mark.ai_generated
def test_expected_repository_is_a_valid_bids_dataset(example: ExampleDandiset, tmp_path: pathlib.Path) -> None:
    clone = tmp_path / example.dandiset_id
    submodules = check_out(expected=example.expected_repository, destination=clone)
    (tag,) = (branch.name for branch in example.expected_repository.iterdir() if branch.name != "main")
    capsule = f"derivatives/capsules/pipeline-dandi+validate_tag-{tag}"
    assert submodules == [capsule, f"derivatives/latest/pipeline-dandi+validate_tag-{tag}"]

    # main, and its capsule on its own, since main's derivatives/ holds it a level too deep for the
    # validator to find it.
    assert validate_bids(clone) == []
    assert validate_bids(clone / capsule) == []


@pytest.mark.ai_generated
def test_claimed_capsule_matches_expected_repository(
    example: ExampleDandiset,
    example_world: World,
    tmp_path: pathlib.Path,
) -> None:
    exit_code = run_job(
        path=example_world.runner,
        dandiset_id=example.dandiset_id,
        push_to="origin",
        manifest_directory=example_world.manifest_directory,
        # The same job as the one that runs below, which its specification records.
        time_limit_minutes=60,
        claim_only=True,
        now=NOW,
    )
    assert exit_code == 0

    actual = tmp_path / "actual"
    _materialize_branches(world=example_world, names=labels(example_world), destination=actual)
    assert_matches_expected(actual=actual, expected=example.expected_repository, claimed=True)


@pytest.mark.ai_generated
@pytest.mark.container
def test_validated_capsule_matches_expected_repository(
    example: ExampleDandiset,
    example_world: World,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    image_cache = require_image()
    world = example_world

    def validate() -> int:
        return run_job(
            path=world.runner,
            dandiset_id=example.dandiset_id,
            push_to="origin",
            time_limit_minutes=60,
            manifest_directory=world.manifest_directory,
            dandiset_yaml_url=example.dandiset_yaml_url,
            now=NOW,
        )

    assert validate() == 0

    names = {**labels(world), image_cache: "<image cache>", sys.prefix: "<python>"}
    actual = tmp_path / "actual"
    _materialize_branches(world=world, names=names, destination=actual)
    if os.environ.get(ACTUAL_OUTPUT_VARIABLE):
        destination = pathlib.Path(os.environ[ACTUAL_OUTPUT_VARIABLE]) / example.expected_repository.name
        shutil.copytree(actual, destination, dirs_exist_ok=True)
    assert_matches_expected(actual=actual, expected=example.expected_repository)
    # The world pins the version of dandi-validations, which names the capsule's branch.
    assert "[DATALAD RUNCMD]" in git("log", "--format=%s", load_pipeline().capsule_tag, cwd=world.repository)
    # The run registered each file it minted in the clone's one git-annex, whose branch records
    # where each file downloads from for every clone.
    recorded = git("log", "--patch", "git-annex", cwd=world.repository)
    manifest = json.loads((example.manifest_directory / "assets.jsonld").read_text())
    blobs = [url for asset in manifest for url in asset["contentUrl"] if "/blobs/" in url]
    assert len(blobs) == len(manifest)
    assert [url for url in [*blobs, example.dandiset_yaml_url] if url not in recorded] == []
    # The run downloaded only the dandiset.yaml, which is the example's frozen copy.
    pipeline = load_pipeline()
    capsule = world.runner / "derivatives" / "capsules" / f"pipeline-{pipeline.name}_tag-{pipeline.capsule_tag}"
    dataset = capsule / "sourcedata" / example.dandiset_id
    assert (dataset / "dandiset.yaml").read_bytes() == (example.manifest_directory / "dandiset.yaml").read_bytes()
    assert [path for path in dataset.rglob("*.nwb") if path.exists()] == []

    # A second run finds the successful capsule and does nothing.
    with caplog.at_level(logging.INFO):
        assert validate() == 0
    assert "already validated these inputs" in caplog.text


@pytest.mark.ai_generated
@pytest.mark.container
def test_a_capsule_is_run_again_from_a_clone_by_its_script(world: World, tmp_path: pathlib.Path) -> None:
    require_image()
    exit_code = run_job(
        path=world.runner,
        dandiset_id=world.dandiset_id,
        push_to="origin",
        time_limit_minutes=60,
        manifest_directory=world.manifest_directory,
        now=NOW,
    )
    assert exit_code == 0
    tag = load_pipeline().capsule_tag

    # A clone of the capsule's branch holds neither the image nor any content of the Dandiset.
    clone = tmp_path / "clone"
    git("clone", "--quiet", "--branch", tag, str(world.repository), str(clone), cwd=tmp_path)
    results = clone / "derivatives" / "validation.jsonl"
    # Results name the files they are about by where the capsule is, which shows as <capsule>.
    recorded = _sort_results(normalize(text=results.read_text(), names={}))
    head = git("rev-parse", "HEAD", cwd=clone).strip()

    # Its whole run is its script: the Dandiset's folder is minted already, and is validated again.
    again = subprocess.run(
        ["bash", "code/run.sh"],
        cwd=clone,
        capture_output=True,
        text=True,
        check=False,
        env=generic_stamped_capsule.tool_environment(),
    )

    assert again.returncode == 0, again.stdout + again.stderr
    assert "Nothing to do" in again.stderr
    subjects = git("log", "--format=%s", f"{head}..HEAD", cwd=clone).splitlines()
    assert [subject.startswith("[DATALAD RUNCMD] dandi+validate: ") for subject in subjects] == [True, True]
    # The same results, wherever the capsule is.
    assert _sort_results(normalize(text=results.read_text(), names={})) == recorded
    assert json.loads((clone / "logs" / "run.json").read_text())["exit_code"] == 0
