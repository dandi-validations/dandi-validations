"""How a run's memory is capped, so that running out of it stops the run rather than the machine."""

import pathlib
import subprocess
import sys

import pytest

from dandi_validations import MemoryCapError, memory_cap, remote_heads, run_job

from .conftest import EXAMPLE_DANDISET_ID, World

MIB = 1024**2
# Fills a GiB, so that every page of it is held.
NEEDS_A_GIB = "data = b'x' * 1024**3"


@pytest.mark.ai_generated
def test_a_reserve_of_more_than_the_machine_has_stops_the_job_before_it_claims(world: World) -> None:
    heads = remote_heads(root=world.runner, remote="origin")
    with pytest.raises(MemoryCapError, match=r"no more than the 1e\+06 GiB of memory"):
        run_job(
            path=world.runner,
            dandiset_id=EXAMPLE_DANDISET_ID,
            push_to="origin",
            manifest_directory=world.manifest_directory,
            memory_reserve_gib=1e6,
        )
    assert remote_heads(root=world.runner, remote="origin") == heads


@pytest.mark.ai_generated
def test_a_capped_command_that_needs_more_is_stopped_and_counted() -> None:
    # GitHub-hosted runners, where the Unit tests run, can cap memory. Elsewhere this is skipped.
    try:
        with memory_cap(256 * MIB) as cap:
            fits = subprocess.run(
                cap.command(["cat", "/proc/self/cgroup"]),
                capture_output=True,
                text=True,
                check=False,
            )
            needs_more = subprocess.run(
                cap.command([sys.executable, "-c", NEEDS_A_GIB]),
                capture_output=True,
                text=True,
                check=False,
            )
            usage = cap.usage()
            directory: pathlib.Path = cap.directory
    except MemoryCapError as error:
        pytest.skip(f"This machine cannot cap memory: {error}")
    assert fits.returncode == 0, fits.stderr
    assert fits.stdout.strip().endswith(f"/{directory.name}")
    # The kernel stops the command, and only the command: this process goes on.
    assert needs_more.returncode == -9
    assert usage["limit_bytes"] == 256 * MIB
    assert usage["oom_kills"] >= 1
    assert usage["peak_bytes"] is None or usage["peak_bytes"] <= 256 * MIB
    assert not directory.exists()
