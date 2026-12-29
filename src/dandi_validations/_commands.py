"""
Add the commands of a DANDI Validations capsule to the ``generic-stamped-capsule`` command line.

A capsule's ``code/run.sh`` is two lines, each a recorded operation of the capsule::

    generic-stamped-capsule dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006
    generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000006

``commands`` is the click group behind ``dandi-validations`` there. This package registers it as
an entry point of ``generic_stamped_capsule.commands``, so the framework's executable offers it
wherever this package is installed. Each command says what a capsule does in this package's own
words, and leaves the recorded runs to the framework.
"""

import pathlib

import click

from ._globals import DANDISET_ID_RE
from ._run import MEMORY_RESERVE_VARIABLE, setup_dandiset, validate_dandiset

__all__ = [
    "commands",
]


def _dandiset_id(_context: click.Context, _parameter: click.Parameter, value: str) -> str:
    if not DANDISET_ID_RE.fullmatch(value):
        message = f"{value!r} is not a six-digit Dandiset identifier."
        raise click.BadParameter(message)
    return value


_dandiset_folder_option = click.option(
    "--dandiset-folder",
    "dandiset_folder",
    type=click.Path(path_type=pathlib.Path),
    required=True,
    metavar="FOLDER",
    help="Where the capsule holds the Dandiset: sourcedata/{dandiset_id}, in the capsule.",
)


@click.group(
    name="dandi-validations",
    help="The two operations of a DANDI Validations capsule, which its code/run.sh runs one after the other.",
)
def commands() -> None:
    """Group the commands that DANDI Validations adds to ``generic-stamped-capsule``."""


@commands.command(
    name="setup",
    help=(
        "Mint a Dandiset's dataset in its folder of a capsule, as a recorded run: every asset annexed "
        "with its S3 URL, none downloaded. The first line of a capsule's code/run.sh."
    ),
)
@click.option(
    "--dandiset-id",
    "dandiset_id",
    required=True,
    callback=_dandiset_id,
    metavar="ID",
    help="The six-digit identifier of the Dandiset.",
)
@_dandiset_folder_option
def _setup(*, dandiset_id: str, dandiset_folder: pathlib.Path) -> None:
    setup_dandiset(dandiset_id=dandiset_id, dandiset_folder=dandiset_folder)


@commands.command(
    name="validate",
    help=(
        "Validate a Dandiset's folder of a capsule in the capsule's image, streaming, as a recorded run. "
        "The second line of a capsule's code/run.sh."
    ),
)
@_dandiset_folder_option
@click.option(
    "--reserve",
    "memory_reserve_gib",
    type=float,
    default=0,
    envvar=MEMORY_RESERVE_VARIABLE,
    show_envvar=True,
    metavar="GIB",
    help="Cap the run's memory at the machine's less this many GiB (0 for no cap). A job says so in the environment.",
)
@click.pass_context
def _validate(context: click.Context, /, *, dandiset_folder: pathlib.Path, memory_reserve_gib: float) -> None:
    exit_code = validate_dandiset(dandiset_folder=dandiset_folder, memory_reserve_gib=memory_reserve_gib)
    if exit_code != 0:
        context.exit(exit_code)
