import http
import json
import math
import pathlib
import subprocess
import time
import typing

import pytest
import requests
import yaml

from dandi_validations import (
    DandisetListingError,
    GitHub,
    InvalidDandisetError,
    check_dandiset_ids,
    dispatch_validations,
    ensure_repositories,
    list_dandisets,
    render_repository_template,
    sync_repository,
)

FAKE_CREDENTIAL = "secret-token"


def _bare(*, tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    remote = tmp_path / "remotes" / f"{name}.git"
    remote.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(remote)], check=True)
    return remote


def _show(*, remote: pathlib.Path, path: str) -> str:
    return subprocess.run(
        ["git", "-C", str(remote), "show", f"main:{path}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


class _FakeGitHub(GitHub):
    def __init__(self, *, existing: set[str], without_workflow: set[str] | None = None) -> None:
        self.organization = "dandi-validations"
        self.existing = set(existing)
        self.without_workflow = without_workflow or set()
        self.created: list[str] = []
        self.configured: list[str] = []
        self.dispatched: list[tuple] = []

    def repository_exists(self, name: str, /) -> bool:
        return name in self.existing

    def create_repository(self, name: str, /) -> None:
        self.created.append(name)
        self.existing.add(name)

    def configure_repository(self, name: str, /) -> None:
        self.configured.append(name)

    def dispatch_workflow(self, *, repository: str, workflow: str, ref: str, inputs: dict) -> None:
        if repository not in self.existing or repository in self.without_workflow:
            # GitHub answers 404 for a missing repository and for a missing workflow alike.
            response = requests.Response()
            response.status_code = 404
            response._content = b'{"message":"Not Found"}'
            raise requests.HTTPError(response=response)
        self.dispatched.append((repository, workflow, ref, inputs))


@pytest.mark.ai_generated
def test_sync_initializes_then_is_idempotent_then_updates(tmp_path: pathlib.Path) -> None:
    remote = _bare(tmp_path=tmp_path, name="000123")
    work = tmp_path / "work"
    work.mkdir()
    url = f"file://{remote}"

    assert sync_repository(dandiset_id="000123", remote_url=url, codebase_ref="main", work_directory=work)
    dataset_id = _show(remote=remote, path=".datalad/config")
    assert "id = " in dataset_id
    assert json.loads(_show(remote=remote, path="dataset_description.json"))["DatasetType"] == "derivative"
    assert "annex.largefiles=nothing" in _show(remote=remote, path=".gitattributes")

    assert not sync_repository(dandiset_id="000123", remote_url=url, codebase_ref="main", work_directory=work)

    assert sync_repository(dandiset_id="000123", remote_url=url, codebase_ref="v1.2.3", work_directory=work)
    assert "setup@v1.2.3" in _show(remote=remote, path=".github/workflows/validate.yml")
    # The dataset keeps its identity.
    assert _show(remote=remote, path=".datalad/config") == dataset_id


@pytest.mark.ai_generated
def test_ensure_repositories(tmp_path: pathlib.Path) -> None:
    for name in ("000001", "000002"):
        _bare(tmp_path=tmp_path, name=name)
    github = _FakeGitHub(existing={"000001"})
    outcomes = ensure_repositories(
        dandiset_ids=["000001", "000002"],
        token=FAKE_CREDENTIAL,
        codebase_ref="main",
        remote_url_template=f"file://{tmp_path}/remotes/{{repository}}.git",
        github=github,
    )
    assert outcomes == {"000001": "updated", "000002": "created"}
    assert github.created == ["000002"]
    # Creating a repository configures it, and an existing one is configured again.
    assert github.configured == ["000001"]

    outcomes = ensure_repositories(
        dandiset_ids=["000001", "000003"],
        token=FAKE_CREDENTIAL,
        codebase_ref="main",
        remote_url_template=f"file://{tmp_path}/remotes/{{repository}}.git?{{token}}",
        existing_only=True,
        github=github,
    )
    assert outcomes["000003"] == "missing"
    # The bogus URL makes the clone fail, and the error must not leak the token from the URL.
    assert outcomes["000001"].startswith("error")
    assert FAKE_CREDENTIAL not in outcomes["000001"]


class _RecordedRequests:
    """Stand in for ``requests.Session.request``, recording each request and answering it with success."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []

    def __call__(self, method: str, url: str, **keywords: object) -> requests.Response:
        self.requests.append((method, url, keywords.get("json")))
        response = requests.Response()
        response.status_code = 201 if method == "POST" else 200
        response._content = b"{}"
        return response


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("method", "expected"),
    [
        (
            "create_repository",
            [("POST", "/orgs/dandi-validations/repos"), ("PATCH", "/repos/dandi-validations/000002")],
        ),
        ("configure_repository", [("PATCH", "/repos/dandi-validations/000002")]),
    ],
)
def test_repositories_take_no_pull_requests(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    expected: list[tuple[str, str]],
) -> None:
    recorded = _RecordedRequests()
    monkeypatch.setattr(requests.Session, "request", recorded)
    github = GitHub(token=FAKE_CREDENTIAL, api_url="https://api.github.test")
    getattr(github, method)("000002")

    assert [(verb, url.removeprefix(github.api_url)) for verb, url, _ in recorded.requests] == expected
    *_, (_, _, settings) = recorded.requests
    assert settings == {"has_issues": False, "has_projects": False, "has_wiki": False, "has_pull_requests": False}


@pytest.mark.ai_generated
def test_dispatch_validations() -> None:
    github = _FakeGitHub(existing={"000001"})
    outcomes = dispatch_validations(dandiset_ids=["000001"], token=FAKE_CREDENTIAL, force=True, github=github)
    assert outcomes == {"000001": "dispatched"}
    assert github.dispatched == [("000001", "validate.yml", "main", {"force": "true", "dandiset_version": "draft"})]


@pytest.mark.ai_generated
def test_dispatch_sends_the_inputs_that_the_validate_workflow_declares() -> None:
    github = _FakeGitHub(existing={"000001"})
    dispatch_validations(dandiset_ids=["000001"], token=FAKE_CREDENTIAL, github=github)
    ((repository, workflow_file, _, inputs),) = github.dispatched

    # The workflow as the template gives it to that repository, which GitHub checks a dispatch against.
    files = render_repository_template(dandiset_id=repository, codebase_ref="main")
    workflow = yaml.safe_load(files[f".github/workflows/{workflow_file}"])
    # PyYAML reads YAML 1.1, where the key `on` is the boolean true.
    declared = workflow[True]["workflow_dispatch"]["inputs"]
    assert set(inputs) == set(declared)


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("existing", "without_workflow", "expected"),
    [
        (set(), set(), "error: there is no repository dandi-validations/000005"),
        ({"000005"}, {"000005"}, "error: dandi-validations/000005 has no validate.yml on main"),
    ],
    ids=["no repository", "no workflow"],
)
def test_dispatch_explains_what_is_missing(existing: set[str], without_workflow: set[str], expected: str) -> None:
    github = _FakeGitHub(existing=existing, without_workflow=without_workflow)
    outcomes = dispatch_validations(dandiset_ids=["000005"], token=FAKE_CREDENTIAL, github=github)
    assert outcomes["000005"].startswith(expected)
    assert "Run Make one repository for it" in outcomes["000005"]
    assert github.dispatched == []


class _ArchivePage:
    """Answer a listing of Dandisets as the DANDI API does."""

    status_code = 200

    def __init__(self, dandisets: list[dict], /) -> None:
        self._dandisets = dandisets

    def raise_for_status(self) -> None:
        """Pass, as the listing succeeded."""

    def json(self) -> dict:
        """Give the one page of the listing."""
        return {"results": self._dandisets, "next": None}


class _BucketListing:
    """Answer a listing of the archive's bucket as S3 does, with the Dandisets whose manifests are public."""

    content = (
        b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        b"<CommonPrefixes><Prefix>dandisets/000003/</Prefix></CommonPrefixes>"
        b"<CommonPrefixes><Prefix>dandisets/000005/</Prefix></CommonPrefixes>"
        b"<CommonPrefixes><Prefix>dandisets/000006/</Prefix></CommonPrefixes>"
        b"</ListBucketResult>"
    )
    status_code = 200

    def raise_for_status(self) -> None:
        """Pass, as the listing succeeded."""


def _answer(status_code: int, /) -> requests.Response:
    """Answer a request with a status and nothing else, as the DANDI API does when it fails."""
    response = requests.Response()
    response.status_code = status_code
    response.reason = http.HTTPStatus(status_code).phrase
    response.url = "https://api.dandiarchive.org/api/dandisets/"
    return response


class _Archive:
    """
    Stand in for the session that asks the DANDI API and S3, and count what each is asked.

    The DANDI API fails its first ``api_failures`` requests, with the status or the error ``failure``.
    """

    def __init__(self, *, api_failures: float = 0, failure: int | requests.RequestException = 503) -> None:
        self.api_failures = api_failures
        self.failure = failure
        self.requests = 0
        self.s3_requests = 0
        self.waits: list[float] = []

    def get(self, url: str, **_: object) -> _ArchivePage | _BucketListing | requests.Response:
        """List an open Dandiset, an embargoed one and an empty one, or what S3 holds of them."""
        if "s3.amazonaws.com" in url:
            self.s3_requests += 1
            return _BucketListing()
        self.requests += 1
        if self.requests <= self.api_failures:
            if isinstance(self.failure, requests.RequestException):
                raise self.failure
            return _answer(self.failure)
        return _ArchivePage(
            [
                {"identifier": "000003", "embargo_status": "OPEN", "draft_version": {"asset_count": 5}},
                {"identifier": "000004", "embargo_status": "EMBARGOED", "draft_version": {"asset_count": 5}},
                {"identifier": "000005", "embargo_status": "OPEN", "draft_version": {"asset_count": 0}},
                {"identifier": "000006", "embargo_status": "OPEN", "draft_version": {"asset_count": 53}},
            ],
        )


def _serve(*, monkeypatch: pytest.MonkeyPatch, archive: _Archive) -> _Archive:
    """Answer for the archive with a stand-in, which records each wait to ask again rather than waiting."""
    monkeypatch.setattr(requests, "Session", lambda: archive)
    monkeypatch.setattr(time, "sleep", archive.waits.append)
    return archive


@pytest.fixture
def archive(monkeypatch: pytest.MonkeyPatch) -> _Archive:
    """Answer for the DANDI API."""
    return _serve(monkeypatch=monkeypatch, archive=_Archive())


@pytest.fixture
def archive_without_api(monkeypatch: pytest.MonkeyPatch) -> _Archive:
    """Answer for S3 while the DANDI API is unavailable."""
    return _serve(monkeypatch=monkeypatch, archive=_Archive(api_failures=math.inf))


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("source", "expected"),
    # S3 also holds the empty Dandiset, which the DANDI API leaves out.
    [("api", ["000003", "000006"]), ("s3", ["000003", "000005", "000006"])],
    ids=["the DANDI API", "S3"],
)
def test_dandisets_are_listed_from_the_source_asked_for(
    archive: _Archive,
    source: typing.Literal["api", "s3"],
    expected: list[str],
) -> None:
    assert list_dandisets(source=source) == expected
    assert (archive.requests, archive.s3_requests) == ((1, 0) if source == "api" else (0, 1))


@pytest.mark.ai_generated
def test_a_listing_stops_when_the_api_cannot_be_reached(archive_without_api: _Archive) -> None:
    with pytest.raises(DandisetListingError, match="Listing Dandisets from the DANDI API failed"):
        list_dandisets()
    assert archive_without_api.requests == 5
    assert archive_without_api.waits == [5, 10, 20, 40]
    assert archive_without_api.s3_requests == 0


@pytest.mark.ai_generated
@pytest.mark.parametrize("failure", [429, 500, 502, 503, 504])
def test_a_listing_asks_the_api_again_while_it_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: int,
) -> None:
    archive = _serve(monkeypatch=monkeypatch, archive=_Archive(api_failures=2, failure=failure))
    assert list_dandisets() == ["000003", "000006"]
    assert archive.requests == 3
    assert archive.waits == [5, 10]
    assert archive.s3_requests == 0
    assert f"answered {failure} {http.HTTPStatus(failure).phrase}; asking again in 5 seconds" in caplog.text


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (400, "400 Client Error"),
        (404, "404 Client Error"),
        (requests.ConnectionError("Connection refused"), "Connection refused"),
        (requests.ReadTimeout("Read timed out"), "Read timed out"),
    ],
    ids=["bad request", "not found", "not reached", "timed out"],
)
def test_a_listing_does_not_ask_the_api_again_for_any_other_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure: int | requests.RequestException,
    message: str,
) -> None:
    archive = _serve(monkeypatch=monkeypatch, archive=_Archive(api_failures=1, failure=failure))
    with pytest.raises(DandisetListingError, match=message):
        list_dandisets()
    assert archive.requests == 1
    assert archive.waits == []


