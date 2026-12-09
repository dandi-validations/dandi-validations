"""
Work on capsule branches as worktrees of main's clone, and keep main's submodules for them.

Each capsule is a DataLad dataset on its own branch of the Dandiset repository, named by its tag.
That is its image's tag (the validator version code), then ``v`` and the version of
dandi-validations that formed it, e.g. ``d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2v0.6.0``.
The branch holds ``code/``, ``logs/`` and ``derivatives/`` at its root. It also holds the
registration of its image (``envs/dandi-validation/image``), with a ``.bidsignore`` that names
``envs/`` for the BIDS validator, ``sourcedata/`` (the Dandiset's S3 manifest and the dataset each
run mints from it), and the ``datalad containers-run`` record of every run. Branches are never
merged. Each is created when its image and version of dandi-validations first validate the
Dandiset, and later runs add commits to it, so earlier pins remain valid.

On a runner, every capsule branch is a ``git worktree`` of the one clone of the repository,
checked out at the path of its submodule in main. They all share that clone's objects and its
git-annex. The annex is initialized as private, so nothing about the ephemeral clone is recorded.
The repository's git-annex branch records only where content can be downloaded: each capsule's
image, each version of the Dandiset's manifest, and each of its files, which the run registers in
that same git-annex as it mints the dataset. ``datalad get`` and ``datalad rerun`` then work in
any clone. The capsules of a Dandiset share most of its files, and each file's URL is recorded
once for all of them.

``main`` holds one git submodule ``derivatives/capsules/pipeline-dandi+validate_tag-<tag>`` per
capsule branch. Each points at the same repository and branch, pinned to the branch's latest
commit. A branch that is deleted loses its submodule. A capsule keeps its path from then on.
``main`` also holds, in ``derivatives/latest/``, a second submodule for the newest capsule that
completed a validation, named as the capsule is, from which GitHub opens the capsule. It is pinned
to the commit of that run, and only a successful run moves it.

Repositories formed before version 0.10.0 hold the capsules' submodules directly in
``derivatives/``, and those formed before version 0.8.0 in ``capsules/`` (the first ones, at main's
root). The next run moves them into ``derivatives/capsules/``. Repositories formed before version
0.8.0 also hold the second submodule in ``latest/`` (the first ones, as a symbolic link), which the
BIDS validator does not know, so the next run moves it into ``derivatives/latest/``.
"""

import logging
import pathlib
import re
import urllib.request
import uuid

from ._capsule import (
    CAPSULE_NAME_RE,
    CAPSULES_DIRECTORY,
    DANDISET_YAML,
    DERIVATIVES,
    ENVIRONMENTS,
    INTERMEDIATE,
    LATEST,
    LEGACY_CAPSULES_DIRECTORIES,
    LEGACY_LATEST,
    SOURCEDATA,
    Capsule,
    capsule_name,
)
from ._git import run
from ._version_code import is_capsule_tag

__all__ = [
    "annex_manifest",
    "capsule_branches",
    "checkout_capsule",
    "commit_capsule",
    "commit_main",
    "create_capsule",
    "datalad_dataset_files",
    "point_latest",
    "prune_submodules",
    "publish_capsule",
    "register_image_url",
    "register_submodule",
    "registered_submodules",
    "relocate_latest",
    "relocate_submodules",
    "remote_heads",
    "remote_url",
]

_log = logging.getLogger(__name__)

