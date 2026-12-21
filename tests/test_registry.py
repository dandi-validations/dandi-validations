"""How a job waits for an image that is pinned but not published yet."""

import pytest

import dandi_validations._registry
import dandi_validations._run
from dandi_validations import ImageNotPublishedError, remote_heads, run_job, wait_for_image

from .conftest import EXAMPLE_DANDISET_ID, World

IMAGE = "ghcr.io/dandi-validations/dandi-validation"


@pytest.mark.ai_generated
def test_waiting_ends_once_the_image_is_published(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [None, None, "sha256:0"]
    waits: list[float] = []
    monkeypatch.setattr(dandi_validations._registry, "resolve_digest", lambda **_: answers.pop(0))
    monkeypatch.setattr(dandi_validations._registry.time, "sleep", waits.append)
    wait_for_image(image=IMAGE, tag="sif-new", timeout_seconds=600)
    assert answers == []
    assert waits == [30.0, 30.0]


@pytest.mark.ai_generated
def test_a_job_whose_image_is_not_published_stops_before_it_claims(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def not_published(*, image: str, tag: str) -> None:
        asked.append(f"{image}:{tag}")

    monkeypatch.setattr(dandi_validations._registry, "resolve_digest", not_published)
    monkeypatch.setattr(dandi_validations._run, "_IMAGE_WAIT_SECONDS", 0)
    heads = remote_heads(root=world.runner, remote="origin")
    with pytest.raises(ImageNotPublishedError, match="could not be found in its registry"):
        run_job(
            path=world.runner,
            dandiset_id=EXAMPLE_DANDISET_ID,
            push_to="origin",
            manifest_directory=world.manifest_directory,
        )
    assert len(asked) == 1
    assert asked[0].startswith(f"{IMAGE}:sif-d")
    assert remote_heads(root=world.runner, remote="origin") == heads