@pytest.mark.ai_generated
def test_a_listing_falls_back_to_s3_when_allowed(
    archive_without_api: _Archive,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert list_dandisets(fall_back_to_s3=True) == ["000003", "000005", "000006"]
    assert archive_without_api.s3_requests == 1
    assert "falling back to S3" in caplog.text


@pytest.mark.ai_generated
def test_a_selection_is_checked_against_s3_only_when_allowed(archive_without_api: _Archive) -> None:
    # The empty Dandiset, which the DANDI API would refuse.
    with pytest.raises(DandisetListingError):
        check_dandiset_ids(dandiset_ids=["000005"])
    assert archive_without_api.s3_requests == 0
    assert check_dandiset_ids(dandiset_ids=["000005"], fall_back_to_s3=True) == ["000005"]


@pytest.mark.ai_generated
def test_public_dandisets_are_selected_once_and_in_order(archive: _Archive) -> None:
    assert check_dandiset_ids(dandiset_ids=["000006", "000003", "000006"]) == ["000003", "000006"]
    assert archive.requests == 1


@pytest.mark.ai_generated
@pytest.mark.usefixtures("archive")
@pytest.mark.parametrize(
    "dandiset_id",
    ["000004", "000005", "999999"],
    ids=["embargoed", "empty", "not in the archive"],
)
def test_a_dandiset_that_the_archive_does_not_list_as_public_is_refused(dandiset_id: str) -> None:
    with pytest.raises(InvalidDandisetError, match=f"no public Dandiset {dandiset_id}") as refusal:
        check_dandiset_ids(dandiset_ids=["000003", dandiset_id])
    # The one that is public is not named.
    assert "000003" not in str(refusal.value)


@pytest.mark.ai_generated
@pytest.mark.parametrize("dandiset_id", ["6", "0000060", "dandi", ""])
def test_a_malformed_identifier_is_refused_without_asking_the_archive(archive: _Archive, dandiset_id: str) -> None:
    with pytest.raises(InvalidDandisetError, match="six-digit"):
        check_dandiset_ids(dandiset_ids=["000003", dandiset_id])
    assert archive.requests == 0
