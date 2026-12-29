import ast
import json
import pathlib
import tomllib

import pytest

from dandi_validations import (
    VersionCodeError,
    build_capsule_tag,
    build_version_code,
    load_pipeline,
    parse_image_command_version,
    parse_version_code,
    read_image_command_version,
    resolve_digest,
    versions_from_pixi_lock,
)

from .conftest import PACKAGE_DIRECTORY

CONTAINER_DIRECTORY = pathlib.Path(__file__).parents[1] / "containers" / "dandi-validation"
# What runs on the Python of the image, which is not the host's (see pixi.toml): its command, the
# operation of every capsule, and its versions script.
IMAGE_COMMAND = CONTAINER_DIRECTORY / "dandi-validation"
IMAGE_SCRIPTS = [IMAGE_COMMAND, CONTAINER_DIRECTORY / "dandi-validation-versions"]

VERSIONS = {
    "dandi": "0.75.0",
    "dandischema": "0.12.0",
    "nwbinspector": "0.7.1",
    "pynwb": "3.1.0",
    "hdmf": "4.1.0",
    "bids-validator-deno": "2.1.0",
}


@pytest.mark.ai_generated
def test_build_and_parse_the_example_of_the_convention() -> None:
    assert build_version_code(VERSIONS) == "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0"
    assert parse_version_code("d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0") == VERSIONS
    # An image published before it held its own command has no entry for it.
    assert parse_image_command_version("d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0") is None


@pytest.mark.ai_generated
def test_the_version_of_the_images_own_command_ends_the_code() -> None:
    code = build_version_code({**VERSIONS, "dandi-validation": "0.1.0"})

    assert code == "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0x0.1.0"
    # The validators are read as from any code, and the command's version apart from them.
    assert parse_version_code(code) == VERSIONS
    assert parse_image_command_version(code) == "0.1.0"
    assert build_capsule_tag(version_code=code, codebase_version="0.20.0") == f"{code}v0.20.0"
    with pytest.raises(VersionCodeError, match=r"dandi-validation 0\.1\.0rc1 is not a plain"):
        build_version_code({**VERSIONS, "dandi-validation": "0.1.0rc1"})


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("source", "reported"),
    [("", "found 0"), ('__version__ = "0.1.0"\n__version__ = "0.2.0"\n', "found 2")],
)
def test_a_command_without_one_version_is_refused(source: str, reported: str) -> None:
    with pytest.raises(VersionCodeError, match=reported):
        read_image_command_version(source)


@pytest.mark.ai_generated
def test_order_does_not_depend_on_the_mapping() -> None:
    assert build_version_code(dict(reversed(VERSIONS.items()))) == build_version_code(VERSIONS)


@pytest.mark.ai_generated
def test_local_segment_is_dropped() -> None:
    code = build_version_code({**VERSIONS, "dandi": "0.82.0+28.gbec91fa4"})
    assert code.startswith("d0.82.0s0.12.0n")


@pytest.mark.ai_generated
@pytest.mark.parametrize("version", ["1.0rc1", "1.0.0rc1", "0.83.0.dev3+g123", "1.0.0.post1", "1.0", "1.0.0.0"])
def test_other_versions_are_rejected(version: str) -> None:
    with pytest.raises(VersionCodeError, match="pynwb"):
        build_version_code({**VERSIONS, "pynwb": version})


@pytest.mark.ai_generated
def test_missing_version() -> None:
    with pytest.raises(VersionCodeError, match="hdmf"):
        build_version_code({name: version for name, version in VERSIONS.items() if name != "hdmf"})


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "code",
    [
        "d0.75.0",
        "d0.75.0+1s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0",
        "d0.75.0-s0.12.0-n0.7.1-p3.1.0-h4.1.0-b2.1.0",
        "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0x0.1",
        "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0x0.1.0x0.2.0",
        "latest",
    ],
)
def test_malformed_version_code(code: str) -> None:
    with pytest.raises(VersionCodeError, match="is not a version code"):
        parse_version_code(code)


@pytest.mark.ai_generated
def test_capsule_tag_appends_the_codebase_version() -> None:
    code = "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0"
    assert build_capsule_tag(version_code=code, codebase_version="0.2.0") == f"{code}v0.2.0"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("version_code", "codebase_version", "message"),
    [
        ("d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0", "0.2.0.dev1", "dandi-validations"),
        ("d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0", "0.2.0+g123", "dandi-validations"),
        ("d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0", "v0.2.0", "dandi-validations"),
        ("latest", "0.2.0", "is not a version code"),
    ],
)
def test_malformed_capsule_tag(version_code: str, codebase_version: str, message: str) -> None:
    with pytest.raises(VersionCodeError, match=message):
        build_capsule_tag(version_code=version_code, codebase_version=codebase_version)