# Only the image and the Dandiset are annexed, so everything else in a capsule can be read on GitHub.
_CAPSULE_GITATTRIBUTES = (
    "* annex.backend=SHA256E\n"
    "* annex.largefiles=nothing\n"
    "# The image is annexed: only its key is recorded; its content is published on GHCR.\n"
    f"{ENVIRONMENTS}/** annex.largefiles=anything\n"
    "# The Dandiset's manifest and files are annexed: only their keys are recorded; their content is on S3.\n"
    f"{SOURCEDATA}/** annex.largefiles=anything\n"
    f"{SOURCEDATA}/**/{DANDISET_YAML} annex.largefiles=nothing\n"
    "# The summary only counts what validation.jsonl holds, so GitHub collapses it in diffs.\n"
    f"{DERIVATIVES}/validation_summary.txt linguist-generated=true\n"
)
_CAPSULE_GITIGNORE = f"{INTERMEDIATE}/\n"
_CAPSULE_BIDSIGNORE = f"# The image's registration, which BIDS does not name.\n/{ENVIRONMENTS}\n"

_SHA256_KEY_RE = re.compile(r"SHA256E?-s\d+--(?P<sha256>[0-9a-f]{64})(\..*)?")


def datalad_dataset_files() -> dict[str, str]:
    """
    Write what ``datalad create`` would, for a repository that is not yet a DataLad dataset.

    Returns
    -------
    dict[str, str]
        The content of each file, by path, with a new dataset ID.

    """
    return {
        ".datalad/config": f'[datalad "dataset"]\n\tid = {uuid.uuid4()}\n',
        ".datalad/.gitattributes": (
            "config annex.largefiles=nothing\n"
            "metadata/aggregate* annex.largefiles=nothing\n"
            "metadata/objects/** annex.largefiles=(anything)\n"
        ),
    }


def remote_url(*, root: pathlib.Path, remote: str) -> str | None:
    """
    Read a remote's URL as configured, before any ``insteadOf`` rewriting, without credentials.

    Parameters
    ----------
    root : pathlib.Path
        The root of the clone.
    remote : str
        The remote's name.

    Returns
    -------
    str or None
        The URL, or ``None`` when there is no such remote.

    """
    result = run(command=["git", "config", "--get", f"remote.{remote}.url"], cwd=root, check=False)
    if result.returncode != 0:
        return None
    return re.sub(r"(://)[^/@]+@", r"\1", result.stdout.strip())


def remote_heads(*, root: pathlib.Path, remote: str) -> dict[str, str]:
    """
    List a remote's branches.

    Parameters
    ----------
    root : pathlib.Path
        The root of the clone.
    remote : str
        The remote's name or URL.

    Returns
    -------
    dict[str, str]
        The commit of each branch, by name, or nothing when the remote cannot be read.

    """
    result = run(command=["git", "ls-remote", "--heads", remote], cwd=root, check=False)
    if result.returncode != 0:
        return {}
    heads = {}
    for line in result.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        heads[ref.removeprefix("refs/heads/")] = sha
    return heads


def checkout_capsule(*, main_root: pathlib.Path, capsule: Capsule, remote: str | None) -> bool:
    """
    Check a capsule's branch out at its path as a worktree, if the branch exists.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule.
    remote : str or None
        The remote to fetch the branch from, when it is not local.

    Returns
    -------
    bool
        Whether the capsule is checked out.

    """
    if (capsule.path / ".git").exists():
        return True
    has_branch = run(
        command=["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{capsule.tag}"],
        cwd=main_root,
        check=False,
    )
    if has_branch.returncode != 0:
        if remote is None or capsule.tag not in remote_heads(root=main_root, remote=remote):
            return False
        run(
            command=[
                "git",
                "fetch",
                "--quiet",
                "--no-tags",
                remote,
                f"+refs/heads/{capsule.tag}:refs/heads/{capsule.tag}",
            ],
            cwd=main_root,
        )
    run(command=["git", "worktree", "add", "--quiet", str(capsule.path), capsule.tag], cwd=main_root)
    return True


