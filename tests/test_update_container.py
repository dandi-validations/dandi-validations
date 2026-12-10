"""
Behavior of ``scripts/update_container.py``, which prepares the pull request of a new image.

It runs as the Update container workflow runs it, as a script, on a copy of the files it changes.
"""

import json
import pathlib
import shutil
import subprocess
import sys

import pytest

from .conftest import TESTS_DIRECTORY

REPOSITORY_ROOT = TESTS_DIRECTORY.parent
SCRIPT = REPOSITORY_ROOT / "scripts" / "update_container.py"
PREVIOUS = "d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2"
CODE = "d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.0"
PULL_REQUEST_URL = "https://github.com/dandi-validations/dandi-validations/pull/45"
ENTRY = (
    "- Updated hdmf from 6.2.0 to 6.3.0 and bids-validator-deno from 3.0.2 to 3.1.0 in the `dandi-validation` "
    f"image, whose version code is now `{CODE}` ([#45]({PULL_REQUEST_URL}))"
)


def _run(*arguments: str, root: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """Lay out what the script reads and changes, with the version code PREVIOUS pinned."""
    shutil.copyfile(REPOSITORY_ROOT / "CHANGELOG.md", tmp_path / "CHANGELOG.md")
    pipeline_path = tmp_path / "src" / "dandi_validations" / "pipeline.json"
    pipeline_path.parent.mkdir(parents=True)
    pipeline = json.loads((REPOSITORY_ROOT / "src" / "dandi_validations" / "pipeline.json").read_text())
    pipeline["container"]["version"] = PREVIOUS
    pipeline_path.write_text(json.dumps(pipeline, indent=2) + "\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "dandi-validations"\nversion = "0.10.3"\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "README.md").write_text(f"- [`{PREVIOUS}v0.1.0/`](expected_output/{PREVIOUS}v0.1.0)\n")
    return tmp_path


@pytest.mark.ai_generated
def test_validators_are_the_six_of_the_version_code(root: pathlib.Path) -> None:
    result = _run("validators", root=root)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "dandi dandischema nwbinspector pynwb hdmf bids-validator-deno\n"


@pytest.mark.ai_generated
def test_propose_pins_the_code_and_bumps_the_version(root: pathlib.Path) -> None:
    pipeline_path = root / "src" / "dandi_validations" / "pipeline.json"
    expected_pipeline = pipeline_path.read_text().replace(PREVIOUS, CODE)

    result = _run("propose", "--code", CODE, root=root)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0.10.4\n"
    assert pipeline_path.read_text() == expected_pipeline
    assert (root / "pyproject.toml").read_text() == '[project]\nname = "dandi-validations"\nversion = "0.10.4"\n'
    assert (root / "tests" / "README.md").read_text() == f"- [`{CODE}v0.1.0/`](expected_output/{CODE}v0.1.0)\n"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("code", "message"),
    [
        (PREVIOUS, "is the version code pinned now"),
        ("d0.82.0-s0.14.0-n0.7.2-p4.2.0-h6.3.0-b3.1.0", "is not a version code"),
    ],
    ids=["pinned", "malformed"],
)
def test_propose_refuses(root: pathlib.Path, code: str, message: str) -> None:
    before = {path: path.read_text() for path in root.rglob("*") if path.is_file()}
    result = _run("propose", "--code", code, root=root)
    assert result.returncode == 1
    assert message in result.stderr
    assert {path: path.read_text() for path in root.rglob("*") if path.is_file()} == before


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("code", "expected_title"),
    [
        (
            "d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.1.0",
            "Updated bids-validator-deno to 3.1.0 in the dandi-validation image",
        ),
        (CODE, "Updated hdmf to 6.3.0 and bids-validator-deno to 3.1.0 in the dandi-validation image"),
        (
            "d0.82.0s0.15.0n0.7.2p4.3.0h6.3.0b3.0.2",
            "Updated dandischema to 0.15.0, pynwb to 4.3.0 and hdmf to 6.3.0 in the dandi-validation image",
        ),
    ],
    ids=["one", "two", "three"],
)
def test_title_names_what_changed(root: pathlib.Path, code: str, expected_title: str) -> None:
    result = _run("title", "--previous", PREVIOUS, "--code", code, root=root)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{expected_title}\n"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("regenerated", "expected_line"),
    [
        (True, "- Regenerates `tests/expected_output/` with the new image"),
        (False, "- ⚠️ Does **not** regenerate `tests/expected_output/`"),
    ],
    ids=["regenerated", "not regenerated"],
)
def test_body_shows_every_validator(root: pathlib.Path, regenerated: bool, expected_line: str) -> None:
    assert _run("propose", "--code", CODE, root=root).returncode == 0
    flags = ["--regenerated"] if regenerated else []
    result = _run("body", "--previous", PREVIOUS, "--code", CODE, "--run", "https://run", *flags, root=root)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    table = lines[lines.index("| Validator | Pinned now | New |") + 2 :][:6]
    assert table == [
        "| dandi | 0.82.0 | 0.82.0 |",
        "| dandischema | 0.14.0 | 0.14.0 |",
        "| nwbinspector | 0.7.2 | 0.7.2 |",
        "| pynwb | 4.2.0 | 4.2.0 |",
        "| hdmf | 6.2.0 | **6.3.0** |",
        "| bids-validator-deno | 3.0.2 | **3.1.0** |",
    ]
    assert "- Bumps dandi-validations to 0.10.4, which names the new capsules." in lines
    assert [line for line in lines if line.startswith(expected_line)] != []
    assert f"`ghcr.io/dandi-validations/dandi-validation:{CODE}`" in result.stdout


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("changelog", "expected_changelog"),
    [
        (
            "# Changelog\n\n## Upcoming\n\n### 🐛 Bug Fix\n\n- A fix\n\n### 🔩 Dependency Updates\n\n- An update\n",
            (
                "# Changelog\n\n## Upcoming\n\n### 🐛 Bug Fix\n\n- A fix\n\n### 🔩 Dependency Updates\n\n- An update\n"
                f"{ENTRY}\n"
            ),
        ),
        (
            "# Changelog\n\n## Upcoming\n\n### 🔩 Dependency Updates\n\n- An update\n\n### 🏠 Internal\n\n- A change\n",
            (
                f"# Changelog\n\n## Upcoming\n\n### 🔩 Dependency Updates\n\n- An update\n{ENTRY}\n\n"
                "### 🏠 Internal\n\n- A change\n"
            ),
        ),
        (
            "# Changelog\n\n## Upcoming\n\n### 🐛 Bug Fix\n\n- A fix\n\n## v0.1.0\n\n- The first release\n",
            (
                f"# Changelog\n\n## Upcoming\n\n### 🐛 Bug Fix\n\n- A fix\n\n### 🔩 Dependency Updates\n\n{ENTRY}\n\n"
                "## v0.1.0\n\n- The first release\n"
            ),
        ),
        (
            "# Changelog\n\n## v0.1.0\n\n- The first release\n",
            f"# Changelog\n\n## Upcoming\n\n### 🔩 Dependency Updates\n\n{ENTRY}\n\n## v0.1.0\n\n- The first release\n",
        ),
        (
            "# Changelog\n",
            f"# Changelog\n\n## Upcoming\n\n### 🔩 Dependency Updates\n\n{ENTRY}\n",
        ),
    ],
    ids=["last subsection", "middle subsection", "no subsection", "no upcoming section", "empty"],
)
def test_changelog_entry_goes_under_dependency_updates(
    root: pathlib.Path,
    changelog: str,
    expected_changelog: str,
) -> None:
    (root / "CHANGELOG.md").write_text(changelog)
    result = _run("changelog", "--previous", PREVIOUS, "--code", CODE, "--pull", PULL_REQUEST_URL, root=root)
    assert result.returncode == 0, result.stderr
    assert (root / "CHANGELOG.md").read_text() == expected_changelog


@pytest.mark.ai_generated
def test_changelog_needs_the_url_of_a_pull_request(root: pathlib.Path) -> None:
    before = (root / "CHANGELOG.md").read_text()
    url = "https://github.com/dandi-validations/dandi-validations/issues/2"
    result = _run("changelog", "--previous", PREVIOUS, "--code", CODE, "--pull", url, root=root)
    assert result.returncode == 1
    assert "is not the URL of a pull request" in result.stderr
    assert (root / "CHANGELOG.md").read_text() == before
