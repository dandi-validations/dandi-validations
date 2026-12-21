"""
How capsule branches and main's submodules behave across jobs, on the example Dandiset.

The example is Dandiset 000006 (see tests/README.md). What the repository holds is
test_expected_output.py's.
"""

import dataclasses
import hashlib
import json
import logging
import pathlib
import shutil
import subprocess

import generic_stamped_capsule
import pytest

from dandi_validations import (
    Capsule,
    IncompleteCollectionError,
    ManifestFile,
    capsule_branches,
    collect_capsules,
    load_pipeline,
    pin_capsule,
    prune_submodules,
    read_provenance,
    register_image_url,
    remote_heads,
    run_job,
    sync_repository,
)

from .conftest import (
    EXAMPLE_DANDISET_ID,
    EXAMPLE_DANDISET_YAML_URL,
    EXAMPLE_MANIFEST_DIRECTORY,
    NOW,
    World,
    git,
    validate_bids,
)

REPOSITORY_URL = f"https://github.com/dandi-validations/{EXAMPLE_DANDISET_ID}"
# The tag of a capsule formed before version 0.6.0, which joined its entries with "-".
LEGACY_TAG = "d0.82.0-s0.14.0-n0.7.2-p4.2.0-h6.2.0-b3.0.2-v0.5.0"


def _claim(*, runner: pathlib.Path, manifest_directory: pathlib.Path | None = EXAMPLE_MANIFEST_DIRECTORY) -> int:
    return run_job(
        path=runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        push_to="origin",
        manifest_directory=manifest_directory,
        claim_only=True,
        now=NOW,
    )


def _capsule(runner: pathlib.Path, /) -> Capsule:
    pipeline = load_pipeline()
    return Capsule(
        repository_root=runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        pipeline_name=pipeline.name,
        tag=pipeline.capsule_tag,
    )


def _clone(*, world: World, name: str) -> pathlib.Path:
    destination = world.runner.parent / name
    git("clone", "--quiet", REPOSITORY_URL, str(destination), cwd=world.runner.parent)
    return destination


def _fresh_clone(*, tmp_path: pathlib.Path, branch: str) -> pathlib.Path:
    """Clone a capsule's branch as a reader does, with a git-annex of its own."""
    # git-annex downloads file:// URLs, which stand in for S3 and the release here, only once allowed.
    git("config", "--global", "annex.security.allowed-url-schemes", "http https ftp file", cwd=tmp_path)
    fresh = tmp_path / "fresh"
    git("clone", "--quiet", "--branch", branch, REPOSITORY_URL, str(fresh), cwd=tmp_path)
    git("annex", "init", "--quiet", "a reader", cwd=fresh)
    return fresh


def _add_image(*, capsule: Capsule, content: bytes) -> pathlib.Path:
    """Register a stand-in image in a capsule, as ``datalad containers-add`` does, and return its path."""
    name = load_pipeline().container_name
    image = capsule.environments_directory.relative_to(capsule.path) / name / "image"
    (capsule.path / image).parent.mkdir(parents=True)
    (capsule.path / image).write_bytes(content)
    git("annex", "add", "--quiet", str(image), cwd=capsule.path)
    git("config", "-f", ".datalad/config", f"datalad.containers.{name}.image", str(image), cwd=capsule.path)
    return image


def _publish(*, directory: pathlib.Path, content: bytes, checksum: bool = True) -> str:
    """Publish a stand-in image as the build workflow's release does, and return its URL."""
    directory.mkdir()
    sif = directory / "image.sif"
    sif.write_bytes(content)
    if checksum:
        (directory / "image.sif.sha256").write_text(hashlib.sha256(content).hexdigest() + "\n")
    return sif.as_uri()