def create_capsule(*, main_root: pathlib.Path, capsule: Capsule) -> None:
    """
    Start a capsule's branch as a new DataLad dataset, in a worktree of main's clone.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule.

    """
    run(
        command=["git", "worktree", "add", "--quiet", "--orphan", "-b", capsule.tag, str(capsule.path)],
        cwd=main_root,
    )
    files = {
        **datalad_dataset_files(),
        ".gitattributes": _CAPSULE_GITATTRIBUTES,
        ".gitignore": _CAPSULE_GITIGNORE,
        ".bidsignore": _CAPSULE_BIDSIGNORE,
    }
    for relative, content in files.items():
        (capsule.path / relative).parent.mkdir(parents=True, exist_ok=True)
        (capsule.path / relative).write_text(content)
    run(command=["git", "add", "--", *files], cwd=capsule.path)
    run(command=["git", "commit", "--quiet", "-m", f"Start the capsule of {capsule.tag}"], cwd=capsule.path)


def annex_manifest(*, capsule: Capsule, url: str | None) -> None:
    """
    Annex the Dandiset's manifest in a capsule's ``sourcedata/``, with the URL it downloads from.

    The manifest is an input of the run, which mints the dataset it validates from it. A large
    Dandiset's manifest takes tens of megabytes, so it is annexed rather than kept in git. Its URL
    is that of the S3 version it was downloaded from, which stays downloadable after the draft
    changes, and is recorded in the git-annex branch that main and every capsule share.

    Parameters
    ----------
    capsule : Capsule
        The capsule, whose ``sourcedata/`` holds the manifest as written by ``write_capsule``.
    url : str or None
        The URL of the manifest's S3 version, if it was downloaded from S3.

    """
    manifest = capsule.manifest_path.relative_to(capsule.path).as_posix()
    run(command=["git", "annex", "add", "--quiet", "--force-large", "--", manifest], cwd=capsule.path)
    if url is None:
        _log.warning("%s was not downloaded from S3, so no URL is recorded for it.", manifest)
        return
    key = run(command=["git", "annex", "lookupkey", "--", manifest], cwd=capsule.path).stdout.strip()
    run(command=["git", "annex", "registerurl", key, url], cwd=capsule.path)


def _read_url(url: str, /) -> str:
    # file:// URLs are read too, so that a local copy can stand in for a published one.
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310
        return response.read().decode()


def register_image_url(*, capsule: Capsule, container_name: str, url: str) -> bool:
    """
    Record where git-annex can download a capsule's image, if the image published there is the capsule's.

    The published image is identified by the SHA-256 published next to it, at ``<url>.sha256``.
    An image obtained some other way (e.g., built locally) has another key, and is left alone.

    Parameters
    ----------
    capsule : Capsule
        The capsule.
    container_name : str
        The name of the image's registration in the capsule's DataLad configuration.
    url : str
        Where the image is published.

    Returns
    -------
    bool
        Whether the URL was recorded.

    """
    image = run(
        command=["git", "config", "-f", ".datalad/config", "--get", f"datalad.containers.{container_name}.image"],
        cwd=capsule.path,
        check=False,
    ).stdout.strip()
    if not image:
        return False
    key = run(command=["git", "annex", "lookupkey", "--", image], cwd=capsule.path, check=False).stdout.strip()
    match = _SHA256_KEY_RE.fullmatch(key)
    if match is None:
        return False
    try:
        published = _read_url(f"{url}.sha256").split()
    except (OSError, ValueError) as error:
        _log.warning("Could not read the SHA-256 published with %s (%s), so its URL is not recorded.", url, error)
        return False
    if published[:1] != [match["sha256"]]:
        _log.info("The image published at %s is not %s's, so its URL is not recorded.", url, capsule.name)
        return False
    run(command=["git", "annex", "registerurl", key, url], cwd=capsule.path)
    return True


def _commit_staged(*, root: pathlib.Path, message: str) -> bool:
    if run(command=["git", "diff", "--cached", "--quiet"], cwd=root, check=False).returncode == 0:
        return False
    run(command=["git", "commit", "--quiet", "-m", message], cwd=root)
    return True


