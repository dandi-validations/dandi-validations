"""Run one validation job in a Dandiset repository, by forming, executing, recording and pushing its capsule."""

import contextlib
import datetime
import json
import logging
import os
import pathlib
import platform
import subprocess
import sys

from ._branches import (
    annex_manifest,
    capsule_branches,
    checkout_capsule,
    commit_capsule,
    commit_main,
    create_capsule,
    point_latest,
    prune_submodules,
    publish_capsule,
    register_image_url,
    register_submodule,
    relocate_latest,
    relocate_submodules,
    remote_heads,
    remote_url,
)
from ._capsule import (
    RUN_RECORD,
    Capsule,
    capsule_status,
    github_run_url,
    is_up_to_date,
    plan_capsule,
    up_to_date_reason,
    write_capsule,
)
from ._git import ensure_annex, pull, push, push_annex, repository_root, run
from ._globals import DEFAULT_BRANCH, DEFAULT_DANDISET_VERSION, DEFAULT_PARAMS_KEY
from ._memory import GIB, MemoryCapError, MemoryUsage, check_memory_cap, machine_memory_bytes, memory_cap
from ._registry import wait_for_image

__all__ = [
    "commit_and_publish",
    "run_job",
]

_log = logging.getLogger(__name__)

_GITHUB_ENVIRONMENT = {
    "GITHUB_REPOSITORY": "repository",
    "GITHUB_RUN_ID": "run_id",
    "GITHUB_RUN_ATTEMPT": "run_attempt",
    "GITHUB_WORKFLOW": "workflow",
    "GITHUB_EVENT_NAME": "event_name",
    "GITHUB_SHA": "sha",
    "RUNNER_NAME": "runner_name",
    "RUNNER_OS": "runner_os",
    "RUNNER_ARCH": "runner_arch",
    "ImageOS": "image_os",
    "ImageVersion": "image_version",
}
_TIMEOUT_EXIT_CODE = 124
# The build of a new image takes a few minutes, plus its time in the queue. This and the run's own time
# limit (330 minutes) must fit in the Validate workflow's timeout-minutes (355).
_IMAGE_WAIT_SECONDS = 15 * 60


def _github_context() -> dict:
    context = {name: os.environ[variable] for variable, name in _GITHUB_ENVIRONMENT.items() if variable in os.environ}
    run_url = github_run_url()
    if run_url is not None:
        context["run_url"] = run_url
    return context


def _memory_limit_bytes(reserve_gib: float, /) -> int:
    limit_bytes = machine_memory_bytes() - int(reserve_gib * GIB)
    if limit_bytes <= 0:
        message = f"This machine has no more than the {reserve_gib:g} GiB of memory to keep for the runner."
        raise MemoryCapError(message)
    check_memory_cap()
    return limit_bytes


def _execute(
    *,
    capsule: Capsule,
    time_limit_minutes: float,
    log_file_path: pathlib.Path,
    memory_limit_bytes: int | None,
) -> tuple[int, MemoryUsage | None]:
    command = ["bash", str(capsule.submit_script_path)]
    if time_limit_minutes > 0:
        # With --foreground, timeout signals only submit.sh, whose trap stops the run's own process
        # group and lets duct write its records. Otherwise duct is signalled too and the run's
        # processes are orphaned.
        command = [
            "timeout",
            "--foreground",
            "--signal=TERM",
            "--kill-after=180",
            f"{time_limit_minutes:g}m",
            *command,
        ]
    log_file_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        cap = stack.enter_context(memory_cap(memory_limit_bytes)) if memory_limit_bytes else None
        log_file = stack.enter_context(log_file_path.open("w"))

        def log(line: str, /) -> None:
            sys.stdout.write(line)
            sys.stdout.flush()
            log_file.write(line)

        with subprocess.Popen(
            cap.command(command) if cap else command,
            cwd=capsule.path,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        ) as process:
            for line in process.stdout or ():
                log(line)
            exit_code = process.wait()
        usage = cap.usage() if cap else None
        if usage and usage["oom_kills"] and memory_limit_bytes:
            log(
                f"The run needed more than the {memory_limit_bytes / GIB:.1f} GiB of memory it may hold, "
                f"so the kernel stopped {usage['oom_kills']} of its processes.\n",
            )
    return exit_code, usage


