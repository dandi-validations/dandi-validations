"""
Run one validation job in a Dandiset repository.

The capsule is formed, claimed, minted, run and recorded by generic-stamped-capsule. What is
dandi-validations' own is where the capsule lives and how ``main`` keeps it: the branch named by
its tag, checked out as a worktree at its submodule's path, and ``main``'s submodules for it, which
are pinned when the run is claimed and again when it is recorded.
"""

import datetime
import logging
import os
import pathlib
import subprocess
import tempfile

import generic_stamped_capsule
import requests

from ._branches import (
    capsule_branches,
    commit_main,
    point_latest,
    prune_submodules,
    register_image_url,
    register_submodule,
    relocate_latest,
    relocate_submodules,
    remote_heads,
    remote_url,
)
from ._capsule import (
    CODE,
    RUN_SCRIPT,
    SCRIPT_COMMAND,
    SOURCEDATA,
    SPECIFICATION,
    Capsule,
    CapsulePlan,
    build_specification,
    is_up_to_date,
    plan_capsule,
    up_to_date_reason,
    write_specification,
)
from ._git import pull, push, repository_root, run
from ._globals import (
    ASSETS_JSONLD_URL_TEMPLATE,
    DEFAULT_BRANCH,
    DEFAULT_DANDISET_VERSION,
    DEFAULT_PARAMS_KEY,
    USER_AGENT,
)
from ._pipeline import Pipeline
from ._registry import resolve_digest, wait_for_image

__all__ = [
    "MEMORY_RESERVE_VARIABLE",
    "pin_capsule",
    "run_job",
    "setup_dandiset",
    "validate_dandiset",
]

_log = logging.getLogger(__name__)

# A directory that holds the image a job runs, as `{container name}_{version code}.sif`, which is
# used instead of downloading it (e.g., an image built locally, which need not be published yet).
_IMAGE_CACHE_VARIABLE = "DANDI_VALIDATIONS_IMAGE_CACHE"
_PUBLISHED_TIMEOUT_SECONDS = 30
# GitHub collapses a file marked so in diffs. The summary only counts what validation.jsonl holds.
_GITATTRIBUTES = "derivatives/validation_summary.txt linguist-generated=true\n"
# The build of a new image takes a few minutes, plus its time in the queue. This and the run's own time
# limit (330 minutes) must fit in the Validate workflow's timeout-minutes (355).
_IMAGE_WAIT_SECONDS = 15 * 60
# How many GiB of the machine's memory a capsule's run leaves free, which a job says to the
# `validate` of the capsule's code/run.sh this way, since it is the machine's and not the capsule's.
# The command reads it (see `_commands`).
MEMORY_RESERVE_VARIABLE = "DANDI_VALIDATIONS_MEMORY_RESERVE_GIB"


def _is_published(url: str, /) -> bool:
    try:
        response = requests.head(
            url,
            allow_redirects=True,
            timeout=_PUBLISHED_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
        )
    except requests.RequestException:
        return False
    return response.ok


def _image(*, pipeline: Pipeline, image_digest: str | None) -> str:
    # The SIF published as a release of this repository downloads without a token, so git-annex can
    # download it again in any clone. Failing that, the OCI image is converted, pinned by digest.
    cache = os.environ.get(_IMAGE_CACHE_VARIABLE)
    if cache:
        cached = pathlib.Path(cache) / f"{pipeline.container_name}_{pipeline.version_code}.sif"
        if cached.is_file():
            return str(cached)
    if _is_published(pipeline.sif_release_url):
        return pipeline.sif_release_url
    return pipeline.docker_url(image_digest)


def _mark_generated_files(capsule: Capsule, /) -> None:
    attributes = capsule.path / ".gitattributes"
    content = attributes.read_text() if attributes.exists() else ""
    if _GITATTRIBUTES not in content:
        attributes.write_text(content + _GITATTRIBUTES)