def commit_capsule(*, capsule: Capsule, paths: list[pathlib.Path], message: str) -> bool:
    """
    Commit paths, and anything staged, on a capsule's branch.

    Parameters
    ----------
    capsule : Capsule
        The capsule.
    paths : list[pathlib.Path]
        The paths to commit. Those that do not exist are skipped.
    message : str
        The commit message.

    Returns
    -------
    bool
        Whether a commit was made.

    """
    existing = [str(path) for path in paths if path.exists()]
    run(command=["git", "add", "--all", "--", *existing], cwd=capsule.path)
    return _commit_staged(root=capsule.path, message=message)


def publish_capsule(*, main_root: pathlib.Path, capsule: Capsule, remote: str) -> str:
    """
    Push a capsule's branch.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule.
    remote : str
        The remote to push to.

    Returns
    -------
    str
        The commit pushed.

    """
    run(
        command=["git", "push", "--quiet", remote, f"refs/heads/{capsule.tag}:refs/heads/{capsule.tag}"],
        cwd=main_root,
    )
    return run(command=["git", "rev-parse", f"refs/heads/{capsule.tag}"], cwd=main_root).stdout.strip()


def registered_submodules(main_root: pathlib.Path, /) -> dict[str, dict[str, str]]:
    """
    Read the submodules that main's ``.gitmodules`` registers.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of a clone of main.

    Returns
    -------
    dict[str, dict[str, str]]
        The settings of each submodule (``path``, ``url``, ``branch``, ``datalad-id``), by its name.

    """
    result = run(
        command=[
            "git",
            "config",
            "-f",
            ".gitmodules",
            "--get-regexp",
            r"^submodule\..*\.(path|url|branch|datalad-id)$",
        ],
        cwd=main_root,
        check=False,
    )
    submodules: dict[str, dict[str, str]] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        name, _, setting = key.removeprefix("submodule.").rpartition(".")
        submodules.setdefault(name, {})[setting] = value
    return submodules


def _capsule_settings(*, capsule: Capsule, path: str, url: str) -> dict[str, str]:
    settings = {"path": path, "url": url, "branch": capsule.tag}
    dataset_id = run(
        command=["git", "config", "-f", ".datalad/config", "--get", "datalad.dataset.id"],
        cwd=capsule.path,
        check=False,
    ).stdout.strip()
    if dataset_id:
        settings["datalad-id"] = dataset_id
    return settings


def _pin_submodule(*, main_root: pathlib.Path, name: str, settings: dict[str, str], commit: str) -> None:
    for key, value in settings.items():
        run(command=["git", "config", "-f", ".gitmodules", f"submodule.{name}.{key}", value], cwd=main_root)
    run(
        command=["git", "update-index", "--add", "--cacheinfo", f"160000,{commit},{settings['path']}"],
        cwd=main_root,
    )
    run(command=["git", "add", ".gitmodules"], cwd=main_root)


def register_submodule(*, main_root: pathlib.Path, capsule: Capsule, url: str, commit: str) -> None:
    """
    Point main's submodule for a capsule at its branch, pinned to a commit.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule.
    url : str
        The URL of the repository that holds the branch.
    commit : str
        The commit to pin.

    """
    settings = _capsule_settings(capsule=capsule, path=capsule.submodule_path, url=url)
    _pin_submodule(main_root=main_root, name=capsule.name, settings=settings, commit=commit)


def _staged_commit(*, main_root: pathlib.Path, path: str) -> str | None:
    staged = run(command=["git", "ls-files", "--stage", "--", path], cwd=main_root).stdout.split()
    return staged[1] if staged[:1] == ["160000"] else None


def _remove_empty_directories(*, main_root: pathlib.Path, path: str) -> None:
    # git leaves an empty directory where a submodule is not checked out.
    directory = main_root / path
    while directory != main_root and directory.is_dir() and not any(directory.iterdir()):
        directory.rmdir()
        directory = directory.parent


