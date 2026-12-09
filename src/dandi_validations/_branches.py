"""
Work on capsule branches as worktrees of main's clone, and keep main's submodules for them.

Each capsule is a DataLad dataset on its own branch of the Dandiset repository, named by its tag.
That is its image's tag (the validator version code), then ``-v`` and the version of
dandi-validations that formed it, e.g. ``d0.82.0-s0.14.0-n0.7.2-p4.2.0-h6.2.0-b3.0.2-v0.2.0``.
The branch holds ``code/``, ``logs/`` and ``derivatives/`` at its root. It also holds the
registration of its image (``envs/dandi-validation/image``), ``sourcedata/`` (the Dandiset's S3
manifest and the dataset each run mints from it), and the ``datalad containers-run`` record of
every run. Branches are never merged. Each is created when its image and version of
dandi-validations first validate the Dandiset, and later runs add commits to it, so earlier pins
remain valid.

On a runner, every capsule branch is a ``git worktree`` of the one clone of the repository,
checked out at the path of its submodule in main. They all share that clone's objects and its
git-annex. The annex is initialized as private, so nothing about the ephemeral clone is recorded.
The repository's git-annex branch records only where content can be downloaded: each capsule's
image, each version of the Dandiset's manifest, and each of its files, which the run registers in
that same git-annex as it mints the dataset. ``datalad get`` and ``datalad rerun`` then work in
any clone. The capsules of a Dandiset share most of its files, and each file's URL is recorded
once for all of them.

``main`` holds one git submodule ``capsules/pipeline-dandi+validate_tag-<tag>`` per capsule branch.
Each points at the same repository and branch, pinned to the branch's latest commit. A branch that
is deleted loses its submodule. A capsule's path never changes. ``main`` also holds ``latest``, a
symbolic link to the newest capsule that completed a validation, which only a successful run moves.
"""

import logging
import pathlib
import re
import urllib.request
import uuid

from ._capsule import CAPSULE_NAME_RE, CAPSULES_DIRECTORY, DANDISET_YAML, LATEST, SOURCEDATA, Capsule, capsule_name
from ._git import run
from ._version_code import is_capsule_tag

_log = logging.getLogger(__name__)

# Only the image and the Dandiset are annexed, so everything else in a capsule can be read on GitHub.
CAPSULE_GITATTRIBUTES = (
    "* annex.backend=SHA256E\n"
    "* annex.largefiles=nothing\n"
    "# The image is annexed: only its key is recorded; its content is published on GHCR.\n"
    "envs/** annex.largefiles=anything\n"
    "# The Dandiset's manifest and files are annexed: only their keys are recorded; their content is on S3.\n"
    f"{SOURCEDATA}/** annex.largefiles=anything\n"
    f"{SOURCEDATA}/**/{DANDISET_YAML} annex.largefiles=nothing\n"
    "# The summary only counts what validation.jsonl holds, so GitHub collapses it in diffs.\n"
    "derivatives/validation_summary.txt linguist-generated=true\n"
)
CAPSULE_GITIGNORE = "intermediate/\n"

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
    files = {**datalad_dataset_files(), ".gitattributes": CAPSULE_GITATTRIBUTES, ".gitignore": CAPSULE_GITIGNORE}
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
    if run(command=["git", "diff", "--cached", "--quiet"], cwd=capsule.path, check=False).returncode == 0:
        return False
    run(command=["git", "commit", "--quiet", "-m", message], cwd=capsule.path)
    return True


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


def _registered_submodules(main_root: pathlib.Path, /) -> dict[str, dict[str, str]]:
    result = run(
        command=["git", "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.(path|branch)$"],
        cwd=main_root,
        check=False,
    )
    submodules: dict[str, dict[str, str]] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        name, _, setting = key.removeprefix("submodule.").rpartition(".")
        submodules.setdefault(name, {})[setting] = value
    return submodules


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
    name = capsule.name
    for key, value in (("path", capsule.submodule_path), ("url", url), ("branch", capsule.tag)):
        run(command=["git", "config", "-f", ".gitmodules", f"submodule.{name}.{key}", value], cwd=main_root)
    dataset_id = run(
        command=["git", "config", "-f", ".datalad/config", "--get", "datalad.dataset.id"],
        cwd=capsule.path,
        check=False,
    ).stdout.strip()
    if dataset_id:
        run(command=["git", "config", "-f", ".gitmodules", f"submodule.{name}.datalad-id", dataset_id], cwd=main_root)
    run(
        command=["git", "update-index", "--add", "--cacheinfo", f"160000,{commit},{capsule.submodule_path}"],
        cwd=main_root,
    )
    run(command=["git", "add", ".gitmodules"], cwd=main_root)


