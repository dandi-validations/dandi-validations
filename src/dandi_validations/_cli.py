"""Provide the ``dandi-validations`` command-line interface."""

import argparse
import importlib.metadata
import json
import logging
import os
import pathlib
import sys

import generic_stamped_capsule

from ._check import check_submodules
from ._collect import IncompleteCollectionError, collect_capsules
from ._globals import (
    ALL_DANDISETS,
    DANDISET_ID_RE,
    DEFAULT_BRANCH,
    DEFAULT_DANDISET_VERSION,
    DEFAULT_PARAMS_KEY,
    ORGANIZATION,
)
from ._manifest import ManifestNotFoundError
from ._registry import ImageNotPublishedError
from ._repositories import (
    CHANGES_TO_VALIDATE,
    DEFAULT_REMOTE_URL_TEMPLATE,
    WEEKDAYS,
    DandisetListingError,
    GitHub,
    InvalidDandisetError,
    check_dandiset_ids,
    dandisets_on_weekday,
    dispatch_validations,
    ensure_repositories,
    find_changes,
    is_error,
    list_dandisets,
)
from ._run import MEMORY_RESERVE_VARIABLE, run_job, setup_dandiset, validate_dandiset
from ._steps import DandisetStepsError
from ._version_code import (
    IMAGE_COMMAND,
    VersionCodeError,
    build_version_code,
    read_image_command_version,
    versions_from_pixi_lock,
)

__all__ = [
    "main",
]

# Each flag is one word. Its `dest` is the keyword argument of the function it sets, so that a
# command and the function behind it name the same things (see AGENTS.md).

_FINE_GRAINED_PREFIX = "github_pat_"


def _token() -> str:
    token = os.environ.get("_GITHUB_API_KEY")
    if token:
        if not token.startswith(_FINE_GRAINED_PREFIX):
            message = (
                "`_GITHUB_API_KEY` must be a fine-grained personal access token, which starts with "
                f"`{_FINE_GRAINED_PREFIX}`. Classic tokens are not supported."
            )
            raise SystemExit(message)
        return token
    # The built-in token of GitHub Actions, enough to read the organization's public repositories.
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        message = "Set `_GITHUB_API_KEY` to a fine-grained personal access token that can administer the organization."
        raise SystemExit(message)
    return token


def _dandiset_id(text: str, /) -> str:
    if not DANDISET_ID_RE.match(text):
        message = f"{text!r} is not a six-digit Dandiset identifier"
        raise argparse.ArgumentTypeError(message)
    return text


def _dandiset_id_or_all(text: str, /) -> str:
    return text if text == ALL_DANDISETS else _dandiset_id(text)


def _limit(text: str, /) -> int:
    # 0 would select nothing, and a negative number would drop Dandisets from the end.
    message = f"{text!r} is not a whole number of at least 1"
    try:
        limit = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(message) from None
    if limit < 1:
        raise argparse.ArgumentTypeError(message)
    return limit


def _dandiset_ids(*, arguments: argparse.Namespace, from_organization: bool = False) -> list[str]:
    requested = arguments.dandiset_ids
    if requested is None or requested == [ALL_DANDISETS]:
        if from_organization:
            identifiers = GitHub(token=_token(), organization=arguments.organization).list_dandiset_repositories()
        else:
            identifiers = list_dandisets()
    elif ALL_DANDISETS in requested:
        message = f"`{ALL_DANDISETS}` stands for every Dandiset, so it is given alone."
        raise InvalidDandisetError(message)
    else:
        identifiers = check_dandiset_ids(requested)
    if arguments.weekday is not None:
        identifiers = dandisets_on_weekday(dandiset_ids=identifiers, weekday=arguments.weekday)
    if arguments.limit is not None:
        identifiers = identifiers[: arguments.limit]
    return identifiers


def _add_selection_arguments(*, parser: argparse.ArgumentParser, required: bool) -> None:
    # A command that changes something takes no selection for granted: it is told which Dandisets,
    # or `all`. One that only reads takes every Dandiset when it is told nothing.
    selection_help = f"These Dandisets, which the archive must list as public, or `{ALL_DANDISETS}`."
    parser.add_argument(
        "--dandisets",
        dest="dandiset_ids",
        nargs="+",
        type=_dandiset_id_or_all,
        metavar="DANDISET_ID",
        required=required,
        default=None,
        help=selection_help if required else f"{selection_help} Every Dandiset when not given.",
    )
    parser.add_argument(
        "--weekday",
        type=str.lower,
        choices=WEEKDAYS,
        default=None,
        help="Only the Dandisets whose turn comes on this weekday: their number modulo 7 is its own, Monday's being 0.",
    )
    parser.add_argument("--limit", type=_limit, default=None, help="At most this many Dandisets, at least 1.")
    parser.add_argument("--organization", default=ORGANIZATION)


