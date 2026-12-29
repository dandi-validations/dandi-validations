"""
How the image's ``dandi-validation`` command, the operation of every capsule, validates a Dandiset.

It runs here outside the image, in a capsule's layout, with stand-ins on its PATH for the image's
versions script and for ``dandi``, and a stand-in for the two functions of dandi that summarize
the results.
"""

import ast
import json
import pathlib
import subprocess
import sys
import textwrap

import pytest

from dandi_validations import build_specification, build_version_code, plan_capsule, read_image_command_version

from .conftest import NOW

IMAGE_COMMAND = pathlib.Path(__file__).parents[1] / "containers" / "dandi-validation" / "dandi-validation"
COMMAND_VERSION = read_image_command_version(IMAGE_COMMAND.read_text())
VALIDATOR_VERSIONS = {
    "dandi": "0.75.0+28.gbec91fa4",
    "dandischema": "0.12.0",
    "nwbinspector": "0.7.1",
    "pynwb": "3.1.0",
    "hdmf": "4.1.0",
    "bids-validator-deno": "2.1.0",
}
# The image's tag, as this code forms it from the same versions.
IMAGE_TAG = build_version_code({**VALIDATOR_VERSIONS, "dandi-validation": COMMAND_VERSION})
PARAMETERS = {"missing_file_content": "stream", "jobs": 8, "min_severity": "INFO"}
RESULTS = '{"id": "A", "severity": "ERROR"}\n{"id": "B", "severity": "HINT"}\n'


def _write_executable(*, path: pathlib.Path, script: str) -> None:
    path.write_text(f"#!{sys.executable}\n{textwrap.dedent(script)}")
    path.chmod(0o755)


@pytest.fixture
def capsule(tmp_path: pathlib.Path) -> pathlib.Path:
    """
    Lay out what the command finds in a capsule and in the image.

    Returns
    -------
    pathlib.Path
        The capsule's directory, beside the stand-ins.

    """
    capsule_directory = tmp_path / "capsule"
    (capsule_directory / "code").mkdir(parents=True)
    (capsule_directory / "code" / "parameters.json").write_text(json.dumps(PARAMETERS))
    (capsule_directory / "sourcedata" / "000123").mkdir(parents=True)

    executables = tmp_path / "bin"
    executables.mkdir()
    report = {"validator_versions": VALIDATOR_VERSIONS, "image_version": COMMAND_VERSION}
    _write_executable(
        path=executables / "dandi-validation-versions",
        script=f"print({json.dumps(json.dumps(report))})",
    )
    # dandi validate, which writes its results unless told not to, and exits as told.
    _write_executable(
        path=executables / "dandi",
        script=f"""
        import json, os, pathlib, sys
        pathlib.Path("dandi_arguments.json").write_text(json.dumps(sys.argv[1:]))
        if os.environ.get("STAND_IN_WRITES_RESULTS", "1") == "1":
            pathlib.Path(sys.argv[sys.argv.index("--output") + 1]).write_text({RESULTS!r})
        sys.exit(int(os.environ.get("STAND_IN_EXIT_CODE", "0")))
        """,
    )
    package = tmp_path / "packages" / "dandi"
    (package / "cli").mkdir(parents=True)
    (package / "validate").mkdir()
    (package / "cli" / "cmd_validate.py").write_text(
        "def _print_summary(results, out):\n"
        '    print("\\n--- Validation Summary ---", file=out)\n'
        '    print(f"Total issues: {len(results)}", file=out)\n',
    )
    (package / "validate" / "_io.py").write_text(
        "def load_validation_jsonl(paths):\n"
        "    return [line for path in paths for line in open(path).read().splitlines()]\n",
    )
    return capsule_directory


def _run(capsule: pathlib.Path, /, *, tag: str = IMAGE_TAG, **environment: str) -> subprocess.CompletedProcess:
    stand_ins = capsule.parent
    return subprocess.run(
        [sys.executable, str(IMAGE_COMMAND), "run", "000123", "--parameters", "code/parameters.json", "--tag", tag],
        cwd=capsule,
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{stand_ins / 'bin'}:/usr/bin:/bin",
            "PYTHONPATH": str(stand_ins / "packages"),
            **environment,
        },
    )


