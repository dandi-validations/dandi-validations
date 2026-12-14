"""
Telling which Dandisets hold what their capsule has not validated, before any job starts.

A stand-in for the archive's S3 bucket keeps every version of each manifest, as the bucket does, and
a stand-in for GitHub serves the ``dataset_description.json`` that ``prepare_capsule`` writes, as the
capsule's branch holds it.
"""

import hashlib
import importlib.metadata
import json
import os
import pathlib
import subprocess
import urllib.parse

import pytest
import requests
import yaml

from dandi_validations import GitHub, PrepareResult, capsule_status, find_changes, prepare_capsule

from .conftest import TESTS_DIRECTORY, make_asset

DANDISET_ID = "000123"
BUCKET_URL = "https://dandiarchive.s3.amazonaws.com"
DANDISET_YAML_URL = f"{BUCKET_URL}/dandisets/{DANDISET_ID}/draft/dandiset.yaml?versionId=y1"
TOKEN = "github_pat_" + "0" * 36
# The command line, as the `dandi-validations` command runs it.
(COMMAND_LINE,) = importlib.metadata.entry_points(group="console_scripts", name="dandi-validations")


def _manifest_url(dandiset_id: str, /) -> str:
    return f"{BUCKET_URL}/dandisets/{dandiset_id}/draft/assets.jsonld"


def _manifest(*assets: dict) -> bytes:
    return json.dumps(list(assets)).encode()


ASSETS = (
    make_asset(path="sub-01/sub-01_ses-1.nwb", sha256="b" * 64),
    make_asset(path="sub-02/sub-02_ses-1.nwb", sha256="c" * 64),
)


class _Answer:
    """Answer a request as S3 does."""

    def __init__(self, *, status_code: int, content: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        """Raise for a failure, as requests does."""
        if self.status_code >= 400:
            message = f"{self.status_code} Error"
            raise requests.HTTPError(message)


class _Bucket:
    """Stand in for the archive's S3 bucket, which keeps the versions of each file, and record what it is asked."""

    def __init__(self) -> None:
        self.versions: dict[str, list[tuple[str, bytes]]] = {}
        self.heads: list[str] = []
        self.downloads: list[str] = []

    def put(self, *, dandiset_id: str, content: bytes) -> None:
        """Write a new version of a Dandiset's draft manifest, as the archive does whenever the draft changes."""
        versions = self.versions.setdefault(_manifest_url(dandiset_id), [])
        versions.append((f"v{len(versions) + 1}", content))

    def forget(self, *, dandiset_id: str, version_id: str) -> None:
        """Drop an earlier version, as the bucket does with some."""
        url = _manifest_url(dandiset_id)
        self.versions[url] = [version for version in self.versions[url] if version[0] != version_id]

    def __call__(self, method: str, url: str, **_: object) -> _Answer:
        """Serve the latest version of a file, or the one its URL names."""
        (self.heads if method == "HEAD" else self.downloads).append(url)
        base, query = url.partition("?")[::2]
        if base not in self.versions:
            # The bucket refuses an embargoed Dandiset's manifest, and one it does not hold, alike.
            return _Answer(status_code=403)
        version_id = urllib.parse.parse_qs(query).get("versionId", [None])[0]
        matches = [version for version in self.versions[base] if version_id in (None, version[0])]
        if not matches:
            return _Answer(status_code=404)
        found_id, content = matches[-1]
        headers = {
            "x-amz-version-id": found_id,
            "ETag": f'"{hashlib.md5(content, usedforsecurity=False).hexdigest()}"',
            "Content-Length": str(len(content)),
        }
        return _Answer(status_code=200, content=b"" if method == "HEAD" else content, headers=headers)


class _FakeGitHub(GitHub):
    """Serve the files of capsule branches, and refuse to read the repositories named as broken."""

    def __init__(self, *, broken: set[str] | None = None) -> None:
        self.organization = "dandi-validations"
        self.files: dict[tuple[str, str, str], bytes] = {}
        self.broken = broken or set()
        self.reads: list[str] = []

    def read_file(self, *, repository: str, path: str, ref: str) -> bytes | None:
        self.reads.append(repository)
        if repository in self.broken:
            message = f"502 for GET https://api.github.com/repos/dandi-validations/{repository}: Bad Gateway"
            raise requests.HTTPError(message)
        return self.files.get((repository, ref, path))

    def publish(self, result: PrepareResult, /) -> None:
        """Push a capsule's branch, as a job does once it formed the capsule."""
        capsule = result.capsule
        assert capsule is not None
        path = "dataset_description.json"
        self.files[(capsule.dandiset_id, capsule.tag, path)] = (capsule.path / path).read_bytes()


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> _Bucket:
    """Stand in for the archive's S3 bucket."""
    stand_in = _Bucket()
    monkeypatch.setattr(requests, "request", stand_in)
    return stand_in


def _run_job(*, tmp_path: pathlib.Path, github: _FakeGitHub, dandiset_id: str = DANDISET_ID) -> PrepareResult:
    """Form a capsule from the draft the bucket serves now, as a job does, and publish its branch."""
    result = prepare_capsule(
        repository_root=tmp_path / dandiset_id,
        dandiset_id=dandiset_id,
        dandiset_yaml_url=DANDISET_YAML_URL,
        force=True,
    )
    github.publish(result)
    return result


def _find(*, github: _FakeGitHub, dandiset_ids: list[str] | None = None) -> dict[str, str]:
    return find_changes(dandiset_ids=dandiset_ids or [DANDISET_ID], token=TOKEN, github=github)


@pytest.mark.ai_generated
def test_a_capsule_without_a_run_is_new(bucket: _Bucket) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    assert _find(github=_FakeGitHub()) == {DANDISET_ID: "new"}
    assert bucket.downloads == []


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "content",
    [None, b"[]"],
    ids=["embargoed or not in the archive", "empty"],
)
def test_a_draft_without_public_assets_is_unavailable(bucket: _Bucket, content: bytes | None) -> None:
    if content is not None:
        bucket.put(dandiset_id=DANDISET_ID, content=content)
    github = _FakeGitHub()
    assert _find(github=github) == {DANDISET_ID: "unavailable"}
    # Its job would have nothing to validate, so its capsule is not asked about.
    assert github.reads == []