def run_job(
    *,
    path: pathlib.Path,
    dandiset_id: str,
    dandiset_version: str = DEFAULT_DANDISET_VERSION,
    params_key: str = DEFAULT_PARAMS_KEY,
    force: bool = False,
    push_to: str | None = None,
    main_branch: str = DEFAULT_BRANCH,
    time_limit_minutes: float = 0,
    manifest_directory: pathlib.Path | None = None,
    claim_only: bool = False,
    memory_reserve_gib: float = 0,
    now: datetime.datetime | None = None,
) -> int:
    """
    Validate a Dandiset in the capsule of the pinned image, from a clone of the repository's main.

    The capsule's branch is checked out (or started) as a worktree of this clone, and its run is
    committed to it. Main's submodule for it is pinned to the result, both when the run is claimed
    and when it is recorded, and main's ``derivatives/latest/`` is pinned to it once a run of it
    succeeds. The
    capsule's ``sourcedata/`` holds the Dandiset's manifest, the run's input, whose S3 URL is
    recorded in the git-annex branch when the run is claimed. The run mints the dataset it
    validates from it, as one of its outputs, and records each file's S3 URL there too. After the
    run, the URL the image is published at is recorded there as well. ``datalad get`` can then
    download any of them. A job whose image is not published yet waits for it before it claims the
    capsule, and raises ``ImageNotPublishedError`` if it does not appear, so that no run is recorded
    as failed for it. With ``push_to``, the clone is first rebased onto the remote's main, and
    both branches are pushed at each point, with the git-annex branch once it records anything.

    Parameters
    ----------
    path : pathlib.Path
        A path in the clone of the repository's main.
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    dandiset_version : str, default="draft"
        The Dandiset version.
    params_key : str, default="default"
        The registered parameter set.
    force : bool, default=False
        Whether to validate even if the capsule already validated these inputs.
    push_to : str or None, default=None
        The remote to push the capsule's branch and main to.
    main_branch : str, default="main"
        The branch of the remote that holds main.
    time_limit_minutes : float, default=0
        Stop the run after this many minutes (0 for no limit).
    manifest_directory : pathlib.Path or None, default=None
        A directory holding the Dandiset's ``assets.jsonld`` and ``dandiset.yaml`` to use instead
        of the archive's current ones on S3 (e.g., a frozen copy, to rerun a capsule or test).
        No URL is known for a copy, so its manifest's content stays in this clone. The run downloads
        its ``dandiset.yaml`` by its ``file://`` URL, so the image must see the directory.
    claim_only : bool, default=False
        Whether to only form and claim the capsule, without running it.
    memory_reserve_gib : float, default=0
        Cap the run's memory at the machine's less this many GiB, which stay free for the process
        that records the run and for the runner, so that a run that needs more is stopped and
        recorded as failed rather than taking the machine down (0 for no cap). The cap needs
        cgroup v2 and ``sudo`` without a password, as a GitHub-hosted runner has, and the run's
        ``logs/run.json`` records it with the most memory charged to the run and how many of its
        processes the kernel stopped. ``MemoryCapError`` is raised before the capsule is claimed
        when the machine cannot cap it.
    now : datetime.datetime or None, default=None
        When the run is formed, if not now.

    Returns
    -------
    int
        The exit code, which is 0 for a successful (or skipped) validation.

    """
    root = repository_root(path)
    if push_to and main_branch in remote_heads(root=root, remote=push_to):
        # A rerun checks out the commit its first attempt was dispatched at, as does a run queued
        # behind another. Main's submodule may have been added since, which a rebase of the job's
        # commit onto main could not merge.
        pull(root=root, remote=push_to, branch=main_branch)
    # One git-annex for main and every capsule worktree, private to this ephemeral clone.
    ensure_annex(root=root, remote=push_to)

    assets_jsonld = dandiset_yaml_url = None
    if manifest_directory is not None:
        assets_jsonld = (manifest_directory / "assets.jsonld").read_bytes()
        dandiset_yaml_url = (manifest_directory / "dandiset.yaml").resolve().as_uri()
    plan = plan_capsule(
        repository_root=root,
        dandiset_id=dandiset_id,
        dandiset_version=dandiset_version,
        params_key=params_key,
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    if isinstance(plan, str):
        _log.info("%s", plan)
        return 0
    capsule = plan.capsule
    if not checkout_capsule(main_root=root, capsule=capsule, remote=push_to or None):
        create_capsule(main_root=root, capsule=capsule)
    if not force and is_up_to_date(plan):
        _log.info("%s", up_to_date_reason(capsule))
        return 0

    # A machine that cannot cap the run's memory stops the job before it claims the capsule.
    memory_limit_bytes = _memory_limit_bytes(memory_reserve_gib) if memory_reserve_gib > 0 and not claim_only else None

    # A new image is pinned before it is published. A run claimed without it would be recorded as failed,
    # and a failed run is not dispatched again until the Dandiset changes.
    if not claim_only:
        wait_for_image(
            image=plan.pipeline.container_image,
            tag=plan.pipeline.sif_tag,
            timeout_seconds=_IMAGE_WAIT_SECONDS,
        )

    write_capsule(plan=plan, now=now)
    annex_manifest(capsule=capsule, url=plan.assets_jsonld.url)
    _log.info("Formed %s for %d assets.", capsule.name, plan.number_of_assets)

    # Claiming the capsule before running it makes a run that never reports back read as stalled.
    commit_and_publish(
        main_root=root,
        capsule=capsule,
        paths=[capsule.path],
        message=f"Submit {capsule.name}: dandi validate of Dandiset {dandiset_id} ({dandiset_version})",
        push_to=push_to,
        main_branch=main_branch,
    )
    if claim_only:
        _log.info("%s: claimed, not run.", capsule.name)
        return 0

    started_at = datetime.datetime.now(tz=datetime.UTC)
    exit_code, memory_usage = _execute(
        capsule=capsule,
        time_limit_minutes=time_limit_minutes,
        log_file_path=capsule.logs_directory / "submit.log",
        memory_limit_bytes=memory_limit_bytes,
    )
    finished_at = datetime.datetime.now(tz=datetime.UTC)

    run_record = {
        "exit_code": exit_code,
        "timed_out": exit_code == _TIMEOUT_EXIT_CODE,
        "started_at": started_at.replace(microsecond=0).isoformat(),
        "finished_at": finished_at.replace(microsecond=0).isoformat(),
        "host": {"python": platform.python_version(), "platform": platform.platform()},
        "github_actions": _github_context(),
    }
    if memory_usage is not None:
        run_record["memory"] = memory_usage
    (capsule.logs_directory / RUN_RECORD).write_text(json.dumps(run_record, indent=2) + "\n")
    register_image_url(
        capsule=capsule,
        container_name=plan.pipeline.container_name,
        url=plan.pipeline.sif_release_url,
    )

    status = capsule_status(capsule.path)
    commit_and_publish(
        main_root=root,
        capsule=capsule,
        paths=[capsule.logs_directory],
        message=f"Record {capsule.name} ({status})",
        push_to=push_to,
        main_branch=main_branch,
    )

    _log.info("%s: %s (exit code %d)", capsule.name, status, exit_code)
    if status == "successful":
        return 0
    return exit_code or 1


def commit_and_publish(
    *,
    main_root: pathlib.Path,
    capsule: Capsule,
    paths: list[pathlib.Path],
    message: str,
    push_to: str | None,
    main_branch: str,
) -> None:
    """
    Commit a capsule's branch, then pin main's submodule for it.

    Submodules that main still holds directly in ``derivatives/``, in ``capsules/`` or at its root
    move into ``derivatives/capsules/``, and a ``latest`` that main still holds at its root moves
    into ``derivatives/latest/``. When the
    capsule's latest run succeeded, main's ``derivatives/latest/`` is pinned to it, unless it holds
    a newer capsule. With ``push_to``, the git-annex branch is pushed after both branches, once it
    records anything.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule.
    paths : list[pathlib.Path]
        The paths of the capsule to commit.
    message : str
        The commit message, for both branches.
    push_to : str or None
        The remote to push both branches to, if any.
    main_branch : str
        The branch of the remote that holds main.

    """
    commit_capsule(capsule=capsule, paths=paths, message=message)
    relocate_submodules(main_root)
    relocate_latest(main_root)
    if push_to:
        commit = publish_capsule(main_root=main_root, capsule=capsule, remote=push_to)
        url = remote_url(root=main_root, remote=push_to)
        prune_submodules(
            main_root=main_root,
            branches=capsule_branches(main_root=main_root, remote=push_to),
            pipeline_name=capsule.pipeline_name,
        )
    else:
        commit = run(command=["git", "rev-parse", f"refs/heads/{capsule.tag}"], cwd=main_root).stdout.strip()
        url = remote_url(root=main_root, remote="origin")
    url = url or f"./{capsule.name}"
    register_submodule(main_root=main_root, capsule=capsule, url=url, commit=commit)
    if capsule_status(capsule.path) == "successful":
        point_latest(main_root=main_root, capsule=capsule, url=url, commit=commit)
    commit_main(main_root=main_root, message=message)
    if push_to:
        push(root=main_root, remote=push_to, branch=main_branch)
        push_annex(root=main_root, remote=push_to)