def relocate_submodules(main_root: pathlib.Path, /) -> list[str]:
    """
    Move main's capsule submodules into ``derivatives/capsules/``, where they now belong.

    Repositories formed before version 0.10.0 held each capsule's submodule directly in
    ``derivatives/``, those formed before version 0.8.0 in ``capsules/``, and the first ones at
    their root. Each keeps its name, branch and pinned commit.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.

    Returns
    -------
    list[str]
        The submodules moved.

    """
    moved = []
    for name, settings in registered_submodules(main_root).items():
        old_path = settings.get("path", "")
        old_directory, _, capsule = old_path.rpartition("/")
        if old_directory not in LEGACY_CAPSULES_DIRECTORIES or not CAPSULE_NAME_RE.fullmatch(capsule):
            continue
        new_path = f"{CAPSULES_DIRECTORY}/{capsule}"
        commit = _staged_commit(main_root=main_root, path=old_path)
        run(command=["git", "config", "-f", ".gitmodules", f"submodule.{name}.path", new_path], cwd=main_root)
        if commit is not None:
            run(command=["git", "update-index", "--force-remove", old_path], cwd=main_root)
            run(
                command=["git", "update-index", "--add", "--cacheinfo", f"160000,{commit},{new_path}"],
                cwd=main_root,
            )
        _remove_empty_directories(main_root=main_root, path=old_path)
        # git reads a submodule without a directory as deleted, and then refuses to rebase main.
        (main_root / new_path).mkdir(parents=True, exist_ok=True)
        moved.append(name)
    if moved:
        run(command=["git", "add", ".gitmodules"], cwd=main_root)
    return moved


def _codebase_release(tag: str, /) -> tuple[int, ...]:
    return tuple(int(part) for part in tag.rpartition("v")[2].split("."))


def _latest_path(name: str, /) -> str:
    return f"{LATEST}/{name}"


def _latest_submodules(main_root: pathlib.Path, /) -> dict[str, dict[str, str]]:
    prefix = f"{LATEST}/"
    submodules = registered_submodules(main_root)
    return {name: settings for name, settings in submodules.items() if settings.get("path", "").startswith(prefix)}


def _remove_submodule(*, main_root: pathlib.Path, name: str, path: str) -> None:
    run(command=["git", "config", "-f", ".gitmodules", "--remove-section", f"submodule.{name}"], cwd=main_root)
    run(command=["git", "update-index", "--force-remove", path], cwd=main_root)


def _pin_latest(*, main_root: pathlib.Path, settings: dict[str, str], commit: str) -> None:
    _pin_submodule(main_root=main_root, name=settings["path"], settings=settings, commit=commit)
    # git reads a submodule without a directory as deleted, and then refuses to rebase main.
    (main_root / settings["path"]).mkdir(parents=True, exist_ok=True)


def relocate_latest(main_root: pathlib.Path, /) -> bool:
    """
    Move main's ``latest`` into ``derivatives/latest/``, where it now belongs.

    Repositories formed before version 0.8.0 held the second submodule of the newest successful
    capsule in ``latest/``, at main's root, and the first ones held ``latest`` as a symbolic link
    to that capsule's submodule. Either way, the capsule gets its second submodule in
    ``derivatives/latest/``, pinned to the commit main pinned for it there.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.

    Returns
    -------
    bool
        Whether main held a ``latest`` at its root.

    """
    link = main_root / LEGACY_LATEST
    if link.is_symlink():
        name = link.readlink().name
        link.unlink()
        run(command=["git", "update-index", "--force-remove", LEGACY_LATEST], cwd=main_root)
        settings = registered_submodules(main_root).get(name, {})
        commit = _staged_commit(main_root=main_root, path=settings["path"]) if "path" in settings else None
        if commit is not None:
            _pin_latest(main_root=main_root, settings={**settings, "path": _latest_path(name)}, commit=commit)
        return True

    prefix = f"{LEGACY_LATEST}/"
    submodules = registered_submodules(main_root)
    held = {name: settings for name, settings in submodules.items() if settings.get("path", "").startswith(prefix)}
    for name, settings in held.items():
        old_path = settings["path"]
        commit = _staged_commit(main_root=main_root, path=old_path)
        _remove_submodule(main_root=main_root, name=name, path=old_path)
        _remove_empty_directories(main_root=main_root, path=old_path)
        if commit is not None:
            new_path = _latest_path(old_path.removeprefix(prefix))
            _pin_latest(main_root=main_root, settings={**settings, "path": new_path}, commit=commit)
    if held:
        run(command=["git", "add", ".gitmodules"], cwd=main_root)
    return bool(held)