@pytest.mark.ai_generated
def test_a_draft_that_has_not_changed_is_told_by_its_headers_alone(bucket: _Bucket, tmp_path: pathlib.Path) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    github = _FakeGitHub()
    result = _run_job(tmp_path=tmp_path, github=github)
    bucket.heads.clear()
    bucket.downloads.clear()

    assert _find(github=github) == {DANDISET_ID: "unchanged"}
    assert bucket.heads == [_manifest_url(DANDISET_ID)]
    assert bucket.downloads == []
    # A run counts whatever its outcome: this one was claimed and never finished.
    assert result.capsule is not None
    assert capsule_status(result.capsule.path) == "stalled"


METADATA_ONLY = ({**ASSETS[0], "encodingFormat": "application/octet-stream"}, ASSETS[1])


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("assets", "expected", "downloaded"),
    [
        (ASSETS, "unchanged", False),
        (METADATA_ONLY, "unchanged", True),
        (({**ASSETS[0], "digest": {"dandi:sha2-256": "d" * 64}}, ASSETS[1]), "changed", True),
        ((*ASSETS, make_asset(path="sub-03/sub-03_ses-1.nwb")), "changed", True),
        (ASSETS[:1], "changed", True),
    ],
    ids=["written again with the same bytes", "metadata only", "a file's content", "a file added", "a file removed"],
)
def test_a_draft_written_since_the_run_is_changed_only_when_its_files_are(
    bucket: _Bucket,
    tmp_path: pathlib.Path,
    assets: tuple[dict, ...],
    expected: str,
    downloaded: bool,
) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    github = _FakeGitHub()
    _run_job(tmp_path=tmp_path, github=github)
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*assets))
    bucket.downloads.clear()

    assert _find(github=github) == {DANDISET_ID: expected}
    assert bucket.downloads == ([_manifest_url(DANDISET_ID)] if downloaded else [])


