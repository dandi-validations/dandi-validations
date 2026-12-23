"""
One job, end to end, on a Dandiset as the archive holds it now.

The expected output (see test_expected_output.py) is compared on a frozen copy of the manifest of
one small example, validated with a frozen image. This test runs the same job with the image that
pipeline.json pins, on the current manifest of a public Dandiset, read from S3, whose every file
it streams. It checks what a reader of the Dandiset's repository relies on, since what a live
Dandiset holds cannot be written out here.

It needs Apptainer and the image, and the Dandiset in ``$DANDI_VALIDATIONS_LIVE_DANDISET``.
``scripts/e2e_local.sh DANDISET_ID`` provides all three.
"""

import json
import logging
import os
import pathlib

import pytest

from dandi_validations import capsule_row, load_pipeline, read_provenance, run_job

from .conftest import ENVIRONMENT, World, build_world, git, require_image

LIVE_DANDISET_VARIABLE = "DANDI_VALIDATIONS_LIVE_DANDISET"
# On a GitHub-hosted runner, the job caps the run's memory as the Validate workflow does.
MEMORY_RESERVE_GIB = 2 if os.environ.get("GITHUB_ACTIONS") == "true" else 0


def _check_memory_record(run_record: dict, /) -> None:
    """Check that the run record gives the cap of the run's memory and what it held, where it was capped."""
    if not MEMORY_RESERVE_GIB:
        assert "memory" not in run_record
        return
    memory = run_record["memory"]
    assert memory["oom_kills"] == 0
    assert 0 < (memory["peak_bytes"] or 1) <= memory["limit_bytes"]


def _check_run_records(*, world: World, tag: str, dandiset_id: str) -> None:
    """Check that one run record mints the Dandiset's dataset, one validates it, and one gzips the results."""
    records = git("log", "--format=%s", "--grep=DATALAD RUNCMD", tag, cwd=world.repository).splitlines()
    operation = f"[DATALAD RUNCMD] dandi+validate: dandi validate (streaming) of Dandiset {dandiset_id} (draft)"
    assert records == [
        f"{operation}: gzip",
        operation,
        f"[DATALAD RUNCMD] Mint sourcedata/{dandiset_id} from sourcedata/{dandiset_id}.assets.jsonld",
    ]
    # The validation is the image's own command, so the capsule holds no code for it.
    code = git("ls-tree", "--name-only", f"{tag}:code", cwd=world.repository).splitlines()
    assert [name for name in code if not name.startswith("submitted_")] == [
        "capsule.toml",
        "envs",
        "pipeline-dandi+validate_desc-default_parameters.json",
        "run.sh",
    ]


@pytest.mark.ai_generated
@pytest.mark.container
@pytest.mark.network
def test_a_live_dandiset_validates_end_to_end(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dandiset_id = os.environ.get(LIVE_DANDISET_VARIABLE, "")
    if not dandiset_id:
        pytest.skip(f"Needs a public Dandiset in ${LIVE_DANDISET_VARIABLE}, as scripts/e2e_local.sh provides.")
    require_image()
    world = build_world(tmp_path=tmp_path, monkeypatch=monkeypatch, dandiset_id=dandiset_id)

    def validate() -> int:
        return run_job(
            path=world.runner,
            dandiset_id=dandiset_id,
            push_to="origin",
            time_limit_minutes=60,
            memory_reserve_gib=MEMORY_RESERVE_GIB,
        )

    assert validate() == 0

    pipeline = load_pipeline()
    tag = pipeline.capsule_tag
    name = f"pipeline-dandi+validate_tag-{tag}"
    # main: the derivative dataset, the capsule's submodule pinned to its branch, and a second one in
    # derivatives/latest/, pinned to the run that succeeded.
    pinned = ["160000", "commit", git("rev-parse", tag, cwd=world.repository).strip()]
    assert git("ls-tree", "main", f"derivatives/capsules/{name}", cwd=world.repository).split()[:3] == pinned
    assert git("ls-tree", "main", f"derivatives/latest/{name}", cwd=world.repository).split()[:3] == pinned
    assert f"branch = {tag}" in git("show", "main:.gitmodules", cwd=world.repository)
    main_description = json.loads(git("show", "main:dataset_description.json", cwd=world.repository))
    assert main_description["DatasetType"] == "derivative"

    # The branch named by the capsule's tag: the capsule at its root (a study dataset), its image's
    # registration and its run record.
    files = set(git("ls-tree", "-r", "--name-only", "-z", tag, cwd=world.repository).split("\0"))
    dataset = f"sourcedata/{dandiset_id}"
    assert files >= {
        "code/envs/dandi-validation/image",
        "code/capsule.toml",
        f"sourcedata/{dandiset_id}.assets.jsonld",
        f"sourcedata/{dandiset_id}.files.jsonl",
        f"{dataset}/dandiset.yaml",
    }
    assert files >= {
        "derivatives/validation.jsonl",
        "derivatives/validation.jsonl.gz",
        "derivatives/validation_summary.txt",
    }
    # The validation is a recorded run, with duct's records of it.
    assert files >= {
        "logs/container_versions.json",
        "logs/run.json",
        "logs/run.log",
        "logs/validate/duct_info.json",
    }
    _check_memory_record(json.loads(git("show", f"{tag}:logs/run.json", cwd=world.repository)))
    assert [path for path in files if path.startswith("pipeline-")] == []
    capsule_description = json.loads(git("show", f"{tag}:dataset_description.json", cwd=world.repository))
    assert capsule_description["DatasetType"] == "study"
    _check_run_records(world=world, tag=tag, dandiset_id=dandiset_id)

    # sourcedata/ holds the run's input, the manifest, and the dataset minted from it, with a link
    # to the annexed key of every asset the manifest lists, and of its dandiset.yaml.
    capsule = world.runner / "derivatives" / "capsules" / name
    provenance = read_provenance(capsule)
    manifest_path = f"sourcedata/{dandiset_id}.assets.jsonld"
    assert git("ls-tree", tag, manifest_path, cwd=world.repository).startswith("120000 ")
    entries = git("ls-tree", "-r", "-z", tag, dataset, cwd=world.repository).split("\0")
    links = [entry for entry in entries if entry.startswith("120000 ")]
    manifest = json.loads((capsule / manifest_path).read_text())
    assert len(links) - 1 == len(manifest) == provenance["assets"]
    assert provenance["image"] == pipeline.image_reference
    assert provenance["image_digest"] == ENVIRONMENT["DANDI_VALIDATIONS_IMAGE_DIGEST"]

    # The git-annex branch records where this version of the manifest, and every file validated,
    # downloads from.
    manifest_url = provenance["sourcedata"]["manifest_url"]
    assert "?versionId=" in manifest_url
    recorded = git("log", "--patch", "git-annex", cwd=world.repository)
    blobs = [url for asset in manifest for url in asset["contentUrl"] if "/blobs/" in url]
    assert len(blobs) == len(manifest)
    dandiset_yaml_url = provenance["sourcedata"]["dandiset_yaml_url"]
    assert [url for url in [manifest_url, dandiset_yaml_url, *blobs] if url not in recorded] == []

    # Every file was streamed, whatever the validators then found in it.
    row = capsule_row(capsule)
    assert row["status"] == "successful"
    assert row["files_streamed"] == row["assets"] == len(manifest)
    assert row["files_missing_content"] == 0

    # A second run finds the successful capsule and does nothing.
    with caplog.at_level(logging.INFO):
        assert validate() == 0
    assert "already validated these inputs" in caplog.text
