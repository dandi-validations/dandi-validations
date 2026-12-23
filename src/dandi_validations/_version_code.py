"""
Form and read version codes, the tags of dandi-validation images (dandi/dandi-archive#2987).

A version code lists the exact versions of the six packages that affect validation results. Each
follows its one-letter code, and they are written one after another, without separators, in a
fixed order, as in ``d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0``. Every version must be a plain
``MAJOR.MINOR.PATCH`` release made of digits and periods. So each letter starts the next entry, and
a code is unambiguous and a valid image tag.

A seventh entry, ``x``, follows them: the version of the image's own ``dandi-validation`` command,
the operation of every capsule, as in ``d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0x0.1.0``. The
convention covers the validators only, and images are never rebuilt, so an image that changes that
command alone would otherwise have no tag of its own. Images published before that command have
six entries, and their codes are still read.

There is one relaxation. A local version segment (everything from ``+``, such as the
``+28.gbec91fa4`` of a dandi-cli installed from a git commit) is dropped rather than rejected, so an
image built from an unreleased commit still gets a code. Its full versions stay recorded in the
image (``/opt/dandi-validation/versions.json``) and in every job's ``logs/container_versions.json``.
Pre-release, dev and post-release versions are still rejected.

A capsule's tag, which names its branch and its directory, is the image's version code followed by
``v`` and the version of dandi-validations that formed it, as in
``d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0x0.1.0v0.20.0``. Capsules formed before version 0.6.0 joined every
entry of their tag with ``-``, as in ``d0.75.0-s0.12.0-n0.7.1-p3.1.0-h4.1.0-b2.1.0-v0.5.0``, and are
still recognized as capsules.
"""

import collections.abc
import re

__all__ = [
    "IMAGE_COMMAND",
    "VersionCodeError",
    "build_capsule_tag",
    "build_version_code",
    "is_capsule_tag",
    "parse_image_command_version",
    "parse_version_code",
    "read_image_command_version",
    "versions_from_pixi_lock",
]

_VALIDATOR_CODES = {
    "dandi": "d",
    "dandischema": "s",
    "nwbinspector": "n",
    "pynwb": "p",
    "hdmf": "h",
    "bids-validator-deno": "b",
}

# The image's own command, whose version ends the code of every image that holds it.
IMAGE_COMMAND = "dandi-validation"
_IMAGE_COMMAND_CODE = "x"

_PLAIN_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_VERSION = r"\d+\.\d+\.\d+"
_VALIDATOR_ENTRIES = [rf"{code}{_VERSION}" for code in _VALIDATOR_CODES.values()]
_VERSION_CODE_RE = re.compile(
    "".join(rf"{code}({_VERSION})" for code in _VALIDATOR_CODES.values()) + rf"(?:{_IMAGE_COMMAND_CODE}({_VERSION}))?",
)
_CODEBASE_ENTRY = rf"v{_VERSION}"
# Capsules formed before version 0.6.0 joined the entries of their tags with "-".
_CAPSULE_TAG_RE = re.compile(
    rf"{''.join(_VALIDATOR_ENTRIES)}(?:{_IMAGE_COMMAND_CODE}{_VERSION})?{_CODEBASE_ENTRY}"
    rf"|{'-'.join([*_VALIDATOR_ENTRIES, _CODEBASE_ENTRY])}",
)


class VersionCodeError(ValueError):
    """Signal a version, or a version code, that does not follow the convention."""


def _semantic_version(version: str, /) -> str:
    """
    Drop the local segment of a version, as in ``0.82.0+28.gbec91fa4`` to ``0.82.0``.

    Parameters
    ----------
    version : str
        The version.

    Returns
    -------
    str
        The version without its local segment.

    """
    return version.split("+", 1)[0]


def build_version_code(versions: collections.abc.Mapping[str, str], /) -> str:
    """
    Form the version code of the six validator packages, and of the image's own command.

    Parameters
    ----------
    versions : collections.abc.Mapping[str, str]
        The version of each package, by distribution name, and of the image's ``dandi-validation``
        command, by its name, for an image that holds it. Other packages are ignored.

    Returns
    -------
    str
        The version code, which ends with the entry of the image's command when its version is given.

    Raises
    ------
    VersionCodeError
        If a package is missing, or a version is not a plain release.

    """
    missing = [name for name in _VALIDATOR_CODES if name not in versions]
    if missing:
        message = f"No version given for {', '.join(missing)}."
        raise VersionCodeError(message)
    codes = dict(_VALIDATOR_CODES)
    if versions.get(IMAGE_COMMAND) is not None:
        codes[IMAGE_COMMAND] = _IMAGE_COMMAND_CODE
    entries = []
    for name, code in codes.items():
        version = _semantic_version(versions[name])
        if not _PLAIN_VERSION_RE.fullmatch(version):
            message = f"{name} {versions[name]} is not a plain MAJOR.MINOR.PATCH release."
            raise VersionCodeError(message)
        entries.append(f"{code}{version}")
    return "".join(entries)