def pin_capsule(
    *,
    main_root: pathlib.Path,
    capsule: Capsule,
    message: str,
    push_to: str | None,
    main_branch: str = DEFAULT_BRANCH,
) -> None:
    """
    Pin main's submodule for a capsule to its branch's latest commit.

    Submodules that main still holds directly in ``derivatives/``, in ``capsules/`` or at its root
    move into ``derivatives/capsules/``, and a ``latest`` that main still holds at its root moves
    into ``derivatives/latest/``. When the capsule's latest run succeeded, main's
    ``derivatives/latest/`` is pinned to it, unless it holds a newer capsule. With ``push_to``,
    submodules whose branch is gone are removed, and main and the git-annex branch are pushed.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.
    capsule : Capsule
        The capsule, whose branch is committed (and pushed, with ``push_to``).
    message : str
        The commit message.
    push_to : str or None
        The remote to push main to, if any.
    main_branch : str, default="main"
        The branch of the remote that holds main.

    """
    relocate_submodules(main_root)
    relocate_latest(main_root)
    commit = run(command=["git", "rev-parse", f"refs/heads/{capsule.tag}"], cwd=main_root).stdout.strip()
    if push_to:
        url = remote_url(root=main_root, remote=push_to)
        prune_submodules(
            main_root=main_root,
            branches=capsule_branches(main_root=main_root, remote=push_to),
            pipeline_name=capsule.pipeline_name,
        )
    else:
        url = remote_url(root=main_root, remote="origin")
    url = url or f"./{capsule.name}"
    register_submodule(main_root=main_root, capsule=capsule, url=url, commit=commit)
    if generic_stamped_capsule.capsule_status(capsule.path) == "successful":
        point_latest(main_root=main_root, capsule=capsule, url=url, commit=commit)
    commit_main(main_root=main_root, message=message)
    if push_to:
        push(root=main_root, remote=push_to, branch=main_branch)
        generic_stamped_capsule.push_annex(root=main_root, remote=push_to)


def _capsule_directory(dandiset_folder: pathlib.Path, /) -> pathlib.Path:
    folder = dandiset_folder.resolve()
    capsule_directory = folder.parent.parent
    if folder.parent.name != SOURCEDATA or not (capsule_directory / CODE / SPECIFICATION).is_file():
        message = (
            f"{dandiset_folder} is not a Dandiset's folder in a capsule: "
            f"{SOURCEDATA}/{{dandiset_id}}, beside the capsule's {CODE}/{SPECIFICATION}."
        )
        raise generic_stamped_capsule.CapsuleError(message)
    return capsule_directory


def setup_dandiset(*, dandiset_id: str, dandiset_folder: pathlib.Path) -> None:
    """
    Mint a Dandiset's dataset in its folder of a capsule, as a recorded run.

    This is the first line of a capsule's ``code/run.sh``, and its first recorded operation. The
    dataset is minted from the manifest that the capsule holds beside the folder, by
    generic-stamped-capsule: every asset is annexed with its S3 URL, and none is downloaded. A
    folder that is already minted from that manifest is left alone.

    Parameters
    ----------
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    dandiset_folder : pathlib.Path
        Where the capsule holds the Dandiset, ``sourcedata/{dandiset_id}`` in the capsule.

    Raises
    ------
    generic_stamped_capsule.CapsuleError
        If the folder is not that of this Dandiset in a capsule with a claimed run.

    """
    capsule_directory = _capsule_directory(dandiset_folder)
    claim = generic_stamped_capsule.open_claim(path=capsule_directory)
    sources = [source.name for source in claim.spec.sources]
    if dandiset_folder.resolve().name != dandiset_id or sources != [dandiset_id]:
        message = (
            f"{dandiset_folder} is not the folder of Dandiset {dandiset_id} in its capsule, "
            f"which validates {', '.join(sources)} in {SOURCEDATA}/."
        )
        raise generic_stamped_capsule.CapsuleError(message)
    generic_stamped_capsule.mint_sources(claim)


