"""
How a run's memory is capped, so that running out of it stops the run rather than the machine.

generic-stamped-capsule caps it, and its own tests show the cap at work. Here, only that a job
refuses a cap the machine cannot give, before it claims anything.
"""

import generic_stamped_capsule
import pytest

from dandi_validations import remote_heads, run_job

from .conftest import EXAMPLE_DANDISET_ID, World


@pytest.mark.ai_generated
def test_a_reserve_of_more_than_the_machine_has_stops_the_job_before_it_claims(world: World) -> None:
    heads = remote_heads(root=world.runner, remote="origin")
    with pytest.raises(generic_stamped_capsule.MemoryCapError, match=r"no more than the 1e\+06 GiB of memory"):
        run_job(
            path=world.runner,
            dandiset_id=EXAMPLE_DANDISET_ID,
            push_to="origin",
            manifest_directory=world.manifest_directory,
            memory_reserve_gib=1e6,
        )
    assert remote_heads(root=world.runner, remote="origin") == heads