@pytest.mark.ai_generated
def test_a_draft_is_downloaded_when_the_version_the_run_read_is_gone(bucket: _Bucket, tmp_path: pathlib.Path) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    github = _FakeGitHub()
    _run_job(tmp_path=tmp_path, github=github)
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    bucket.forget(dandiset_id=DANDISET_ID, version_id="v1")
    bucket.downloads.clear()

    # Its ETag cannot be compared, so the files are.
    assert _find(github=github) == {DANDISET_ID: "unchanged"}
    assert bucket.downloads == [_manifest_url(DANDISET_ID)]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "recorded_url",
    [None, _manifest_url(DANDISET_ID)],
    ids=["no URL, as when the bucket names no version", "a URL that names no version"],
)
def test_a_draft_is_downloaded_when_the_run_names_no_version_of_it(
    bucket: _Bucket,
    tmp_path: pathlib.Path,
    recorded_url: str | None,
) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    github = _FakeGitHub()
    _run_job(tmp_path=tmp_path, github=github)
    ((key, description),) = github.files.items()
    recorded = json.loads(description)
    recorded["DandiValidations"]["sourcedata"]["manifest_url"] = recorded_url
    github.files[key] = json.dumps(recorded).encode()
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS[:1]))
    bucket.downloads.clear()

    # A URL without a version serves the current manifest, whose ETag tells nothing of the run's.
    assert _find(github=github) == {DANDISET_ID: "changed"}
    assert bucket.downloads == [_manifest_url(DANDISET_ID)]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("field", "value"),
    [("params", "0000000"), ("dandiset_version", "0.240101.0000"), ("source_digest", None)],
    ids=["parameter set", "Dandiset version", "no digest"],
)
def test_a_run_on_other_inputs_is_changed_without_downloading_the_draft(
    bucket: _Bucket,
    tmp_path: pathlib.Path,
    field: str,
    value: str | None,
) -> None:
    bucket.put(dandiset_id=DANDISET_ID, content=_manifest(*ASSETS))
    github = _FakeGitHub()
    _run_job(tmp_path=tmp_path, github=github)
    ((key, description),) = github.files.items()
    recorded = json.loads(description)
    if value is None:
        del recorded["DandiValidations"][field]
    else:
        recorded["DandiValidations"][field] = value
    github.files[key] = json.dumps(recorded).encode()
    bucket.downloads.clear()

    assert _find(github=github) == {DANDISET_ID: "changed"}
    assert bucket.downloads == []


@pytest.mark.ai_generated
def test_a_dandiset_that_cannot_be_told_does_not_stop_the_others(bucket: _Bucket, tmp_path: pathlib.Path) -> None:
    for dandiset_id in ("000123", "000124", "000125"):
        bucket.put(dandiset_id=dandiset_id, content=_manifest(*ASSETS))
    github = _FakeGitHub(broken={"000124"})
    _run_job(tmp_path=tmp_path, github=github, dandiset_id="000125")

    changes = _find(github=github, dandiset_ids=["000123", "000124", "000125"])
    assert changes == {
        "000123": "new",
        "000124": "error: 502 for GET https://api.github.com/repos/dandi-validations/000124: Bad Gateway",
        "000125": "unchanged",
    }


class _RecordedSession:
    """Stand in for ``requests.Session.request``, answering for one file of one branch."""

    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        self.requests: list[tuple[str, str, dict]] = []

    def __call__(self, method: str, url: str, **keywords: object) -> requests.Response:
        self.requests.append((method, url, keywords))
        response = requests.Response()
        response.status_code = self.status_code
        response._content = b'{"Name": "capsule"}' if self.status_code == 200 else b'{"message": "Not Found"}'
        return response


@pytest.mark.ai_generated
@pytest.mark.parametrize(("status_code", "expected"), [(200, b'{"Name": "capsule"}'), (404, None)])
def test_a_branch_file_is_read_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected: bytes | None,
) -> None:
    session = _RecordedSession(status_code=status_code)
    monkeypatch.setattr(requests.Session, "request", session)
    github = GitHub(token=TOKEN)
    assert github.read_file(repository="000123", path="dataset_description.json", ref="d0v1") == expected
    ((method, url, keywords),) = session.requests
    assert (method, url) == (
        "GET",
        "https://api.github.com/repos/dandi-validations/000123/contents/dataset_description.json",
    )
    assert keywords["params"] == {"ref": "d0v1"}
    assert keywords["headers"] == {"Accept": "application/vnd.github.raw+json"}


# What find_changes tells of each Dandiset repository in the command line's tests.
FOUND = {
    "000003": "changed",
    "000004": "new",
    "000005": "unchanged",
    "000006": "unavailable",
    "000007": "error: 502 Bad Gateway",
}