def _add_capsule_arguments(parser: argparse.ArgumentParser, /) -> None:
    parser.add_argument(
        "--dandiset",
        dest="dandiset_id",
        type=_dandiset_id,
        required=True,
        help="The six-digit identifier of the Dandiset.",
    )
    parser.add_argument(
        "--version",
        dest="dandiset_version",
        default=DEFAULT_DANDISET_VERSION,
        help="The Dandiset version (draft, or a published one).",
    )
    parser.add_argument("--params", dest="params_key", default=DEFAULT_PARAMS_KEY, help="The registered parameter set.")
    parser.add_argument("--force", action="store_true", help="Validate even if the capsule validated these inputs.")
    parser.add_argument("--path", type=pathlib.Path, default=pathlib.Path.cwd(), help="A path in the clone of main.")


def _add_dandiset_folder_argument(parser: argparse.ArgumentParser, /) -> None:
    parser.add_argument(
        "--dandiset-folder",
        dest="dandiset_folder",
        type=pathlib.Path,
        required=True,
        metavar="FOLDER",
        help="Where the capsule holds the Dandiset: sourcedata/{dandiset_id}, in the capsule.",
    )


def _add_script_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser], /) -> None:
    # The two lines of a capsule's code/run.sh, each a recorded operation of the capsule.
    setup_parser = commands.add_parser(
        "setup",
        help=(
            "Mint a Dandiset's dataset in its folder of a capsule, as a recorded run: every asset annexed "
            "with its S3 URL, none downloaded. The first line of a capsule's code/run.sh."
        ),
    )
    setup_parser.set_defaults(handler=_setup)
    setup_parser.add_argument(
        "--dandiset-id",
        dest="dandiset_id",
        type=_dandiset_id,
        required=True,
        metavar="ID",
        help="The six-digit identifier of the Dandiset.",
    )
    _add_dandiset_folder_argument(setup_parser)

    validate_parser = commands.add_parser(
        "validate",
        help=(
            "Validate a Dandiset's folder of a capsule in the capsule's image, streaming, as a recorded run. "
            "The second line of a capsule's code/run.sh."
        ),
    )
    validate_parser.set_defaults(handler=_validate)
    _add_dandiset_folder_argument(validate_parser)
    validate_parser.add_argument(
        "--reserve",
        dest="memory_reserve_gib",
        metavar="GIB",
        type=float,
        default=None,
        help=(
            "Cap the run's memory at the machine's less this many GiB. "
            f"When not given, ${MEMORY_RESERVE_VARIABLE} says, as a job sets it, or else there is no cap."
        ),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dandi-validations", description=__doc__)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('dandi-validations')}",
    )
    parser.add_argument("--verbosity", default="INFO", help="The logging level.")
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="Form, execute, record and push a validation job capsule.")
    run_parser.set_defaults(handler=_run)
    _add_capsule_arguments(run_parser)
    run_parser.add_argument(
        "--push",
        dest="push_to",
        metavar="REMOTE",
        default=None,
        help="Push the capsule to this remote.",
    )
    run_parser.add_argument(
        "--branch",
        dest="main_branch",
        default=DEFAULT_BRANCH,
        help="The branch of the remote that holds main (default: main).",
    )
    run_parser.add_argument(
        "--timeout",
        dest="time_limit_minutes",
        type=float,
        default=0,
        help="Stop the run after this many minutes.",
    )
    run_parser.add_argument(
        "--manifest",
        dest="manifest_directory",
        type=pathlib.Path,
        default=None,
        help="A directory to read assets.jsonld from, instead of the archive's S3 bucket.",
    )
    run_parser.add_argument(
        "--dandiset-yaml",
        dest="dandiset_yaml_url",
        metavar="URL",
        default=None,
        help="Where to download the Dandiset's dandiset.yaml, instead of the S3 version it has now.",
    )
    run_parser.add_argument(
        "--claim",
        dest="claim_only",
        action="store_true",
        help="Only form and claim the capsule. Do not run it.",
    )
    run_parser.add_argument(
        "--reserve",
        dest="memory_reserve_gib",
        metavar="GIB",
        type=float,
        default=0,
        help=(
            "Cap the run's memory at the machine's less this many GiB, kept for the runner, so that a run "
            "that needs more is recorded as failed (needs cgroup v2 and sudo without a password)."
        ),
    )

    _add_script_commands(commands)

    list_parser = commands.add_parser("list-dandisets", help="List the Dandisets to validate.")
    list_parser.set_defaults(handler=_list_dandisets)
    _add_selection_arguments(parser=list_parser, required=False)

    code_parser = commands.add_parser(
        "version-code",
        help=(
            "Print the version code of an image: its validators (dandi/dandi-archive#2987) "
            "and its own dandi-validation command."
        ),
    )
    code_parser.set_defaults(handler=_version_code)
    code_source = code_parser.add_mutually_exclusive_group(required=True)
    code_source.add_argument(
        "--lock",
        type=pathlib.Path,
        help=(
            "The pixi.lock of an image's recipe, to read the validators' versions from. "
            "The dandi-validation command beside it gives its own."
        ),
    )
    code_source.add_argument(
        "--versions",
        type=pathlib.Path,
        help="The output of the image's dandi-validation-versions ('-' for stdin).",
    )

    ensure_parser = commands.add_parser(
        "ensure-repos",
        help="Create missing Dandiset repositories, turn off their pull requests and sync the template into them.",
    )
    ensure_parser.set_defaults(handler=_ensure_repositories)
    _add_selection_arguments(parser=ensure_parser, required=True)
    ensure_parser.add_argument(
        "--ref",
        dest="codebase_ref",
        default="main",
        help="The ref of this repository that the template uses.",
    )
    ensure_parser.add_argument(
        "--existing",
        dest="existing_only",
        action="store_true",
        help="Only sync repositories that exist.",
    )
    ensure_parser.add_argument(
        "--url",
        dest="remote_url_template",
        default=DEFAULT_REMOTE_URL_TEMPLATE,
        help="The remote URL, with {token}, {organization} and {repository} fields (default: GitHub over HTTPS).",
    )

    dispatch_parser = commands.add_parser("dispatch", help="Start the Validate workflow of Dandiset repositories.")
    dispatch_parser.set_defaults(handler=_dispatch)
    _add_selection_arguments(parser=dispatch_parser, required=True)
    dispatch_parser.add_argument(
        "--force",
        action="store_true",
        help="Validate even if the capsule validated these inputs.",
    )
    dispatch_parser.add_argument(
        "--version",
        dest="dandiset_version",
        default=DEFAULT_DANDISET_VERSION,
        help="The Dandiset version to validate.",
    )
    dispatch_parser.add_argument(
        "--only",
        nargs="+",
        choices=CHANGES_TO_VALIDATE,
        default=None,
        help=(
            "Only the Dandisets whose capsule has not validated what they hold, which is asked before any job starts: "
            "`changed`, its latest run had other inputs (e.g., files of the Dandiset that have changed since), "
            "or `new`, it has no run yet (a new Dandiset, image or version of dandi-validations). "
            "A run counts whatever its outcome."
        ),
    )

    collect_parser = commands.add_parser(
        "collect",
        help=(
            "Collect the capsules of every Dandiset repository. "
            "What cannot be read is named once the table of the others is written, and the command then exits 1."
        ),
    )
    collect_parser.set_defaults(handler=_collect)
    _add_selection_arguments(parser=collect_parser, required=False)
    collect_parser.add_argument(
        "--output",
        dest="output_directory",
        type=pathlib.Path,
        default=pathlib.Path("records"),
        help="Where to write capsules.tsv and capsules.json (default: records).",
    )
    collect_parser.add_argument(
        "--tags",
        dest="by_capsule_tag",
        action="store_true",
        help="Write one table per capsule tag, each in a directory named by the tag.",
    )

    check_parser = commands.add_parser(
        "check-submodules",
        help="Check that every submodule of the Dandiset repositories' main resolves to its branch.",
    )
    check_parser.set_defaults(handler=_check_submodules)
    _add_selection_arguments(parser=check_parser, required=False)
    return parser