@pytest.mark.ai_generated
def test_the_command_checks_the_image_validates_and_summarizes(capsule: pathlib.Path) -> None:
    result = _run(capsule)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"dandi-validation image {IMAGE_TAG}", "dandi validate exited with 0"]
    # The image's record is kept as the image printed it.
    assert json.loads((capsule / "logs" / "container_versions.json").read_text()) == {
        "validator_versions": VALIDATOR_VERSIONS,
        "image_version": COMMAND_VERSION,
    }
    assert json.loads((capsule / "dandi_arguments.json").read_text()) == [
        "validate",
        "--missing-file-content=stream",
        "--jobs",
        "8",
        "--min-severity",
        "INFO",
        "--format",
        "json_lines",
        "--output",
        "derivatives/validation.jsonl",
        "--summary",
        "sourcedata/000123",
    ]
    assert (capsule / "derivatives" / "validation.jsonl").read_text() == RESULTS
    assert (capsule / "derivatives" / "validation_summary.txt").read_text() == (
        "--- Validation Summary ---\nTotal issues: 2\n"
    )


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("dandi_exit_code", "writes_results", "exit_code", "summarized"),
    [
        # dandi validate exits 1 whenever it reports an error, which is a completed validation.
        (1, True, 0, True),
        # It writes its results only once it went through every file.
        (1, False, 1, False),
        (0, False, 1, False),
        (2, True, 2, False),
    ],
)
def test_a_validation_completed_when_its_results_are_written(
    capsule: pathlib.Path,
    *,
    dandi_exit_code: int,
    writes_results: bool,
    exit_code: int,
    summarized: bool,
) -> None:
    result = _run(
        capsule,
        STAND_IN_EXIT_CODE=str(dandi_exit_code),
        STAND_IN_WRITES_RESULTS=str(int(writes_results)),
    )

    assert result.returncode == exit_code
    assert f"dandi validate exited with {dandi_exit_code}" in result.stdout
    assert (capsule / "derivatives" / "validation_summary.txt").exists() == summarized
    assert ("did not complete" in result.stderr) == (not summarized)


@pytest.mark.ai_generated
def test_the_command_refuses_to_run_in_another_image(capsule: pathlib.Path) -> None:
    other = IMAGE_TAG.replace(f"x{COMMAND_VERSION}", "x9.9.9")

    result = _run(capsule, tag=other)

    assert result.returncode == 1
    assert result.stderr == f"This image is {IMAGE_TAG}, not {other}.\n"
    # The image's software is recorded all the same, and nothing is validated.
    assert (capsule / "logs" / "container_versions.json").is_file()
    assert not (capsule / "dandi_arguments.json").exists()


@pytest.mark.ai_generated
def test_a_capsule_calls_the_command_for_what_it_writes(
    tmp_path: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    plan = plan_capsule(
        repository_root=tmp_path,
        dandiset_id="000123",
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    assert not isinstance(plan, str)
    specification = build_specification(
        plan=plan,
        image="dandi-validation.sif",
        image_digest=None,
        manifest_location="assets.jsonld",
        now=NOW,
    )

    # Where the command writes is its own to say, and a capsule's specification names the same.
    assignments = {
        ast.unparse(node.targets[0]): ast.literal_eval(node.value)
        for node in ast.parse(IMAGE_COMMAND.read_text()).body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
    }
    (step,) = specification["steps"]
    assert step["outputs"] == [assignments["VERSIONS"], assignments["RESULTS"], assignments["SUMMARY"]]
    assert specification["run"]["gzip"] == [assignments["RESULTS"]]
    assert step["command"][:3] == ["dandi-validation", "run", "000123"]
    assert plan.capsule.source_dataset_directory == plan.capsule.path / assignments["SOURCEDATA"] / "000123"
