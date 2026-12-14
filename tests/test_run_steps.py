"""
Behavior of the steps of a capsule's ``run.sh`` that are written in Python.

They run as ``run.sh`` runs them, as a script, but on the host's Python and without the image.
"""

import gzip
import json
import pathlib
import subprocess
import sys

import pytest

from .conftest import PACKAGE_DIRECTORY, make_asset

RUN_STEPS = PACKAGE_DIRECTORY / "capsule_code" / "run_steps.py"


def _run_step(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(RUN_STEPS), *arguments], capture_output=True, text=True, check=False)


def _write_manifest(*, directory: pathlib.Path, assets: list[dict]) -> pathlib.Path:
    manifest = directory / "assets.jsonld"
    manifest.write_text(json.dumps(assets))
    return manifest


@pytest.mark.ai_generated
@pytest.mark.parametrize(("name", "expected_output"), [("jobs", "8\n"), ("min_severity", "INFO\n")])
def test_parameter_prints_a_value_of_the_parameter_set(tmp_path: pathlib.Path, name: str, expected_output: str) -> None:
    parameters_file = tmp_path / "pipeline-dandi+validate_desc-default_parameters.json"
    parameters_file.write_text(json.dumps({"jobs": 8, "min_severity": "INFO"}))
    step = _run_step("parameter", str(parameters_file), name)
    assert step.returncode == 0
    assert step.stdout == expected_output


@pytest.mark.ai_generated
def test_addurls_records_give_each_asset_its_key_and_its_blob_on_s3(tmp_path: pathlib.Path) -> None:
    assets = [
        make_asset(path="sub-02/sub-02_ses-1.nwb", sha256="b" * 64, size=20),
        make_asset(path="sub-01/sub-01_ses-1.nwb", sha256="c" * 64),
    ]
    manifest = _write_manifest(directory=tmp_path, assets=assets)
    step = _run_step("addurls-records", str(manifest))
    assert step.returncode == 0
    # In the manifest's order, with the size as text and the blob's URL rather than the API's.
    assert json.loads(step.stdout) == [
        {
            "path": "sub-02/sub-02_ses-1.nwb",
            "size": "20",
            "sha256": "b" * 64,
            "url": "https://dandiarchive.s3.amazonaws.com/blobs/abc/def/id-sub-02-sub-02_ses-1.nwb",
        },
        {
            "path": "sub-01/sub-01_ses-1.nwb",
            "size": "10",
            "sha256": "c" * 64,
            "url": "https://dandiarchive.s3.amazonaws.com/blobs/abc/def/id-sub-01-sub-01_ses-1.nwb",
        },
    ]
    counted = _run_step("count-assets", str(manifest))
    assert counted.stdout == "2\n"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "unstreamable",
    [
        # A Zarr asset has no SHA-256 digest.
        make_asset(path="sub-03/sub-03.ome.zarr", sha256=None),
        # An asset that only the API serves has no blob to stream from.
        {**make_asset(path="sub-03/sub-03.nwb"), "contentUrl": ["https://api.dandiarchive.org/api/assets/x/download/"]},
    ],
    ids=["no SHA-256 digest", "no blob on S3"],
)
def test_addurls_records_refuse_an_asset_that_cannot_be_streamed(tmp_path: pathlib.Path, unstreamable: dict) -> None:
    manifest = _write_manifest(directory=tmp_path, assets=[make_asset(path="sub-01/sub-01.nwb"), unstreamable])
    step = _run_step("addurls-records", str(manifest))
    assert step.returncode == 1
    # Nothing reaches `datalad addurls`, which run.sh pipes the records into.
    assert step.stdout == ""
    assert "1 assets have no SHA-256 digest or no blob on S3" in step.stderr
    assert unstreamable["path"] in step.stderr


@pytest.mark.ai_generated
def test_download_reads_a_file_url(tmp_path: pathlib.Path) -> None:
    source = tmp_path / "frozen" / "dandiset.yaml"
    source.parent.mkdir()
    source.write_text("identifier: DANDI:000123\n")
    destination = tmp_path / "dandiset.yaml"
    step = _run_step("download", source.as_uri(), str(destination))
    assert step.returncode == 0
    assert destination.read_text() == "identifier: DANDI:000123\n"


@pytest.mark.ai_generated
def test_gzip_writes_the_same_copy_of_the_same_content(tmp_path: pathlib.Path) -> None:
    results = tmp_path / "validation.jsonl"
    results.write_text('{"id": "NWBI.check_subject_age", "severity": "ERROR"}\n' * 100)
    first, second = tmp_path / "first" / "validation.jsonl.gz", tmp_path / "second" / "validation.jsonl.gz"
    for copy in (first, second):
        copy.parent.mkdir()
        step = _run_step("gzip", str(results), str(copy))
        assert step.returncode == 0
    assert gzip.decompress(first.read_bytes()) == results.read_bytes()
    assert first.read_bytes() == second.read_bytes()
    # Neither the name of the file nor a time is recorded in the gzip header.
    assert first.read_bytes()[3:8] == bytes(5)


@pytest.mark.ai_generated
def test_image_versions_show_what_decides_the_results(tmp_path: pathlib.Path) -> None:
    shown = {
        "validator_versions": {"dandi": "0.82.0"},
        "tool_versions": {"datalad": "1.2.0"},
        "git": "git version 2.51.0",
        "git_annex": "10.20250630",
    }
    versions_file = tmp_path / "versions.json"
    versions_file.write_text(json.dumps({**shown, "python": "3.13.5", "all_distributions": {"dandi": "0.82.0"}}))
    step = _run_step("image-versions", str(versions_file))
    assert step.returncode == 0
    assert json.loads(step.stdout) == shown


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("step_name", "arguments"),
    [
        # run.sh prints that the image has no version record, and goes on.
        ("image-versions", ["{missing}"]),
        ("parameter", ["{missing}", "jobs"]),
        ("count-assets", ["{missing}"]),
        ("download", ["file://{missing}", "{destination}"]),
        ("gzip", ["{missing}", "{destination}"]),
    ],
)
def test_a_step_that_fails_says_why_in_one_line(tmp_path: pathlib.Path, step_name: str, arguments: list[str]) -> None:
    places = {"missing": str(tmp_path / "missing"), "destination": str(tmp_path / "destination")}
    step = _run_step(step_name, *(argument.format(**places) for argument in arguments))
    assert step.returncode == 1
    assert step.stdout == ""
    assert step.stderr.startswith(f"run_steps.py {step_name}: ")
    assert len(step.stderr.splitlines()) == 1