def _run(arguments: argparse.Namespace, /) -> int:
    return run_job(
        path=arguments.path,
        dandiset_id=arguments.dandiset_id,
        dandiset_version=arguments.dandiset_version,
        params_key=arguments.params_key,
        force=arguments.force,
        push_to=arguments.push_to,
        main_branch=arguments.main_branch,
        time_limit_minutes=arguments.time_limit_minutes,
        manifest_directory=arguments.manifest_directory,
        dandiset_yaml_url=arguments.dandiset_yaml_url,
        claim_only=arguments.claim_only,
        memory_reserve_gib=arguments.memory_reserve_gib,
    )


def _setup(arguments: argparse.Namespace, /) -> int:
    setup_dandiset(dandiset_id=arguments.dandiset_id, dandiset_folder=arguments.dandiset_folder)
    return 0


def _validate(arguments: argparse.Namespace, /) -> int:
    reserve = arguments.memory_reserve_gib
    if reserve is None:
        reserve = float(os.environ.get(MEMORY_RESERVE_VARIABLE) or 0)
    return validate_dandiset(dandiset_folder=arguments.dandiset_folder, memory_reserve_gib=reserve)


def _list_dandisets(arguments: argparse.Namespace, /) -> int:
    print("\n".join(_dandiset_ids(arguments=arguments)))
    return 0