def _record(*, runner: pathlib.Path, capsule: Capsule | None = None) -> None:
    """Record a run on a capsule's branch, as generic-stamped-capsule does, and pin it in main as a job does."""
    capsule = capsule or _capsule(runner)
    generic_stamped_capsule.commit(root=capsule.path, paths=["."], message="Record")
    generic_stamped_capsule.push(root=capsule.path, remote="origin")
    generic_stamped_capsule.push_annex(root=capsule.path, remote="origin")
    pin_capsule(main_root=runner, capsule=capsule, message="Record", push_to="origin", main_branch="main")


def _succeed(*, runner: pathlib.Path, capsule: Capsule) -> None:
    """Record a successful run of a claimed capsule, as a job does after the container exits."""
    capsule.derivatives_directory.mkdir()
    (capsule.derivatives_directory / "validation.jsonl").write_text("")
    _record(runner=runner, capsule=capsule)


def _fail(*, runner: pathlib.Path, capsule: Capsule) -> None:
    """Record a failed run of a claimed capsule, which leaves logs but no results."""
    capsule.logs_directory.mkdir(exist_ok=True)
    (capsule.logs_directory / "run.log").write_text("failed\n")
    _record(runner=runner, capsule=capsule)


def _latest(repository: pathlib.Path, /) -> dict[str, str]:
    """Read the commit each submodule in main's derivatives/latest/ pins, by the submodule's path."""
    pinned = {}
    for entry in git("ls-tree", "main", "derivatives/latest/", cwd=repository).splitlines():
        information, path = entry.split("\t")
        mode, _, commit = information.split(" ")
        assert mode == "160000"
        pinned[path] = commit
    return pinned


def _head(*, world: World, capsule: Capsule) -> str:
    return remote_heads(root=world.runner, remote="origin")[capsule.tag]


def _serve_manifest(*, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ManifestFile, str]:
    """Stand in for the archive's S3 bucket, which serves the version of each file a download names."""
    bucket = tmp_path / "bucket"
    shutil.copytree(EXAMPLE_MANIFEST_DIRECTORY, bucket)
    manifest = ManifestFile(content=(bucket / "assets.jsonld").read_bytes(), url=(bucket / "assets.jsonld").as_uri())
    monkeypatch.setattr("dandi_validations._capsule.fetch_assets_jsonld", lambda **_: manifest)
    return manifest, EXAMPLE_DANDISET_YAML_URL


def _changed_manifest(tmp_path: pathlib.Path, /) -> pathlib.Path:
    """Copy the example with the content of one of its files changed."""
    changed_manifest = tmp_path / "changed-manifest"
    shutil.copytree(EXAMPLE_MANIFEST_DIRECTORY, changed_manifest)
    assets = json.loads((changed_manifest / "assets.jsonld").read_text())
    assets[0]["digest"]["dandi:sha2-256"] = "0" * 64
    (changed_manifest / "assets.jsonld").write_text(json.dumps(assets, indent=2) + "\n")
    return changed_manifest


@pytest.mark.ai_generated
def test_capsule_is_a_worktree_of_the_runners_clone(world: World) -> None:
    assert _claim(runner=world.runner) == 0
    capsule = _capsule(world.runner)

    # One object store and one git-annex for main and the capsule. git-annex turns a worktree's
    # .git file into a symbolic link, so that annexed links resolve from it.
    dot_git = capsule.path / ".git"
    assert dot_git.is_file() or dot_git.is_symlink()
    assert str(capsule.path) in git("worktree", "list", cwd=world.runner)
    assert git("config", "--get", "annex.private", cwd=capsule.path).strip() == "true"
    # sourcedata/ holds what the dataset to validate is minted from: the manifest, as downloaded,
    # and the URL of the Dandiset's dandiset.yaml, which the manifest does not list. The run mints
    # the dataset beside them. The example's manifest is a frozen copy, which no URL serves, so it
    # is kept in git, and the git-annex branch records nothing and is not pushed.
    assert capsule.manifest_path.read_bytes() == (EXAMPLE_MANIFEST_DIRECTORY / "assets.jsonld").read_bytes()
    assert not capsule.manifest_path.is_symlink()
    files_manifest = capsule.sourcedata_directory / f"{EXAMPLE_DANDISET_ID}.files.jsonl"
    assert sorted(capsule.sourcedata_directory.iterdir()) == [capsule.manifest_path, files_manifest]
    assert json.loads(files_manifest.read_text()) == {"path": "dandiset.yaml", "url": EXAMPLE_DANDISET_YAML_URL}
    assert set(remote_heads(root=world.runner, remote="origin")) == {"main", capsule.tag}


