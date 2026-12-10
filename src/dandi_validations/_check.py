"""
Check that the submodules of every Dandiset repository's main resolve to their branches.

Capsule branches can be deleted at any time, and a job removes main's submodules for the branches
that no longer exist only when it next records a run. Until then, ``git submodule update --init``
cannot get those capsules. Each repository's main is cloned shallowly, and each submodule it pins
is checked against the branch that ``.gitmodules`` names for it. That branch must exist and hold
the pinned commit.
"""

import concurrent.futures
import logging
import pathlib
import tempfile

from ._branches import registered_submodules, remote_heads
from ._git import run
from ._globals import GITHUB_URL, ORGANIZATION

__all__ = [
    "check_submodules",
]

_log = logging.getLogger(__name__)

_REPOSITORY_URL_TEMPLATE = GITHUB_URL + "/{organization}/{repository}"
# How many repositories are read at once.
_WORKERS = 8


def _one_line(text: str, /) -> str:
    # Each problem is reported on a line of its own.
    return " ".join(text.split())


def _pinned_commits(main: pathlib.Path, /) -> dict[str, str]:
    listing = run(command=["git", "ls-tree", "-r", "-z", "HEAD"], cwd=main, check=False)
    pins = {}
    for entry in listing.stdout.split("\0"):
        metadata, _, path = entry.partition("\t")
        fields = metadata.split()
        if fields[:2] == ["160000", "commit"]:
            pins[path] = fields[2]
    return pins


def _branch_history(*, main: pathlib.Path, url: str, branch: str) -> set[str]:
    # Only commits are fetched, so none of a capsule's files is downloaded.
    run(
        command=["git", "fetch", "--quiet", "--no-tags", "--filter=tree:0", url, f"refs/heads/{branch}"],
        cwd=main,
    )
    return set(run(command=["git", "rev-list", "FETCH_HEAD"], cwd=main).stdout.split())


def _submodule_problem(
    *,
    main: pathlib.Path,
    path: str,
    commit: str,
    settings: dict[str, str],
    heads: dict[str, dict[str, str]],
    histories: dict[tuple[str, str], set[str]],
) -> str | None:
    # heads and histories keep what was read of each repository and branch, so that each is read once.
    url, branch = settings.get("url"), settings.get("branch")
    if not url:
        return f"{path} has no URL in .gitmodules"
    if not branch:
        return f"{path} names no branch in .gitmodules"
    if url not in heads:
        heads[url] = remote_heads(root=main, remote=url)
    if not heads[url]:
        return f"{path} points at {url}, which has no branches or cannot be read"
    tip = heads[url].get(branch)
    if tip is None:
        return f"{path} follows branch {branch}, which {url} no longer has"
    if tip != commit:
        if (url, branch) not in histories:
            histories[url, branch] = _branch_history(main=main, url=url, branch=branch)
        if commit not in histories[url, branch]:
            return f"{path} pins {commit}, which branch {branch} of {url} does not hold"
    return None


def _check_repository(*, dandiset_id: str, work_directory: pathlib.Path, organization: str) -> list[str]:
    """
    Check that every submodule of one Dandiset repository's main resolves to its branch.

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
    list[str]
        What does not resolve, one sentence each.

    """
    url = _REPOSITORY_URL_TEMPLATE.format(organization=organization, repository=dandiset_id)
    main = work_directory / dandiset_id
    clone = ["git", "clone", "--quiet", "--depth", "1", url, str(main)]
    cloned = run(command=clone, cwd=work_directory, check=False)
    if cloned.returncode != 0:
        return [f"{url} cannot be cloned ({_one_line(cloned.stderr)})"]

    registered = {settings["path"]: settings for settings in registered_submodules(main).values() if "path" in settings}
    pins = _pinned_commits(main)
    heads: dict[str, dict[str, str]] = {}
    histories: dict[tuple[str, str], set[str]] = {}
    problems = []
    for path, commit in sorted(pins.items()):
        problem = _submodule_problem(
            main=main,
            path=path,
            commit=commit,
            settings=registered.get(path, {}),
            heads=heads,
            histories=histories,
        )
        if problem is not None:
            problems.append(problem)
    _log.info("%s: %d submodules, %d that do not resolve", dandiset_id, len(pins), len(problems))
    return problems


def _check_repository_safely(*, dandiset_id: str, work_directory: pathlib.Path, organization: str) -> list[str]:
    # One repository that cannot be read must not stop the sweep.
    try:
        return _check_repository(dandiset_id=dandiset_id, work_directory=work_directory, organization=organization)
    except Exception as error:  # noqa: BLE001
        return [f"cannot be checked ({_one_line(str(error))})"]


def check_submodules(*, dandiset_ids: list[str], organization: str = ORGANIZATION) -> dict[str, list[str]]:
    """
    Check that every submodule of each Dandiset repository's main resolves to its branch.

    A submodule resolves when ``.gitmodules`` registers it with a URL and a branch, and that
    branch exists and holds the commit main pins for it. Capsule branches can be deleted at any
    time, while main keeps their submodules until a job next records a run of the Dandiset.

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to check.
    organization : str, default="dandi-validations"
        The organization that holds the repositories.

    Returns
    -------
    dict[str, list[str]]
        What does not resolve in each repository, one sentence each, by Dandiset. A repository
        whose submodules all resolve has none.

    """
    with tempfile.TemporaryDirectory(prefix="dandi-validations-check-") as temporary_directory:
        work_directory = pathlib.Path(temporary_directory)
        with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as executor:
            reports = list(
                executor.map(
                    lambda dandiset_id: _check_repository_safely(
                        dandiset_id=dandiset_id,
                        work_directory=work_directory,
                        organization=organization,
                    ),
                    dandiset_ids,
                ),
            )
    return dict(zip(dandiset_ids, reports, strict=True))
