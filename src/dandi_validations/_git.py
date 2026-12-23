"""Run git for main's clone, and pull and push main."""

import collections.abc
import functools
import logging
import pathlib
import subprocess
import time

__all__ = [
    "pull",
    "push",
    "repository_root",
    "run",
]

_log = logging.getLogger(__name__)


def run(
    *,
    command: list[str],
    cwd: pathlib.Path,
    check: bool = True,
) -> subprocess.CompletedProcess:
    """
    Run a command and capture its output.

    Parameters
    ----------
    command : list[str]
        The command and its arguments.
    cwd : pathlib.Path
        The directory to run it in.
    check : bool, default=True
        Whether to raise when the command fails.

    Returns
    -------
    subprocess.CompletedProcess
        The finished command, with its output as text.

    Raises
    ------
    RuntimeError
        If ``check`` is set and the command exits with a non-zero code.

    """
    _log.debug("Running %s in %s", command, cwd)
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        message = (
            f"Command {command} failed in {cwd} with exit code {result.returncode}.\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        raise RuntimeError(message)
    return result


def repository_root(path: pathlib.Path, /) -> pathlib.Path:
    """
    Find the root of the git repository that contains a path.

    Parameters
    ----------
    path : pathlib.Path
        A path inside the repository.

    Returns
    -------
    pathlib.Path
        The repository's top-level directory.

    """
    return pathlib.Path(run(command=["git", "rev-parse", "--show-toplevel"], cwd=path).stdout.strip())


def pull(*, root: pathlib.Path, remote: str = "origin", branch: str) -> None:
    """
    Rebase HEAD onto a remote branch, which fast-forwards a clone that is only behind it.

    Parameters
    ----------
    root : pathlib.Path
        The root of the clone.
    remote : str, default="origin"
        The remote to fetch from.
    branch : str
        The branch to rebase onto.

    """
    run(command=["git", "fetch", "--quiet", remote, branch], cwd=root)
    run(command=["git", "rebase", "--quiet", "FETCH_HEAD"], cwd=root)


def _push(
    *,
    root: pathlib.Path,
    remote: str,
    refspec: str,
    attempts: int,
    integrate: collections.abc.Callable[[], None],
) -> None:
    for attempt in range(1, attempts + 1):
        result = run(command=["git", "push", remote, refspec], cwd=root, check=False)
        if result.returncode == 0:
            return
        _log.warning("Push attempt %d failed:\n%s", attempt, result.stderr)
        if attempt == attempts:
            message = f"Could not push to {remote} after {attempts} attempts:\n{result.stderr}"
            raise RuntimeError(message)
        time.sleep(2**attempt)
        integrate()


def push(*, root: pathlib.Path, remote: str = "origin", branch: str, attempts: int = 4) -> None:
    """
    Push HEAD to a branch, rebasing onto concurrent pushes.

    Template updates from the central repository may land on main while a job runs. A rejected
    push is therefore retried after integrating the remote's changes.

    Parameters
    ----------
    root : pathlib.Path
        The root of the clone.
    remote : str, default="origin"
        The remote to push to.
    branch : str
        The branch to push to.
    attempts : int, default=4
        How many times to try.

    Raises
    ------
    RuntimeError
        If every attempt is rejected.

    """
    _push(
        root=root,
        remote=remote,
        refspec=f"HEAD:refs/heads/{branch}",
        attempts=attempts,
        integrate=functools.partial(pull, root=root, remote=remote, branch=branch),
    )
