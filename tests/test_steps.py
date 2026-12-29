"""How a Dandiset's repository adds steps of its own to its capsules, from ``code/`` on its main."""

import pathlib
import shutil
import tomllib

import generic_stamped_capsule
import pytest

from dandi_validations import (
    DandisetStepsError,
    build_specification,
    load_dandiset_steps,
    plan_capsule,
    read_provenance,
    write_specification,
)

from .conftest import EXAMPLES, NOW, claim_capsule

# The example whose repository has steps of its own.
EXAMPLE_CODE_DIRECTORY = EXAMPLES[1].code_directory
PARAMETERS = "pipeline-dandi+validate_desc-default_parameters.json"


def _add_steps(root: pathlib.Path, /) -> None:
    shutil.copytree(EXAMPLE_CODE_DIRECTORY, root / "code")


@pytest.mark.ai_generated
def test_a_repository_without_steps_adds_none(tmp_path: pathlib.Path) -> None:
    assert load_dandiset_steps(tmp_path) is None
    # Code without steps.toml is not steps.
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "notes.py").write_text("")
    assert load_dandiset_steps(tmp_path) is None


@pytest.mark.ai_generated
def test_steps_are_read_with_the_code_they_run(tmp_path: pathlib.Path) -> None:
    _add_steps(tmp_path)

    steps = load_dandiset_steps(tmp_path)

    assert steps is not None
    assert steps.steps == (
        {
            "name": "issues-by-file",
            "command": [
                "python",
                "code/count_issues_by_file.py",
                "derivatives/validation.jsonl",
                "sourcedata/000027",
                "derivatives/issues_by_file.tsv",
            ],
            "inputs": ["derivatives/validation.jsonl"],
            "outputs": ["derivatives/issues_by_file.tsv"],
        },
    )
    assert steps.code == (tmp_path / "code" / "count_issues_by_file.py",)

    # The digest changes with the steps, and with what they run.
    (tmp_path / "code" / "count_issues_by_file.py").write_text("# changed\n")
    changed = load_dandiset_steps(tmp_path)
    assert changed is not None
    assert changed.digest != steps.digest


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("content", "reported"),
    [
        ("[[steps", "is not TOML"),
        ("", "must hold ..steps.. tables"),
        ('[run]\ncommand = "true"\n', "must hold ..steps.. tables"),
        ('steps = ["count"]\n', "Each step"),
    ],
)
def test_steps_that_are_not_steps_are_refused(tmp_path: pathlib.Path, content: str, reported: str) -> None:
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "steps.toml").write_text(content)

    with pytest.raises(DandisetStepsError, match=reported):
        load_dandiset_steps(tmp_path)


@pytest.mark.ai_generated
def test_code_in_directories_is_refused(tmp_path: pathlib.Path) -> None:
    _add_steps(tmp_path)
    (tmp_path / "code" / "helpers").mkdir()

    with pytest.raises(DandisetStepsError, match="must hold files only, which helpers is not"):
        load_dandiset_steps(tmp_path)


@pytest.mark.ai_generated
def test_a_capsule_runs_its_dandisets_steps_after_the_validation(
    tmp_path: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    _add_steps(tmp_path)
    plan = plan_capsule(
        repository_root=tmp_path,
        dandiset_id="000123",
        assets_jsonld=assets_jsonld,
        dandiset_yaml_url=dandiset_yaml_url,
    )
    assert not isinstance(plan, str)
    assert plan.steps is not None
    assert plan.inputs["steps"] == plan.steps.digest

    specification = build_specification(
        plan=plan,
        image="dandi-validation.sif",
        image_digest=None,
        manifest_location="assets.jsonld",
        now=NOW,
    )
    spec_file = write_specification(specification=specification, plan=plan, directory=tmp_path / "operation")

    assert tomllib.loads(spec_file.read_text()) == specification
    assert specification["run"]["code"] == ["run.sh", PARAMETERS, "count_issues_by_file.py"]
    assert [step["name"] for step in specification["steps"]] == ["validate", "issues-by-file"]
    assert sorted(path.name for path in spec_file.parent.iterdir()) == [
        "capsule.toml",
        "count_issues_by_file.py",
        PARAMETERS,
        "run.sh",
    ]
    # Every step records the code as its input, and the Dandiset's own reads the results too.
    spec = generic_stamped_capsule.load_spec(spec_file)
    assert spec.inputs == ["code/run.sh", f"code/{PARAMETERS}", "code/count_issues_by_file.py", "sourcedata/000123"]
    assert spec.operation.steps[1].inputs == ("derivatives/validation.jsonl",)
    assert spec.dataset_description["DandiValidations"]["steps"] == plan.steps.digest


@pytest.mark.ai_generated
def test_code_named_as_a_capsules_own_is_refused(
    tmp_path: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    _add_steps(tmp_path)
    (tmp_path / "code" / "capsule.toml").write_text("")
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

    with pytest.raises(DandisetStepsError, match=r"cannot hold capsule\.toml"):
        write_specification(specification=specification, plan=plan, directory=tmp_path / "operation")


@pytest.mark.ai_generated
def test_a_capsule_is_run_again_when_its_dandisets_steps_change(
    git_repository: pathlib.Path,
    assets_jsonld: bytes,
    dandiset_yaml_url: str,
) -> None:
    def claim() -> pathlib.Path | None:
        capsule = claim_capsule(root=git_repository, assets_jsonld=assets_jsonld, dandiset_yaml_url=dandiset_yaml_url)
        return capsule.path if capsule is not None else None

    def succeed(capsule: pathlib.Path, /) -> None:
        (capsule / "logs").mkdir(exist_ok=True)
        (capsule / "logs" / "run.json").write_text("{}")
        (capsule / "derivatives").mkdir(exist_ok=True)
        (capsule / "derivatives" / "validation.jsonl").write_text("")

    capsule = claim()
    assert capsule is not None
    assert "steps" not in read_provenance(capsule)
    succeed(capsule)
    assert claim() is None

    # Steps added to main are another input, as are steps that change, and steps that are removed.
    _add_steps(git_repository)
    assert claim() == capsule
    added = read_provenance(capsule)["steps"]
    assert (capsule / "code" / "count_issues_by_file.py").is_file()
    succeed(capsule)
    assert claim() is None

    (git_repository / "code" / "count_issues_by_file.py").write_text("# changed\n")
    assert claim() == capsule
    assert read_provenance(capsule)["steps"] != added
    succeed(capsule)

    shutil.rmtree(git_repository / "code")
    assert claim() == capsule
    assert "steps" not in read_provenance(capsule)
    assert not (capsule / "code" / "count_issues_by_file.py").exists()