@pytest.mark.ai_generated
def test_pipeline_tag_names_this_codebase_version() -> None:
    pipeline = load_pipeline()
    project = tomllib.loads((pathlib.Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert pipeline.capsule_tag == f"{pipeline.version_code}v{project['version']}"


@pytest.mark.ai_generated
def test_codebase_version_can_be_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DANDI_VALIDATIONS_CODEBASE_VERSION", "0.1.0")
    pipeline = load_pipeline()
    assert pipeline.capsule_tag == f"{pipeline.version_code}v0.1.0"


@pytest.mark.ai_generated
def test_version_code_can_be_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "d0.75.0s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0"
    monkeypatch.setenv("DANDI_VALIDATIONS_VERSION_CODE", code)
    pipeline = load_pipeline()
    assert pipeline.version_code == code
    assert pipeline.image_reference == f"{pipeline.container_image}:{code}"
    assert pipeline.capsule_tag.startswith(f"{code}v")


@pytest.mark.ai_generated
def test_versions_from_pixi_lock() -> None:
    lock = (
        "packages:\n"
        "- conda: https://conda.anaconda.org/conda-forge/linux-64/python-3.13.18-h_0.conda\n"
        "  sha256: abc\n"
        "- pypi: git+https://github.com/dandi/dandi-cli?rev=bec91fa#bec91fa\n"
        "  name: dandi\n"
        "  version: 0.82.0+28.gbec91fa4\n"
        "  requires_dist:\n"
        "  - name: not-a-package\n"
        "- pypi: https://files.pythonhosted.org/packages/pynwb-4.2.0-py3-none-any.whl\n"
        "  name: pynwb\n"
        "  version: 4.2.0\n"
    )
    assert versions_from_pixi_lock(lock) == {"dandi": "0.82.0+28.gbec91fa4", "pynwb": "4.2.0"}


@pytest.mark.ai_generated
def test_pipeline_pins_match_the_locked_image() -> None:
    """Check that pipeline.json names the image that containers/dandi-validation builds."""
    pipeline = load_pipeline()
    lock = (CONTAINER_DIRECTORY / "pixi.lock").read_text()
    command_version = read_image_command_version(IMAGE_COMMAND.read_text())
    locked = {**versions_from_pixi_lock(lock), "dandi-validation": command_version}
    assert pipeline.version_code == build_version_code(locked)
    assert parse_image_command_version(pipeline.version_code) == command_version

    manifest = tomllib.loads((CONTAINER_DIRECTORY / "pixi.toml").read_text())
    dandi = manifest["pypi-dependencies"]["dandi"]
    assert dandi["git"] == pipeline.dandi_cli_repository
    assert dandi["rev"] == pipeline.dandi_cli_commit
    pins = json.loads((PACKAGE_DIRECTORY / "pipeline.json").read_text())
    assert pins["container"]["image"].endswith("/dandi-validation")


@pytest.mark.ai_generated
def test_image_reports_the_validators_of_the_version_code() -> None:
    """Check that the image's versions script lists the packages that make up a version code."""
    script = ast.parse((CONTAINER_DIRECTORY / "dandi-validation-versions").read_text())
    validators = next(
        ast.literal_eval(node.value)
        for node in script.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "VALIDATORS"
    )
    assert validators == tuple(parse_version_code(load_pipeline().version_code))


@pytest.mark.ai_generated
def test_code_that_runs_in_the_image_parses_on_its_python() -> None:
    """Check that the code that runs inside the image uses no syntax newer than the image's Python."""
    manifest = tomllib.loads((CONTAINER_DIRECTORY / "pixi.toml").read_text())
    major, minor = manifest["dependencies"]["python"].split(".")[:2]
    for script in IMAGE_SCRIPTS:
        ast.parse(script.read_text(), filename=str(script), feature_version=(int(major), int(minor)))


@pytest.mark.ai_generated
@pytest.mark.network
def test_resolve_digest_from_ghcr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DANDI_VALIDATIONS_IMAGE_DIGEST", raising=False)
    # The pixi base image of the Dockerfile, pinned there by this digest.
    dockerfile = (CONTAINER_DIRECTORY / "Dockerfile").read_text()
    reference = next(line.split()[1] for line in dockerfile.splitlines() if line.startswith("FROM ghcr.io/"))
    image_and_tag, digest = reference.split("@")
    image, tag = image_and_tag.rsplit(":", 1)
    assert resolve_digest(image=image, tag=tag) == digest
    assert resolve_digest(image="ghcr.io/dandi-validations/no-such-image", tag="latest") is None