@pytest.mark.ai_generated
def test_another_runner_gets_the_capsule_back(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)

    other = _clone(world=world, name="other-runner")
    other_capsule = _capsule(other)
    assert generic_stamped_capsule.checkout_branch(path=other_capsule.path, branch=other_capsule.tag, remote="origin")
    assert generic_stamped_capsule.capsule_status(other_capsule.path) == "stalled"
    assert read_provenance(other_capsule.path) == read_provenance(capsule.path)

    # git itself can clone the capsules, with their sourcedata/, from main's submodules.
    recursive = tmp_path / "recursive"
    subprocess.run(["git", "clone", "--quiet", "--recurse-submodules", REPOSITORY_URL, str(recursive)], check=True)
    assert (recursive / capsule.submodule_path / "code" / "capsule.toml").exists()
    assert (recursive / capsule.submodule_path / capsule.relative(capsule.manifest_path)).is_file()


@pytest.mark.ai_generated
def test_capsules_share_what_git_annex_records(
    world: World,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve_manifest(tmp_path=tmp_path, monkeypatch=monkeypatch)
    _claim(runner=world.runner, manifest_directory=None)
    first = _capsule(world.runner)
    recorded = git("rev-parse", "git-annex", cwd=world.runner)

    # Another image's capsule, in another worktree of the same clone, annexes the same manifest.
    newer = dataclasses.replace(load_pipeline(), version_code="d0.83.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2")
    monkeypatch.setattr("dandi_validations._capsule.load_pipeline", lambda: newer)
    assert _claim(runner=world.runner, manifest_directory=None) == 0
    second = Capsule(
        repository_root=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        pipeline_name=newer.name,
        tag=newer.capsule_tag,
    )

    assert second.path != first.path
    manifest = first.relative(first.manifest_path)
    assert git("annex", "lookupkey", manifest, cwd=second.path) == git("annex", "lookupkey", manifest, cwd=first.path)
    assert git("rev-parse", "git-annex", cwd=world.runner) == recorded
    assert set(remote_heads(root=world.runner, remote="origin")) == {"main", first.tag, second.tag, "git-annex"}


@pytest.mark.ai_generated
def test_a_fresh_clone_gets_the_manifest_from_the_version_downloaded(
    world: World,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest, dandiset_yaml_url = _serve_manifest(tmp_path=tmp_path, monkeypatch=monkeypatch)

    assert _claim(runner=world.runner, manifest_directory=None) == 0
    capsule = _capsule(world.runner)
    sourcedata = read_provenance(capsule.path)["sourcedata"]
    assert sourcedata["manifest_url"] == manifest.url
    assert sourcedata["dandiset_yaml_url"] == dandiset_yaml_url

    fresh = _fresh_clone(tmp_path=tmp_path, branch=capsule.tag)
    git("annex", "get", "--quiet", sourcedata["manifest"], cwd=fresh)
    assert (fresh / sourcedata["manifest"]).read_bytes() == manifest.content


@pytest.mark.ai_generated
def test_reruns_skip_unchanged_inputs_and_add_to_the_branch(
    world: World,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    first_head = remote_heads(root=world.runner, remote="origin")[capsule.tag]

    _succeed(runner=world.runner, capsule=capsule)

    # Another runner skips the same inputs.
    other = _clone(world=world, name="other-runner")
    with caplog.at_level(logging.INFO):
        assert _claim(runner=other) == 0
    assert "already validated these inputs" in caplog.text

    # Changed content is a new run on the same branch, which keeps the earlier commits, and main
    # is pinned to its new head.
    assert _claim(runner=other, manifest_directory=_changed_manifest(tmp_path)) == 0
    new_head = remote_heads(root=other, remote="origin")[capsule.tag]
    assert new_head != first_head
    assert first_head in git("rev-list", capsule.tag, cwd=world.repository).split()
    assert git("ls-tree", "main", capsule.submodule_path, cwd=world.repository).split()[2] == new_head
    assert git("ls-tree", "-r", "--name-only", capsule.tag, "derivatives", cwd=world.repository) == ""


@pytest.mark.ai_generated
def test_a_runner_behind_main_claims_on_top_of_it(world: World, tmp_path: pathlib.Path) -> None:
    # A rerun checks out the commit its first attempt was dispatched at, from before that attempt
    # added main's submodule.
    rerun = _clone(world=world, name="rerun")
    _claim(runner=world.runner)
    first_main = git("rev-parse", "main", cwd=world.repository).strip()

    assert _claim(runner=rerun, manifest_directory=_changed_manifest(tmp_path)) == 0
    capsule = _capsule(rerun)
    assert git("rev-parse", "main~1", cwd=world.repository).strip() == first_main
    new_head = remote_heads(root=rerun, remote="origin")[capsule.tag]
    assert git("ls-tree", "main", capsule.submodule_path, cwd=world.repository).split()[2] == new_head


@pytest.mark.ai_generated
def test_a_fresh_clone_gets_the_image_from_where_it_is_published(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    image = _add_image(capsule=capsule, content=b"the image")
    url = _publish(directory=tmp_path / "release", content=b"the image")

    assert register_image_url(capsule=capsule, container_name=load_pipeline().container_name, url=url)
    _record(runner=world.runner)
    assert "git-annex" in remote_heads(root=world.runner, remote="origin")
    # Nothing about the runner's own clone reaches the branch.
    runner_uuid = git("config", "--get", "annex.uuid", cwd=world.runner).strip()
    assert runner_uuid not in git("log", "--patch", "git-annex", cwd=world.repository)

    fresh = _fresh_clone(tmp_path=tmp_path, branch=capsule.tag)
    git("annex", "get", "--quiet", str(image), cwd=fresh)
    assert (fresh / image).read_bytes() == b"the image"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("published", "checksum"),
    [(b"another image", True), (b"the image", False)],
    ids=["another image", "no checksum"],
)
def test_an_image_not_known_to_be_the_published_one_is_not_pointed_at_it(
    world: World,
    tmp_path: pathlib.Path,
    published: bytes,
    checksum: bool,
) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    _add_image(capsule=capsule, content=b"the image")
    url = _publish(directory=tmp_path / "release", content=published, checksum=checksum)

    assert not register_image_url(capsule=capsule, container_name=load_pipeline().container_name, url=url)
    _record(runner=world.runner)
    assert "git-annex" not in remote_heads(root=world.runner, remote="origin")


@pytest.mark.ai_generated
def test_runners_merge_what_each_records_in_git_annex(world: World) -> None:
    other = _clone(world=world, name="other-runner")
    _claim(runner=world.runner)
    _claim(runner=other)
    # Each runner started its own git-annex branch, so neither push is a fast-forward of the other.
    urls = {}
    for runner, digit in ((world.runner, "1"), (other, "2")):
        key = f"SHA256E-s1--{digit * 64}"
        urls[runner] = f"https://example.org/{digit}"
        git("annex", "registerurl", key, urls[runner], cwd=runner)

    _record(runner=world.runner)
    _record(runner=other)
    for url in urls.values():
        assert git("grep", "--files-with-matches", url, "git-annex", cwd=world.repository)


@pytest.mark.ai_generated
def test_deleted_branches_lose_their_submodule_and_latest(world: World) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    _succeed(runner=world.runner, capsule=capsule)
    git("push", "--quiet", "origin", f":refs/heads/{capsule.tag}", cwd=world.runner)

    removed = prune_submodules(
        main_root=world.runner,
        branches=capsule_branches(main_root=world.runner, remote="origin"),
        pipeline_name=capsule.pipeline_name,
    )
    assert removed == [capsule.name, f"derivatives/latest/{capsule.name}"]
    assert not (world.runner / ".gitmodules").exists()
    staged = git("diff", "--cached", "--name-only", cwd=world.runner).split()
    assert {".gitmodules", capsule.submodule_path, f"derivatives/latest/{capsule.name}"} <= set(staged)


@pytest.mark.ai_generated
def test_latest_points_at_the_newest_successful_capsule(
    world: World,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _claim(runner=world.runner)
    older = _capsule(world.runner)
    assert _latest(world.repository) == {}

    _succeed(runner=world.runner, capsule=older)
    older_latest = {f"derivatives/latest/{older.name}": _head(world=world, capsule=older)}
    assert _latest(world.repository) == older_latest

    # A newer version's capsule takes derivatives/latest/ only once a run of it succeeds.
    newer_pipeline = dataclasses.replace(load_pipeline(), codebase_version="99.0.0")
    monkeypatch.setattr("dandi_validations._capsule.load_pipeline", lambda: newer_pipeline)
    assert _claim(runner=world.runner) == 0
    newer = dataclasses.replace(older, tag=newer_pipeline.capsule_tag)
    assert _latest(world.repository) == older_latest
    _fail(runner=world.runner, capsule=newer)
    assert _latest(world.repository) == older_latest
    assert _claim(runner=world.runner) == 0
    _succeed(runner=world.runner, capsule=newer)
    newer_latest = {f"derivatives/latest/{newer.name}": _head(world=world, capsule=newer)}
    assert _latest(world.repository) == newer_latest

    # An older version's run never takes it back.
    _record(runner=world.runner, capsule=older)
    assert _latest(world.repository) == newer_latest

    # Its submodule is named by its path and follows the capsule's branch, and the older one's is gone.
    gitmodules = git("show", "main:.gitmodules", cwd=world.repository)
    latest = f"derivatives/latest/{newer.name}"
    section = f'[submodule "{latest}"]\n\tpath = {latest}\n\turl = {REPOSITORY_URL}\n'
    assert section + f"\tbranch = {newer.tag}\n" in gitmodules
    assert f"derivatives/latest/{older.name}" not in gitmodules

    # A reader gets the latest results from derivatives/latest/ alone, without cloning the capsules beside it.
    reader = tmp_path / "reader"
    git("clone", "--quiet", REPOSITORY_URL, str(reader), cwd=tmp_path)
    git("submodule", "update", "--quiet", "--init", "derivatives/latest", cwd=reader)
    assert [path.name for path in (reader / "derivatives" / "latest").iterdir()] == [newer.name]
    assert (reader / latest / "derivatives" / "validation.jsonl").is_file()
    assert list((reader / newer.submodule_path).iterdir()) == []


@pytest.mark.ai_generated
def test_latest_stays_at_the_run_that_succeeded(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    _succeed(runner=world.runner, capsule=capsule)
    succeeded = {f"derivatives/latest/{capsule.name}": _head(world=world, capsule=capsule)}

    # The capsule's next run replaces its contents, and its own submodule follows it at once.
    changed_manifest = _changed_manifest(tmp_path)
    assert _claim(runner=world.runner, manifest_directory=changed_manifest) == 0
    claimed = _head(world=world, capsule=capsule)
    assert git("ls-tree", "main", capsule.submodule_path, cwd=world.repository).split()[2] == claimed
    assert _latest(world.repository) == succeeded
    _fail(runner=world.runner, capsule=capsule)
    assert _latest(world.repository) == succeeded

    assert _claim(runner=world.runner, manifest_directory=changed_manifest) == 0
    _succeed(runner=world.runner, capsule=capsule)
    assert _latest(world.repository) == {f"derivatives/latest/{capsule.name}": _head(world=world, capsule=capsule)}
    assert _latest(world.repository) != succeeded


def _hold_capsules_in(*, world: World, capsules: list[Capsule], directory: str) -> None:
    """Lay main out as repositories formed before derivatives/ were, with each capsule's submodule elsewhere."""
    commit = remote_heads(root=world.runner, remote="origin")[capsules[0].tag]
    git("update-index", "--force-remove", capsules[0].submodule_path, cwd=world.runner)
    for legacy in capsules:
        path = f"{directory}/{legacy.name}" if directory else legacy.name
        for key, value in (("path", path), ("url", REPOSITORY_URL), ("branch", legacy.tag)):
            git("config", "-f", ".gitmodules", f"submodule.{legacy.name}.{key}", value, cwd=world.runner)
        git("update-index", "--add", "--cacheinfo", f"160000,{commit},{path}", cwd=world.runner)
    git("add", ".gitmodules", cwd=world.runner)


def _hold_latest_in_a_directory(*, world: World, capsule: Capsule) -> None:
    """Lay main out as repositories formed before derivatives/latest/ were, with latest/ at main's root."""
    current, legacy = f"submodule.derivatives/latest/{capsule.name}", f"submodule.latest/{capsule.name}"
    commit = git("ls-files", "--stage", "--", f"derivatives/latest/{capsule.name}", cwd=world.runner).split()[1]
    git("config", "-f", ".gitmodules", "--rename-section", current, legacy, cwd=world.runner)
    git("config", "-f", ".gitmodules", f"{legacy}.path", f"latest/{capsule.name}", cwd=world.runner)
    git("update-index", "--force-remove", f"derivatives/latest/{capsule.name}", cwd=world.runner)
    git("update-index", "--add", "--cacheinfo", f"160000,{commit},latest/{capsule.name}", cwd=world.runner)
    git("add", ".gitmodules", cwd=world.runner)


def _hold_latest_as_a_symbolic_link(*, world: World, capsule: Capsule, directory: str) -> None:
    """Lay main out as the first repositories with a latest were, with a symbolic link to the capsule's path."""
    current = f"derivatives/latest/{capsule.name}"
    git("config", "-f", ".gitmodules", "--remove-section", f"submodule.{current}", cwd=world.runner)
    git("update-index", "--force-remove", current, cwd=world.runner)
    (world.runner / "latest").symlink_to(f"{directory}/{capsule.name}")
    git("add", ".gitmodules", "latest", cwd=world.runner)


@pytest.mark.ai_generated
@pytest.mark.parametrize("latest", ["directory", "symbolic link"])
def test_capsules_and_latest_at_mains_root_move_into_derivatives(
    world: World,
    tmp_path: pathlib.Path,
    latest: str,
) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    older = dataclasses.replace(capsule, tag=LEGACY_TAG)
    git("push", "--quiet", "origin", f"{capsule.tag}:refs/heads/{older.tag}", cwd=world.runner)
    _succeed(runner=world.runner, capsule=capsule)
    pinned = _latest(world.repository)

    # Lay main out as repositories formed before version 0.8.0 were, with capsules/ and latest at its root.
    _hold_capsules_in(world=world, capsules=[capsule, older], directory="capsules")
    if latest == "directory":
        _hold_latest_in_a_directory(world=world, capsule=capsule)
    else:
        _hold_latest_as_a_symbolic_link(world=world, capsule=capsule, directory="capsules")
    git("commit", "--quiet", "-m", "Hold the capsules in capsules/ and latest at main's root", cwd=world.runner)
    git("push", "--quiet", "origin", "main", cwd=world.runner)
    legacy_tree = set(git("ls-tree", "-r", "--name-only", "main", cwd=world.repository).split())
    assert {f"capsules/{capsule.name}", f"capsules/{older.name}"} <= legacy_tree
    assert _latest(world.repository) == {}

    # Until they move, collect still reads them through main's submodules, and latest is not another capsule.
    collect_capsules(dandiset_ids=[EXAMPLE_DANDISET_ID], output_directory=tmp_path / "records")
    assert len((tmp_path / "records" / "capsules.tsv").read_text().splitlines()) == 3

    # The next job moves them, whether or not its own run succeeds.
    other = _clone(world=world, name="other-runner")
    assert _claim(runner=other, manifest_directory=_changed_manifest(tmp_path)) == 0
    tree = set(git("ls-tree", "-r", "--name-only", "main", cwd=world.repository).split())
    assert {capsule.submodule_path, older.submodule_path} <= tree
    assert [path for path in tree if path.startswith(("capsules", "latest"))] == []
    assert _latest(world.repository) == pinned
    gitmodules = git("show", "main:.gitmodules", cwd=world.repository)
    assert f'[submodule "{older.name}"]' in gitmodules
    assert f"path = {older.submodule_path}" in gitmodules
    assert f'[submodule "derivatives/latest/{capsule.name}"]' in gitmodules
    assert "path = capsules/" not in gitmodules
    assert "path = latest/" not in gitmodules
    # Nothing is left behind in the clone, which git could then no longer rebase.
    assert git("status", "--porcelain", "--untracked-files=no", cwd=other) == ""
    assert not (other / "capsules").exists()
    assert not (other / "latest").exists()


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "directory",
    [
        pytest.param("", id="the first repositories, at main's root"),
        pytest.param("derivatives", id="versions 0.8.0 to 0.9.2, directly in derivatives/"),
    ],
)
def test_submodules_of_earlier_layouts_move_into_derivatives_capsules(
    world: World,
    tmp_path: pathlib.Path,
    directory: str,
) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    older = dataclasses.replace(capsule, tag=LEGACY_TAG)
    git("push", "--quiet", "origin", f"{capsule.tag}:refs/heads/{older.tag}", cwd=world.runner)
    _succeed(runner=world.runner, capsule=capsule)
    pinned = _latest(world.repository)

    _hold_capsules_in(world=world, capsules=[capsule, older], directory=directory)
    git("commit", "--quiet", "-m", "Hold the capsules where earlier versions did", cwd=world.runner)
    git("push", "--quiet", "origin", "main", cwd=world.runner)
    old_paths = {f"{directory}/{held.name}" if directory else held.name for held in (capsule, older)}
    assert old_paths <= set(git("ls-tree", "-r", "--name-only", "main", cwd=world.repository).split())

    # Until they move, collect still reads them through main's submodules, and latest is not another capsule.
    collect_capsules(dandiset_ids=[EXAMPLE_DANDISET_ID], output_directory=tmp_path / "records")
    assert len((tmp_path / "records" / "capsules.tsv").read_text().splitlines()) == 3

    other = _clone(world=world, name="other-runner")
    assert _claim(runner=other, manifest_directory=_changed_manifest(tmp_path)) == 0
    tree = set(git("ls-tree", "-r", "--name-only", "main", cwd=world.repository).split())
    assert {capsule.submodule_path, older.submodule_path} <= tree
    assert old_paths.isdisjoint(tree)
    assert _latest(world.repository) == pinned
    gitmodules = git("show", "main:.gitmodules", cwd=world.repository)
    assert f'[submodule "{older.name}"]' in gitmodules
    assert f"path = {older.submodule_path}" in gitmodules
    assert git("status", "--porcelain", "--untracked-files=no", cwd=other) == ""


@pytest.mark.ai_generated
def test_only_branches_named_by_a_capsule_tag_hold_capsules(world: World) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    version_code = load_pipeline().version_code
    for branch in (version_code, f"{version_code}vnext", "feature", LEGACY_TAG):
        git("push", "--quiet", "origin", f"main:refs/heads/{branch}", cwd=world.runner)

    # Capsules formed before version 0.6.0 keep their dashed tags, and still count.
    assert capsule_branches(main_root=world.runner, remote="origin") == {capsule.tag, LEGACY_TAG}


@pytest.mark.ai_generated
def test_collect_reads_capsules_through_mains_submodules(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)

    # 999999 has no repository, so the table holds the others and the collection then says so.
    with pytest.raises(IncompleteCollectionError) as raised:
        collect_capsules(dandiset_ids=[EXAMPLE_DANDISET_ID, "999999"], output_directory=tmp_path / "records")
    (problem,) = raised.value.problems
    assert "/999999 cannot be cloned: " in problem
    written = raised.value.written
    rows = (tmp_path / "records" / "capsules.tsv").read_text().splitlines()
    assert len(rows) == 2
    row = dict(zip(rows[0].split("\t"), rows[1].split("\t"), strict=True))
    assert {key: row[key] for key in ("capsule", "status", "assets")} == {
        "capsule": capsule.name,
        "status": "stalled",
        "assets": "6",
    }
    assert json.loads((tmp_path / "records" / "capsules.json").read_text())["status"]["Levels"]
    assert [path.name for path in written] == ["capsules.tsv", "capsules.json"]

    # The capsule's second submodule, in derivatives/latest/, is not another capsule.
    _succeed(runner=world.runner, capsule=capsule)
    assert _latest(world.repository) != {}
    collect_capsules(dandiset_ids=[EXAMPLE_DANDISET_ID], output_directory=tmp_path / "successful")
    assert len((tmp_path / "successful" / "capsules.tsv").read_text().splitlines()) == 2


@pytest.mark.ai_generated
def test_a_capsule_that_cannot_be_read_does_not_stop_the_collection(
    world: World,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)

    def damaged(path: pathlib.Path, /) -> dict:
        message = f"{path.name}: not valid JSON"
        raise ValueError(message)

    monkeypatch.setattr("dandi_validations._collect.capsule_row", damaged)
    with pytest.raises(IncompleteCollectionError) as raised:
        collect_capsules(dandiset_ids=[EXAMPLE_DANDISET_ID], output_directory=tmp_path / "records")
    assert raised.value.problems == [
        f"{REPOSITORY_URL} ({capsule.tag}) cannot be read: {capsule.name}: not valid JSON",
    ]
    assert len((tmp_path / "records" / "capsules.tsv").read_text().splitlines()) == 1


@pytest.mark.ai_generated
def test_the_repository_and_its_capsules_are_valid_bids_datasets(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    _add_image(capsule=capsule, content=b"the image")
    capsule.logs_directory.mkdir()
    (capsule.logs_directory / "run.json").write_text("{}\n")
    _succeed(runner=world.runner, capsule=capsule)

    # As anyone gets the repository from GitHub, with every capsule and without annexed content.
    reader = tmp_path / "reader"
    subprocess.run(["git", "clone", "--quiet", "--recurse-submodules", REPOSITORY_URL, str(reader)], check=True)
    assert (reader / capsule.submodule_path / "code" / "envs").is_dir()

    # Each capsule is validated on its own, since main's derivatives/ holds them a level too deep
    # for the validator to find them.
    assert validate_bids(reader) == []
    assert validate_bids(reader / capsule.submodule_path) == []


@pytest.mark.ai_generated
def test_template_sync_keeps_mains_submodules(world: World, tmp_path: pathlib.Path) -> None:
    _claim(runner=world.runner)
    capsule = _capsule(world.runner)
    before = git("ls-tree", "main", capsule.submodule_path, cwd=world.repository)

    work = tmp_path / "resync"
    work.mkdir()
    assert sync_repository(
        dandiset_id=EXAMPLE_DANDISET_ID,
        remote_url=REPOSITORY_URL,
        codebase_ref="v2",
        work_directory=work,
    )
    assert "setup@v2" in git("show", "main:.github/workflows/validate.yml", cwd=world.repository)
    assert git("ls-tree", "main", capsule.submodule_path, cwd=world.repository) == before
    assert f"branch = {capsule.tag}" in git("show", "main:.gitmodules", cwd=world.repository)