def relocate_submodules(main_root: pathlib.Path, /) -> list[str]:
    """
    Move main's capsule submodules from its root into ``capsules/``, where they now belong.

    Repositories formed before ``capsules/`` held each capsule's submodule at their root. Each keeps
    its name, branch and pinned commit.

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
    for name, settings in _registered_submodules(main_root).items():
        old_path = settings.get("path")
        if old_path is None or "/" in old_path or not CAPSULE_NAME_RE.fullmatch(old_path):
            continue
        new_path = f"{CAPSULES_DIRECTORY}/{old_path}"
        staged = run(command=["git", "ls-files", "--stage", "--", old_path], cwd=main_root).stdout.split()
        run(command=["git", "config", "-f", ".gitmodules", f"submodule.{name}.path", new_path], cwd=main_root)
        if staged[:1] == ["160000"]:
            run(command=["git", "update-index", "--force-remove", old_path], cwd=main_root)
            run(
                command=["git", "update-index", "--add", "--cacheinfo", f"160000,{staged[1]},{new_path}"],
                cwd=main_root,
            )
        # git leaves an empty directory where a submodule is not checked out.
        old_directory = main_root / old_path
        if old_directory.is_dir() and not any(old_directory.iterdir()):
            old_directory.rmdir()
        moved.append(name)
    if moved:
        run(command=["git", "add", ".gitmodules"], cwd=main_root)
    return moved


def _codebase_release(tag: str, /) -> tuple[int, ...]:
    return tuple(int(part) for part in tag.rpartition("-v")[2].split("."))


def _latest_target(main_root: pathlib.Path, /) -> str | None:
    link = main_root / LATEST
    return link.readlink().as_posix() if link.is_symlink() else None


def point_latest(*, main_root: pathlib.Path, capsule: Capsule) -> bool:
    """
    Point main's ``latest`` at a capsule that completed a validation, unless it points at a newer one.

    Capsules are ordered by the version of dandi-validations that formed them, which every new
    image also bumps. So a newer version's pending or failed capsule never hides the results of an
    older one, and an older version's run never takes ``latest`` back.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule, whose latest run succeeded.

    Returns
    -------
    bool
        Whether ``latest`` changed.

    """
    target = _latest_target(main_root)
    if target == capsule.submodule_path:
        return False
    match = CAPSULE_NAME_RE.fullmatch(pathlib.PurePosixPath(target).name) if target else None
    if match and is_capsule_tag(match["tag"]) and _codebase_release(match["tag"]) > _codebase_release(capsule.tag):
        return False
    link = main_root / LATEST
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(capsule.submodule_path)
    run(command=["git", "add", "--", LATEST], cwd=main_root)
    return True


def prune_submodules(*, main_root: pathlib.Path, branches: set[str], pipeline: str) -> list[str]:
    """
    Remove main's submodules whose branch no longer exists, and ``latest`` if it pointed at one.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    branches : set[str]
        The capsule branches that exist.
    pipeline : str
        The pipeline whose capsules to prune.

    Returns
    -------
    list[str]
        The submodules removed.

    """
    removed = []
    removed_paths = set()
    for name, settings in _registered_submodules(main_root).items():
        branch, path = settings.get("branch", ""), settings.get("path", name)
        if branch in branches or not is_capsule_tag(branch) or name != capsule_name(pipeline=pipeline, tag=branch):
            continue
        run(command=["git", "config", "-f", ".gitmodules", "--remove-section", f"submodule.{name}"], cwd=main_root)
        run(command=["git", "update-index", "--force-remove", path], cwd=main_root)
        removed.append(name)
        removed_paths.add(path)
    if removed:
        gitmodules = main_root / ".gitmodules"
        if gitmodules.exists() and not gitmodules.read_text().strip():
            run(command=["git", "rm", "--quiet", "--cached", "--force", ".gitmodules"], cwd=main_root)
            gitmodules.unlink()
        else:
            run(command=["git", "add", ".gitmodules"], cwd=main_root)
    if _latest_target(main_root) in removed_paths:
        run(command=["git", "rm", "--quiet", "--cached", "--", LATEST], cwd=main_root)
        (main_root / LATEST).unlink()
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


def commit_main(*, main_root: pathlib.Path, paths: list[str], message: str) -> bool:
    """
    Commit main's staged submodule changes and the given files.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    paths : list[str]
        Files to commit, relative to the root. Those that do not exist are skipped.
    message : str
        The commit message.

    Returns
    -------
    bool
        Whether a commit was made.

    """
    existing = [path for path in paths if (main_root / path).exists()]
    if existing:
        run(command=["git", "add", "--", *existing], cwd=main_root)
    if run(command=["git", "diff", "--cached", "--quiet"], cwd=main_root, check=False).returncode == 0:
        return False
    run(command=["git", "commit", "--quiet", "-m", message], cwd=main_root)
    return True