class _Organization:
    """Stand in for the GitHub client of the command line, which lists the Dandiset repositories."""

    def __init__(self, **_: object) -> None:
        pass

    def list_dandiset_repositories(self) -> list[str]:
        """List the repositories of the command line's tests."""
        return sorted(FOUND)


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("only", "dispatched", "exit_code"),
    [
        ([], sorted(FOUND), 0),
        (["--only", "changed"], ["000003"], 1),
        (["--only", "new"], ["000004"], 1),
        (["--only", "changed", "new"], ["000003", "000004"], 1),
    ],
    ids=["every one", "changed", "new", "changed or new"],
)
def test_dispatch_starts_only_the_jobs_with_something_to_validate(
    monkeypatch: pytest.MonkeyPatch,
    only: list[str],
    dispatched: list[str],
    exit_code: int,
) -> None:
    asked: list[list[str]] = []
    started: list[list[str]] = []

    def found(*, dandiset_ids: list[str], **_: object) -> dict[str, str]:
        asked.append(dandiset_ids)
        return {dandiset_id: FOUND[dandiset_id] for dandiset_id in dandiset_ids}

    def dispatch(*, dandiset_ids: list[str], **_: object) -> dict[str, str]:
        started.append(dandiset_ids)
        return dict.fromkeys(dandiset_ids, "dispatched")

    monkeypatch.setenv("_GITHUB_API_KEY", TOKEN)
    monkeypatch.setattr("dandi_validations._cli.GitHub", _Organization)
    monkeypatch.setattr("dandi_validations._cli.find_changes", found)
    monkeypatch.setattr("dandi_validations._cli.dispatch_validations", dispatch)

    assert COMMAND_LINE.load()(["dispatch", "--dandisets", "all", *only]) == exit_code
    assert started == [dispatched]
    # Without --only, every Dandiset selected is dispatched, and its job tells for itself.
    assert asked == ([sorted(FOUND)] if only else [])


def _workflow_calls(*, environment: dict[str, str], failing: str = "") -> tuple[int, list[list[str]]]:
    """Run the Dispatch step of Dispatch all validations with a stand-in command, and list how it was called."""
    workflow = yaml.safe_load(
        (TESTS_DIRECTORY.parent / ".github" / "workflows" / "dispatch_validations.yml").read_text(),
    )
    (step,) = [step for step in workflow["jobs"]["Dispatch"]["steps"] if step.get("name") == "Dispatch"]
    # The stand-in environment holds only variables that the job sets.
    assert set(environment) <= set(workflow["jobs"]["Dispatch"]["env"])
    # Shell functions of the commands' names print each call on a line, and the day is a Thursday.
    stand_ins = (
        'dandi-validations() { printf \'%s\\0\' "$@"; printf \'\\n\'; [ "$*" != "$FAILING" ]; }\n'
        "date() { echo Thursday; }\n"
    )
    result = subprocess.run(
        ["bash", "-c", stand_ins + step["run"]],
        env={"PATH": os.environ["PATH"], "FAILING": failing, **environment},
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [line.split("\0")[:-1] for line in result.stdout.splitlines() if "\0" in line]
    return result.returncode, calls


# What the expressions of the job's `env` give for a scheduled run, whose inputs are all empty.
SCHEDULED = {
    "SCHEDULED": "true",
    "DANDISETS": "all",
    "ONLY": "changed or new",
    "WEEKDAY": "all",
    "LIMIT": "",
    "FORCE": "",
}


@pytest.mark.ai_generated
@pytest.mark.parametrize("failing", ["", "dispatch --dandisets all --only changed"], ids=["told", "first one failed"])
def test_the_schedule_dispatches_changes_at_once_and_new_capsules_on_their_weekday(failing: str) -> None:
    exit_code, calls = _workflow_calls(environment=SCHEDULED, failing=failing)
    assert calls == [
        ["dispatch", "--dandisets", "all", "--only", "changed"],
        ["dispatch", "--dandisets", "all", "--weekday", "Thursday", "--only", "new"],
    ]
    # The second runs whether or not the first could tell every Dandiset, and the step fails if it could not.
    assert exit_code == (1 if failing else 0)


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ({}, ["dispatch", "--dandisets", "all", "--only", "changed", "new"]),
        (
            {"ONLY": "new", "WEEKDAY": "monday"},
            ["dispatch", "--dandisets", "all", "--weekday", "monday", "--only", "new"],
        ),
        (
            {"ONLY": "all", "DANDISETS": "000003, 000005", "LIMIT": "1", "FORCE": "--force"},
            ["dispatch", "--dandisets", "000003", "000005", "--limit", "1", "--force"],
        ),
    ],
    ids=["as the form starts", "new on a weekday", "every one selected, forced"],
)
def test_a_dispatch_by_hand_passes_on_its_inputs(inputs: dict[str, str], expected: list[str]) -> None:
    exit_code, calls = _workflow_calls(environment={**SCHEDULED, "SCHEDULED": "false", **inputs})
    assert exit_code == 0
    assert calls == [expected]