def _version_code(arguments: argparse.Namespace, /) -> int:
    if arguments.lock is not None:
        versions = versions_from_pixi_lock(arguments.lock.read_text())
        command = arguments.lock.parent / IMAGE_COMMAND
        if not command.is_file():
            message = f"There is no {IMAGE_COMMAND} command beside {arguments.lock}."
            raise VersionCodeError(message)
        versions[IMAGE_COMMAND] = read_image_command_version(command.read_text())
    else:
        text = sys.stdin.read() if str(arguments.versions) == "-" else arguments.versions.read_text()
        report = json.loads(text)
        # An image published before it held the command reports no version of it.
        versions = {**report["validator_versions"], IMAGE_COMMAND: report.get("image_version")}
    print(build_version_code(versions))
    return 0


def _ensure_repositories(arguments: argparse.Namespace, /) -> int:
    # The token is checked before the archive is asked about the selection.
    token = _token()
    outcomes = ensure_repositories(
        dandiset_ids=_dandiset_ids(arguments=arguments),
        token=token,
        codebase_ref=arguments.codebase_ref,
        organization=arguments.organization,
        remote_url_template=arguments.remote_url_template,
        existing_only=arguments.existing_only,
    )
    return 1 if any(is_error(outcome) for outcome in outcomes.values()) else 0


def _dispatch(arguments: argparse.Namespace, /) -> int:
    token = _token()
    identifiers = _dandiset_ids(arguments=arguments, from_organization=True)
    outcomes: dict[str, str] = {}
    if arguments.only is not None:
        # A Dandiset whose change could not be told is not dispatched. The next run tells it again.
        outcomes = find_changes(
            dandiset_ids=identifiers,
            token=token,
            organization=arguments.organization,
            dandiset_version=arguments.dandiset_version,
        )
        identifiers = [dandiset_id for dandiset_id in identifiers if outcomes[dandiset_id] in arguments.only]
    outcomes |= dispatch_validations(
        dandiset_ids=identifiers,
        token=token,
        organization=arguments.organization,
        force=arguments.force,
        dandiset_version=arguments.dandiset_version,
    )
    return 1 if any(is_error(outcome) for outcome in outcomes.values()) else 0


def _collect(arguments: argparse.Namespace, /) -> int:
    try:
        written = collect_capsules(
            dandiset_ids=_dandiset_ids(arguments=arguments, from_organization=True),
            output_directory=arguments.output_directory,
            organization=arguments.organization,
            by_capsule_tag=arguments.by_capsule_tag,
        )
    except IncompleteCollectionError as error:
        # The table of the others is written, and the run fails on what it could not read.
        print("\n".join(str(path) for path in error.written))
        print(error, file=sys.stderr)
        return 1
    print("\n".join(str(path) for path in written))
    return 0


def _check_submodules(arguments: argparse.Namespace, /) -> int:
    problems = check_submodules(
        dandiset_ids=_dandiset_ids(arguments=arguments, from_organization=True),
        organization=arguments.organization,
    )
    lines = [f"{dandiset_id}: {problem}" for dandiset_id, found in problems.items() for problem in found]
    if lines:
        print("\n".join(lines))
    return 1 if lines else 0


def main(argv: list[str] | None = None, /) -> int:
    """
    Run the ``dandi-validations`` command line.

    Parameters
    ----------
    argv : list[str] or None, default=None
        The arguments, if not those of this process.

    Returns
    -------
    int
        The exit code.

    """
    arguments = _build_parser().parse_args(argv)
    logging.basicConfig(level=arguments.verbosity.upper(), format="%(levelname)s %(name)s: %(message)s")
    try:
        exit_code: int = arguments.handler(arguments)
    except (
        DandisetListingError,
        DandisetStepsError,
        ImageNotPublishedError,
        InvalidDandisetError,
        ManifestNotFoundError,
        # A folder that is not a Dandiset's in a capsule, and a Dandiset that cannot be minted.
        generic_stamped_capsule.CapsuleError,
        generic_stamped_capsule.MemoryCapError,
        generic_stamped_capsule.MintError,
        # Steps of a Dandiset's own that are not steps a capsule can run.
        generic_stamped_capsule.SpecError,
        VersionCodeError,
    ) as error:
        # What a caller got wrong, or what the archive does not have or cannot say, is said in one line.
        print(f"error: {error}", file=sys.stderr)
        return 1
    return exit_code
