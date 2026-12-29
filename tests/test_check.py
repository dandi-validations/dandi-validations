"""
How the check of main's submodules reads a Dandiset repository, on the example Dandiset.

The example is Dandiset 000006 (see tests/README.md). Its repository is a local stand-in for GitHub.
"""

import collections.abc

import generic_stamped_capsule
import pytest

from dandi_validations import Capsule, check_submodules, load_pipeline, pin_capsule, run_job

from .conftest import EXAMPLE_DANDISET_ID, NOW, World, git

REPOSITORY_URL = f"https://github.com/dandi-validations/{EXAMPLE_DANDISET_ID}"
# The object ID of git's empty tree.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _validate(world: World, /) -> Capsule:
    """Claim the example's capsule and record a successful run, which main pins twice."""
    run_job(
        path=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        push_to="origin",
        manifest_directory=world.manifest_directory,
        claim_only=True,
        now=NOW,
    )
    pipeline = load_pipeline()
    capsule = Capsule(
        repository_root=world.runner,
        dandiset_id=EXAMPLE_DANDISET_ID,
        pipeline_name=pipeline.name,
        tag=pipeline.capsule_tag,
    )
    capsule.derivatives_directory.mkdir()
    (capsule.derivatives_directory / "validation.jsonl").write_text("")
    generic_stamped_capsule.commit(root=capsule.path, paths=["."], message="Record")
    generic_stamped_capsule.push(root=capsule.path, remote="origin")
    pin_capsule(main_root=world.runner, capsule=capsule, message="Record", push_to="origin", main_branch="main")
    return capsule


def _latest_path(capsule: Capsule, /) -> str:
    return f"derivatives/latest/{capsule.name}"


def _pinned(*, world: World, path: str) -> str:
    return git("rev-parse", f"main:{path}", cwd=world.repository).strip()


def _push_main(world: World, /) -> None:
    git("commit", "--quiet", "--all", "-m", "Edit .gitmodules", cwd=world.runner)
    git("push", "--quiet", "origin", "HEAD:refs/heads/main", cwd=world.runner)


def _delete_branch(*, world: World, capsule: Capsule) -> list[str]:
    git("push", "--quiet", "origin", f":refs/heads/{capsule.tag}", cwd=world.runner)
    return [
        f"{path} follows branch {capsule.tag}, which {REPOSITORY_URL} no longer has"
        for path in (capsule.submodule_path, _latest_path(capsule))
    ]


def _rewrite_branch(*, world: World, capsule: Capsule) -> list[str]:
    unrelated = git("commit-tree", EMPTY_TREE, "-m", "Unrelated", cwd=world.runner).strip()
    git("push", "--quiet", "--force", "origin", f"{unrelated}:refs/heads/{capsule.tag}", cwd=world.runner)
    return [
        f"{path} pins {_pinned(world=world, path=path)}, which branch {capsule.tag} of {REPOSITORY_URL} does not hold"
        for path in (capsule.submodule_path, _latest_path(capsule))
    ]


def _drop_branch_setting(*, world: World, capsule: Capsule) -> list[str]:
    git("config", "-f", ".gitmodules", "--unset", f"submodule.{capsule.name}.branch", cwd=world.runner)
    _push_main(world)
    return [f"{capsule.submodule_path} names no branch in .gitmodules"]


def _unregister_latest(*, world: World, capsule: Capsule) -> list[str]:
    section = f"submodule.{_latest_path(capsule)}"
    git("config", "-f", ".gitmodules", "--remove-section", section, cwd=world.runner)
    _push_main(world)
    return [f"{_latest_path(capsule)} has no URL in .gitmodules"]


@pytest.mark.ai_generated
def test_submodules_that_resolve_report_nothing(world: World) -> None:
    _validate(world)
    assert check_submodules(dandiset_ids=[EXAMPLE_DANDISET_ID]) == {EXAMPLE_DANDISET_ID: []}


@pytest.mark.ai_generated
def test_a_submodule_resolves_to_an_earlier_commit_of_its_branch(world: World) -> None:
    capsule = _validate(world)
    # A later commit of the branch, which main does not pin.
    git("commit", "--quiet", "--allow-empty", "-m", "A later run", cwd=capsule.path)
    git("push", "--quiet", "origin", capsule.tag, cwd=capsule.path)
    assert _pinned(world=world, path=capsule.submodule_path) != git("rev-parse", capsule.tag, cwd=world.repository)

    assert check_submodules(dandiset_ids=[EXAMPLE_DANDISET_ID]) == {EXAMPLE_DANDISET_ID: []}


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "breakage",
    [_delete_branch, _rewrite_branch, _drop_branch_setting, _unregister_latest],
    ids=["deleted branch", "rewritten branch", "no branch setting", "not registered"],
)
def test_submodules_that_do_not_resolve_are_reported(
    world: World,
    breakage: collections.abc.Callable[..., list[str]],
) -> None:
    capsule = _validate(world)
    expected = breakage(world=world, capsule=capsule)
    assert check_submodules(dandiset_ids=[EXAMPLE_DANDISET_ID]) == {EXAMPLE_DANDISET_ID: expected}


@pytest.mark.ai_generated
@pytest.mark.usefixtures("world")
def test_a_repository_without_submodules_resolves() -> None:
    assert check_submodules(dandiset_ids=[EXAMPLE_DANDISET_ID]) == {EXAMPLE_DANDISET_ID: []}


@pytest.mark.ai_generated
def test_a_repository_that_cannot_be_cloned_is_reported_without_stopping_the_others(world: World) -> None:
    _validate(world)
    problems = check_submodules(dandiset_ids=["999999", EXAMPLE_DANDISET_ID])
    assert list(problems) == ["999999", EXAMPLE_DANDISET_ID]
    (problem,) = problems["999999"]
    assert problem.startswith("https://github.com/dandi-validations/999999 cannot be cloned (")
    assert problems[EXAMPLE_DANDISET_ID] == []