def validate_dandiset(*, dandiset_folder: pathlib.Path, memory_reserve_gib: float = 0) -> int:
    """
    Validate a Dandiset's folder of a capsule in the capsule's image, as a recorded run.

    This is the second line of a capsule's ``code/run.sh``, and its second recorded operation.
    generic-stamped-capsule runs the image's ``dandi-validation`` command over the folder with
    ``datalad containers-run``, wrapped in duct, then the steps of the Dandiset's own, and gzips
    the results. The content of the Dandiset's files is streamed as it is read.

    Parameters
    ----------
    dandiset_folder : pathlib.Path
        Where the capsule holds the Dandiset, which ``setup_dandiset`` minted.
    memory_reserve_gib : float, default=0
        Cap the run's memory at the machine's less this many GiB (0 for no cap).

    Returns
    -------
    int
        0 when the validation completed, whatever it found, or else the exit code of the run.

    Raises
    ------
    generic_stamped_capsule.CapsuleError
        If the folder is not a Dandiset's in a capsule with a claimed run, or is not set up.

    """
    capsule_directory = _capsule_directory(dandiset_folder)
    folder = dandiset_folder.resolve()
    if not folder.is_dir() or not any(folder.iterdir()):
        message = (
            f"{dandiset_folder} is not set up. Run `{SCRIPT_COMMAND} setup --dandiset-id {folder.name} "
            f"--dandiset-folder {dandiset_folder}` first."
        )
        raise generic_stamped_capsule.CapsuleError(message)
    claim = generic_stamped_capsule.open_claim(path=capsule_directory, memory_reserve_gib=memory_reserve_gib)
    return generic_stamped_capsule.run_claimed(claim)


def _run_script(*, capsule: Capsule, memory_reserve_gib: float) -> int:
    # The capsule's run is the script it holds, whose two commands are this package's.
    environment = {**generic_stamped_capsule.tool_environment(), MEMORY_RESERVE_VARIABLE: f"{memory_reserve_gib:g}"}
    script = f"{CODE}/{RUN_SCRIPT}"
    _log.info("Running %s of %s.", script, capsule.name)
    return subprocess.run(["bash", script], cwd=capsule.path, env=environment, check=False).returncode


