"""
Read the steps that a Dandiset's repository adds to its capsules.

Every capsule validates its Dandiset with the image's ``dandi-validation`` command, which needs no
code in the capsule. A Dandiset whose results call for more holds it in ``code/`` on its
repository's ``main``::

    code/
    ├── steps.toml          ← the steps, each a command in the image, in the order they run
    └── count_issues.py     ← what they run

``steps.toml`` holds ``[[steps]]`` tables as generic-stamped-capsule reads them (``name``,
``command``, ``inputs``, ``outputs``, ``exit_codes``, ``creates``). They run after the validation,
each as a recorded run of its own, so they can read ``derivatives/validation.jsonl``. Every other
file of ``code/`` is copied into each capsule's ``code/``, where the steps find it, and is recorded
as an input of the run.
"""

import dataclasses
import hashlib
import pathlib
import tomllib

__all__ = [
    "STEPS_DIRECTORY",
    "STEPS_FILE",
    "DandisetSteps",
    "DandisetStepsError",
    "load_dandiset_steps",
]

STEPS_DIRECTORY = "code"
STEPS_FILE = "steps.toml"


class DandisetStepsError(ValueError):
    """Signal steps of a Dandiset's repository that cannot be added to its capsules."""


@dataclasses.dataclass(frozen=True)
class DandisetSteps:
    """
    Hold the steps that a Dandiset's repository adds to its capsules.

    Attributes
    ----------
    steps : tuple[dict, ...]
        The steps, as the ``[[steps]]`` tables of a capsule's specification.
    code : tuple[pathlib.Path, ...]
        The files they run, which each capsule holds in its ``code/``.
    digest : str
        The SHA-256 of the steps and of those files, which changes when any of them does.

    """

    steps: tuple[dict, ...]
    code: tuple[pathlib.Path, ...]
    digest: str


def load_dandiset_steps(main_root: pathlib.Path, /) -> DandisetSteps | None:
    """
    Read the steps that a Dandiset's repository adds to its capsules, from a clone of its main.

    Parameters
    ----------
    main_root : pathlib.Path
        The root of the clone of main.

    Returns
    -------
    DandisetSteps or None
        The steps, or None for a repository that adds none.

    Raises
    ------
    DandisetStepsError
        If ``code/steps.toml`` is not TOML, holds no ``[[steps]]`` or holds anything else, or if
        ``code/`` holds a directory, since a capsule's ``code/`` is flat.

    """
    directory = main_root / STEPS_DIRECTORY
    steps_file = directory / STEPS_FILE
    if not steps_file.is_file():
        return None
    where = f"{STEPS_DIRECTORY}/{STEPS_FILE}"
    try:
        document = tomllib.loads(steps_file.read_text())
    except tomllib.TOMLDecodeError as error:
        message = f"{where} is not TOML: {error}"
        raise DandisetStepsError(message) from error
    steps = document.get("steps")
    if set(document) != {"steps"} or not isinstance(steps, list) or not steps:
        message = f"{where} must hold [[steps]] tables, and nothing else."
        raise DandisetStepsError(message)
    if not all(isinstance(step, dict) for step in steps):
        message = f"Each step of {where} is a [[steps]] table."
        raise DandisetStepsError(message)

    code = sorted(path for path in directory.iterdir() if path != steps_file)
    nested = [path.name for path in code if not path.is_file()]
    if nested:
        message = f"{STEPS_DIRECTORY}/ must hold files only, which {', '.join(nested)} is not."
        raise DandisetStepsError(message)
    digest = hashlib.sha256(steps_file.read_bytes())
    for path in code:
        digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return DandisetSteps(steps=tuple(steps), code=tuple(code), digest=digest.hexdigest())