def build_capsule_tag(*, version_code: str, codebase_version: str) -> str:
    """
    Form the tag of a capsule, from its image's version code and the version of dandi-validations.

    Parameters
    ----------
    version_code : str
        The image's version code.
    codebase_version : str
        The version of dandi-validations that forms the capsule.

    Returns
    -------
    str
        The tag, ``<version code>v<codebase version>``.

    Raises
    ------
    VersionCodeError
        If the text is not a version code, or the version of dandi-validations is not a plain release.

    """
    parse_version_code(version_code)
    if not _PLAIN_VERSION_RE.fullmatch(codebase_version):
        message = f"dandi-validations {codebase_version} is not a plain MAJOR.MINOR.PATCH release."
        raise VersionCodeError(message)
    return f"{version_code}v{codebase_version}"


def is_capsule_tag(text: str, /) -> bool:
    """
    Check whether a text is the tag of a capsule.

    Parameters
    ----------
    text : str
        The text, such as a branch name.

    Returns
    -------
    bool
        Whether it is a capsule's tag.

    """
    return _CAPSULE_TAG_RE.fullmatch(text) is not None


def _match_version_code(version_code: str, /) -> re.Match[str]:
    match = _VERSION_CODE_RE.fullmatch(version_code)
    if match is None:
        expected = "".join(f"{code}<MAJOR.MINOR.PATCH>" for code in _VALIDATOR_CODES.values())
        message = (
            f"{version_code!r} is not a version code of the form {expected}, "
            f"with or without {_IMAGE_COMMAND_CODE}<MAJOR.MINOR.PATCH> after it."
        )
        raise VersionCodeError(message)
    return match


def parse_version_code(version_code: str, /) -> dict[str, str]:
    """
    Read the six validator versions from a version code.

    Parameters
    ----------
    version_code : str
        The version code, with or without the entry of the image's own command.

    Returns
    -------
    dict[str, str]
        The version of each package, by distribution name, in the code's order.

    Raises
    ------
    VersionCodeError
        If the text is not a version code.

    """
    *validator_versions, _ = _match_version_code(version_code).groups()
    return dict(zip(_VALIDATOR_CODES, validator_versions, strict=True))


def parse_image_command_version(version_code: str, /) -> str | None:
    """
    Read the version of the image's ``dandi-validation`` command from a version code.

    Parameters
    ----------
    version_code : str
        The version code.

    Returns
    -------
    str or None
        The version, or None for an image published before it held the command.

    Raises
    ------
    VersionCodeError
        If the text is not a version code.

    """
    version: str | None = _match_version_code(version_code).groups()[-1]
    return version


def read_image_command_version(text: str, /) -> str:
    """
    Read the version of the image's ``dandi-validation`` command from its source.

    Parameters
    ----------
    text : str
        The source of the command, ``containers/dandi-validation/dandi-validation``.

    Returns
    -------
    str
        Its ``__version__``.

    Raises
    ------
    VersionCodeError
        If the source does not set one version.

    """
    versions = re.findall(r'^__version__ = "([^"]+)"$', text, flags=re.MULTILINE)
    if len(versions) != 1:
        message = (
            f'Expected one `__version__ = "MAJOR.MINOR.PATCH"` line in the image\'s command, found {len(versions)}.'
        )
        raise VersionCodeError(message)
    return str(versions[0])


def versions_from_pixi_lock(content: str, /) -> dict[str, str]:
    """
    Read the versions of the PyPI packages in a pixi lock.

    Each PyPI package of a lock is an entry ``- pypi: <url>`` followed by indented ``name:`` and
    ``version:`` lines. That is all this reads, so no YAML parser is needed.

    Parameters
    ----------
    content : str
        The text of the lock.

    Returns
    -------
    dict[str, str]
        The version of each PyPI package, by normalized distribution name.

    """
    versions = {}
    name = None
    in_pypi_entry = False
    for line in content.splitlines():
        if line.startswith("- "):
            in_pypi_entry = line.startswith("- pypi: ")
            name = None
            continue
        if not in_pypi_entry:
            continue
        if line.startswith("  name: "):
            name = line.removeprefix("  name: ").strip()
        elif line.startswith("  version: ") and name is not None:
            versions[name] = line.removeprefix("  version: ").strip()
    return versions
