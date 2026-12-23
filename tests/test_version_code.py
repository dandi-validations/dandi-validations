import ast
import json
import pathlib
import subprocess
import sys
import tomllib

import pytest

from dandi_validations import (
    VersionCodeError,
    build_capsule_tag,
    build_version_code,
    load_pipeline,
    parse_version_code,
    resolve_digest,
    versions_from_pixi_lock,
)

from .conftest import PACKAGE_DIRECTORY

CONTAINER_DIRECTORY = pathlib.Path(__file__).parents[1] / "containers" / "dandi-validation"
# What runs on the Python of the image, which is not the host's (see pixi.toml).
CAPSULE_CODE_DIRECTORY = PACKAGE_DIRECTORY / "capsule_code"
# What runs on the image's Python: its own versions script, and the scripts of a capsule's steps.
IMAGE_SCRIPTS = [CONTAINER_DIRECTORY / "dandi-validation-versions", *sorted(CAPSULE_CODE_DIRECTORY.glob("*.py"))]
# The operation, which forms the image's version code there, as build_version_code does here.
CHECK_IMAGE_SCRIPT = CAPSULE_CODE_DIRECTORY / "check_image.py"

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
    ["d0.75.0", "d0.75.0+1s0.12.0n0.7.1p3.1.0h4.1.0b2.1.0", "d0.75.0-s0.12.0-n0.7.1-p3.1.0-h4.1.0-b2.1.0", "latest"],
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
    assert pipeline.version_code == build_version_code(versions_from_pixi_lock(lock))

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


def _check_image(*, directory: pathlib.Path, versions: dict, expected: str) -> subprocess.CompletedProcess:
    # The image's versions script, as the step finds it on the image's PATH.
    stand_in = directory / "bin" / "dandi-validation-versions"
    stand_in.parent.mkdir()
    stand_in.write_text(f"#!/bin/sh\ncat <<'EOF'\n{json.dumps({'validator_versions': versions})}\nEOF\n")
    stand_in.chmod(0o755)
    return subprocess.run(
        [sys.executable, str(CHECK_IMAGE_SCRIPT), str(directory / "container_versions.json"), expected],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": f"{stand_in.parent}:/usr/bin:/bin"},
    )


@pytest.mark.ai_generated
def test_the_image_step_forms_the_version_code_as_this_code_does(tmp_path: pathlib.Path) -> None:
    versions = {**VERSIONS, "dandi": "0.75.0+28.gbec91fa4"}

    result = _check_image(directory=tmp_path, versions=versions, expected=build_version_code(VERSIONS))

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"Version code {build_version_code(VERSIONS)}\n"
    # The image's record is kept as the image printed it.
    assert json.loads((tmp_path / "container_versions.json").read_text()) == {"validator_versions": versions}


@pytest.mark.ai_generated
def test_the_image_step_refuses_an_image_of_another_version_code(tmp_path: pathlib.Path) -> None:
    result = _check_image(directory=tmp_path, versions=VERSIONS, expected="d0.0.0s0.0.0n0.0.0p0.0.0h0.0.0b0.0.0")

    assert result.returncode == 1
    assert result.stderr == (
        f"The image's validators make up version code {build_version_code(VERSIONS)}, "
        "not d0.0.0s0.0.0n0.0.0p0.0.0h0.0.0b0.0.0.\n"
    )
    assert (tmp_path / "container_versions.json").is_file()