def _claim(
    *,
    plan: CapsulePlan,
    directory: pathlib.Path,
    manifest_location: str,
    push_to: str | None,
    time_limit_minutes: float,
    memory_reserve_gib: float,
    now: datetime.datetime | None,
) -> generic_stamped_capsule.Claim:
    now = now if now is not None else datetime.datetime.now(tz=datetime.UTC)
    image_digest = resolve_digest(image=plan.pipeline.container_image, tag=plan.pipeline.version_code)
    specification = build_specification(
        plan=plan,
        image=_image(pipeline=plan.pipeline, image_digest=image_digest),
        image_digest=image_digest,
        manifest_location=manifest_location,
        time_limit_minutes=time_limit_minutes,
        now=now,
    )
    spec = generic_stamped_capsule.load_spec(
        write_specification(specification=specification, plan=plan, directory=directory),
    )
    manifest = generic_stamped_capsule.ManifestFile(content=plan.assets_jsonld.content, url=plan.assets_jsonld.url)
    claim = generic_stamped_capsule.claim_run(
        spec=spec,
        path=plan.capsule.path,
        # Whether the capsule already validated these inputs was decided by is_up_to_date.
        force=True,
        push_to=push_to,
        memory_reserve_gib=memory_reserve_gib,
        manifests={plan.capsule.dandiset_id: manifest},
        now=now,
    )
    if claim is None:
        message = f"{plan.capsule.name} was not claimed."
        raise RuntimeError(message)
    return claim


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
    dandiset_yaml_url: str | None = None,
    claim_only: bool = False,
    memory_reserve_gib: float = 0,
    now: datetime.datetime | None = None,
) -> int:
    """
    Validate a Dandiset in the capsule of the pinned image, from a clone of the repository's main.

    The capsule's branch is checked out (or started) as a worktree of this clone. generic-stamped-capsule
    forms the run and claims it. The job then runs the capsule's ``code/run.sh``, whose two commands
    mint the Dandiset's dataset from its manifest (``setup_dandiset``) and validate it in the image
    (``validate_dandiset``), and generic-stamped-capsule records the run, committing and pushing
    the branch each time. Main's submodule
    for the capsule is pinned after the claim and after the record, and main's
    ``derivatives/latest/`` once a run of it succeeds. After the run, the URL the image is published
    at is recorded in the git-annex branch, so that ``datalad get`` and ``datalad rerun`` work in
    any clone. A job whose image is not published yet waits for it before it claims the capsule,
    and raises ``ImageNotPublishedError`` if it does not appear, so that no run is recorded as
    failed for it. With ``push_to``, the clone is first rebased onto the remote's main.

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
        Stop the validation after this many minutes (0 for no limit).
    manifest_directory : pathlib.Path or None, default=None
        A directory holding the Dandiset's ``assets.jsonld`` to use instead of the archive's current
        one on S3 (e.g., a frozen copy, to test). No URL is known for a copy, so the capsule keeps
        it in git.
    dandiset_yaml_url : str or None, default=None
        Where to download the Dandiset's ``dandiset.yaml``, if not from the S3 version it has now.
    claim_only : bool, default=False
        Whether to only form and claim the capsule, without running it.
    memory_reserve_gib : float, default=0
        Cap the run's memory at the machine's less this many GiB, which stay free for the process
        that records the run and for the runner (0 for no cap). A run that needs more is stopped and
        recorded as failed rather than taking the machine down. The cap needs cgroup v2 and
        ``sudo`` without a password, as a GitHub-hosted runner has. ``MemoryCapError`` is raised
        before the capsule is claimed when the machine cannot cap it.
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
    generic_stamped_capsule.ensure_annex(root=root, remote=push_to)

    assets_jsonld = None
    if manifest_directory is not None:
        assets_jsonld = (manifest_directory / "assets.jsonld").read_bytes()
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
    generic_stamped_capsule.checkout_branch(path=capsule.path, branch=capsule.tag, remote=push_to)
    if not force and is_up_to_date(plan):
        _log.info("%s", up_to_date_reason(capsule))
        return 0

    reserve = 0 if claim_only else memory_reserve_gib
    # A machine that cannot cap the run's memory stops the job before it starts the capsule.
    generic_stamped_capsule.memory_limit_bytes(reserve)
    # A new image is pinned before it is published. A run claimed without it would be recorded as failed,
    # and a failed run is not dispatched again until the Dandiset changes.
    if not claim_only:
        wait_for_image(
            image=plan.pipeline.container_image,
            tag=plan.pipeline.sif_tag,
            timeout_seconds=_IMAGE_WAIT_SECONDS,
        )
    generic_stamped_capsule.create_capsule(path=capsule.path)
    _mark_generated_files(capsule)
    if plan.assets_jsonld.url is not None:
        manifest_location = plan.assets_jsonld.url
    elif manifest_directory is not None:
        manifest_location = str(manifest_directory.resolve() / "assets.jsonld")
    else:
        manifest_location = ASSETS_JSONLD_URL_TEMPLATE.format(
            dandiset_id=dandiset_id,
            dandiset_version=dandiset_version,
        )

    with tempfile.TemporaryDirectory(prefix="dandi-validations-") as directory:
        claim = _claim(
            plan=plan,
            directory=pathlib.Path(directory),
            manifest_location=manifest_location,
            push_to=push_to,
            time_limit_minutes=time_limit_minutes,
            memory_reserve_gib=reserve,
            now=now,
        )
        _log.info("Formed %s for %d assets.", capsule.name, plan.number_of_assets)
        # Claiming the capsule before running it makes a run that never reports back read as stalled.
        pin_capsule(
            main_root=root,
            capsule=capsule,
            message=f"Submit {capsule.name}: dandi validate of Dandiset {dandiset_id} ({dandiset_version})",
            push_to=push_to,
            main_branch=main_branch,
        )
        if claim_only:
            _log.info("%s: claimed, not run.", capsule.name)
            return 0
        script_exit_code = _run_script(capsule=capsule, memory_reserve_gib=reserve)
        if script_exit_code != 0:
            _log.warning("%s/%s of %s exited with %d.", CODE, RUN_SCRIPT, capsule.name, script_exit_code)
        # Whatever the script's outcome, what it logged and wrote is committed and pushed.
        result = generic_stamped_capsule.record_run(claim)

    register_image_url(
        capsule=capsule,
        container_name=plan.pipeline.container_name,
        url=plan.pipeline.sif_release_url,
    )
    pin_capsule(
        main_root=root,
        capsule=capsule,
        message=f"Record {capsule.name} ({result.outcome})",
        push_to=push_to,
        main_branch=main_branch,
    )
    _log.info("%s: %s (exit code %d)", capsule.name, result.outcome, result.exit_code)
    return result.exit_code