def point_latest(*, main_root: pathlib.Path, capsule: Capsule, url: str, commit: str) -> bool:
    """
    Pin main's ``derivatives/latest/`` to a capsule's run that completed a validation, unless it holds a newer one.

    ``derivatives/latest/`` holds a second submodule for the capsule, named as the capsule is,
    which GitHub links to the capsule as it does those in ``derivatives/capsules/``. Unlike
    theirs, its commit moves only when a run succeeds, so a pending or failed run never hides the
    results before it. Capsules are ordered by the version of dandi-validations that formed them,
    which every new image also bumps, so an older version's run never takes it back.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule, whose latest run succeeded.
    url : str
        The URL of the repository that holds the capsule's branch.
    commit : str
        The commit of that run.

    Returns
    -------
    bool
        Whether ``derivatives/latest/`` holds the commit.

    """
    path = _latest_path(capsule.name)
    held = _latest_submodules(main_root)
    tags = [settings.get("branch", "") for settings in held.values()]
    if any(is_capsule_tag(tag) and _codebase_release(tag) > _codebase_release(capsule.tag) for tag in tags):
        return False
    for name, settings in held.items():
        if settings["path"] != path:
            _remove_submodule(main_root=main_root, name=name, path=settings["path"])
    _pin_latest(main_root=main_root, settings=_capsule_settings(capsule=capsule, path=path, url=url), commit=commit)
    return True


def prune_submodules(*, main_root: pathlib.Path, branches: set[str], pipeline_name: str) -> list[str]:
    """
    Remove main's submodules whose branch no longer exists, that of ``derivatives/latest/`` among them.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    branches : set[str]
        The capsule branches that exist.
    pipeline_name : str
        The name of the pipeline whose capsules to prune.

    Returns
    -------
    list[str]
        The submodules removed.

    """
    removed = []
    for name, settings in registered_submodules(main_root).items():
        branch, path = settings.get("branch", ""), settings.get("path", name)
        capsule = capsule_name(pipeline_name=pipeline_name, capsule_tag=branch)
        if branch in branches or not is_capsule_tag(branch) or name not in (capsule, _latest_path(capsule)):
            continue
        _remove_submodule(main_root=main_root, name=name, path=path)
        removed.append(name)
    if removed:
        gitmodules = main_root / ".gitmodules"
        if gitmodules.exists() and not gitmodules.read_text().strip():
            run(command=["git", "rm", "--quiet", "--cached", "--force", ".gitmodules"], cwd=main_root)
            gitmodules.unlink()
        else:
            run(command=["git", "add", ".gitmodules"], cwd=main_root)
    return removed


def capsule_branches(*, main_root: pathlib.Path, remote: str) -> set[str]:
    """
    List the remote's branches that hold capsules, which are those named by a capsule's tag.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    remote : str
        The remote's name or URL.

    Returns
    -------
    set[str]
        The capsule branches.

    """
    return {branch for branch in remote_heads(root=main_root, remote=remote) if is_capsule_tag(branch)}


def commit_main(*, main_root: pathlib.Path, message: str) -> bool:
    """
    Commit main's staged submodule changes.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    message : str
        The commit message.

    Returns
    -------
    bool
        Whether a commit was made.

    """
    return _commit_staged(root=main_root, message=message)
