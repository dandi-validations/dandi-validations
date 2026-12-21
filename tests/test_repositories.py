import collections.abc
import json
import pathlib
import subprocess

import pytest
import requests
import yaml

from dandi_validations import (
    DandisetListingError,
    GitHub,
    InvalidDandisetError,
    check_dandiset_ids,
    dandisets_on_weekday,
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


_REFUSAL = b'{"message":"Resource not accessible by personal access token","status":"403"}'


class _RefusingRequests:
    """Stand in for ``requests.Session.request``, refusing the requests of some methods as GitHub does."""

    def __init__(self, *, refused: set[str], body: bytes = _REFUSAL) -> None:
        self.refused = refused
        self.body = body

    def __call__(self, method: str, url: str, **_: object) -> requests.Response:
        response = requests.Response()
        response.request = requests.Request(method, url).prepare()
        response.url = url
        response.status_code, response._content = (403, self.body) if method in self.refused else (200, b"{}")
        return response


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("body", "expected_reason"),
    [
        (_REFUSAL, "Resource not accessible by personal access token"),
        (b"<html>Forbidden</html>", "<html>Forbidden</html>"),
    ],
    ids=["json", "not json"],
)
def test_a_refusal_names_the_request_and_github_reason(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    expected_reason: str,
) -> None:
    monkeypatch.setattr(requests.Session, "request", _RefusingRequests(refused={"PATCH"}, body=body))
    github = GitHub(token=FAKE_CREDENTIAL, api_url="https://api.github.test")
    with pytest.raises(requests.HTTPError) as caught:
        github.configure_repository("000002")

    assert (
        str(caught.value) == f"403 for PATCH https://api.github.test/repos/dandi-validations/000002: {expected_reason}"
    )
    assert caught.value.response.status_code == 403


@pytest.mark.ai_generated
def test_ensure_repositories_reports_the_refused_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    # The repository exists, so the GET succeeds, but a token without Administration write cannot configure it.
    monkeypatch.setattr(requests.Session, "request", _RefusingRequests(refused={"PATCH"}))
    github = GitHub(token=FAKE_CREDENTIAL, api_url="https://api.github.test")
    outcomes = ensure_repositories(
        dandiset_ids=["000002"],
        token=FAKE_CREDENTIAL,
        codebase_ref="main",
        remote_url_template=f"file://{tmp_path}/remotes/{{repository}}.git",
        github=github,
    )
    assert outcomes == {
        "000002": (
            "error: 403 for PATCH https://api.github.test/repos/dandi-validations/000002: "
            "Resource not accessible by personal access token"
        ),
    }


@pytest.mark.ai_generated
def test_dispatch_reports_the_refused_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests.Session, "request", _RefusingRequests(refused={"POST"}))
    github = GitHub(token=FAKE_CREDENTIAL, api_url="https://api.github.test")
    outcomes = dispatch_validations(dandiset_ids=["000002"], token=FAKE_CREDENTIAL, github=github)
    assert outcomes == {
        "000002": (
            "error: 403 for POST "
            "https://api.github.test/repos/dandi-validations/000002/actions/workflows/validate.yml/dispatches: "
            "Resource not accessible by personal access token"
        ),
    }


class _DroppingGitHub(_FakeGitHub):
    def __init__(self, *, existing: set[str], dropped: set[str]) -> None:
        super().__init__(existing=existing)
        self.dropped = dropped

    def dispatch_workflow(self, *, repository: str, workflow: str, ref: str, inputs: dict) -> None:
        if repository in self.dropped:
            message = "Connection aborted."
            raise requests.ConnectionError(message)
        super().dispatch_workflow(repository=repository, workflow=workflow, ref=ref, inputs=inputs)


@pytest.mark.ai_generated
def test_a_dropped_connection_does_not_stop_the_dispatch_sweep() -> None:
    github = _DroppingGitHub(existing={"000001", "000002"}, dropped={"000001"})
    outcomes = dispatch_validations(dandiset_ids=["000001", "000002"], token=FAKE_CREDENTIAL, github=github)
    assert outcomes == {"000001": "error: Connection aborted.", "000002": "dispatched"}
    assert [repository for repository, *_ in github.dispatched] == ["000002"]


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


def _page(*keys: tuple[str, int], next_page: str | None = None) -> bytes:
    contents = "".join(f"<Contents><Key>{key}</Key><Size>{size}</Size></Contents>" for key, size in keys)
    more = f"<NextContinuationToken>{next_page}</NextContinuationToken>" if next_page else ""
    return f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{contents}{more}</ListBucketResult>'.encode()


# The archive's bucket under dandisets/, listed in two pages. Only each draft's assets.jsonld counts.
_LISTING_PAGES = [
    _page(
        ("dandisets/000003/0.210812.1448/assets.jsonld", 1_900),
        ("dandisets/000003/draft/assets.jsonld", 2_048),
        ("dandisets/000003/draft/dandiset.yaml", 700),
        # Embargoed: listed, but not served.
        ("dandisets/000004/draft/assets.jsonld", 4_096),
        next_page="page-2",
    ),
    _page(
        # Empty: its manifest is `[]`.
        ("dandisets/000005/draft/assets.jsonld", 2),
        ("dandisets/000006/draft/assets.jsonld", 53_000),
    ),
]
# The size of each draft manifest that the bucket serves publicly.
_PUBLIC_MANIFESTS = {"000003": 2_048, "000005": 2, "000006": 53_000}


class _Answer:
    """Answer a request as S3 does."""

    def __init__(self, *, status_code: int = 200, content: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        """Raise for a failure, as requests does."""
        if self.status_code >= 400:
            message = f"{self.status_code} Error"
            raise requests.HTTPError(message)


class _Archive:
    """Stand in for the session that asks the archive's S3 bucket, and record what it is asked."""

    def __init__(self, *, reachable: bool = True) -> None:
        self.reachable = reachable
        self.listings: list[dict] = []
        self.heads: list[str] = []

    def get(self, url: str, *, params: dict, **_: object) -> _Answer:
        """List the bucket's keys under ``dandisets/``, a page at a time."""
        self.listings.append(params)
        if not self.reachable:
            message = "Connection refused"
            raise requests.ConnectionError(message)
        assert url == "https://dandiarchive.s3.amazonaws.com/"
        page = {None: 0, "page-2": 1}[params.get("continuation-token")]
        return _Answer(content=_LISTING_PAGES[page])

    def head(self, url: str, **_: object) -> _Answer:
        """Give the headers of a public draft manifest, or refuse any other."""
        dandiset_id = url.removeprefix("https://dandiarchive.s3.amazonaws.com/dandisets/").split("/")[0]
        self.heads.append(dandiset_id)
        if not self.reachable:
            message = "Connection refused"
            raise requests.ConnectionError(message)
        assert url == f"https://dandiarchive.s3.amazonaws.com/dandisets/{dandiset_id}/draft/assets.jsonld"
        if dandiset_id not in _PUBLIC_MANIFESTS:
            return _Answer(status_code=403)
        return _Answer(headers={"Content-Length": str(_PUBLIC_MANIFESTS[dandiset_id])})


@pytest.fixture
def archive(monkeypatch: pytest.MonkeyPatch) -> _Archive:
    """Answer for the archive's S3 bucket."""
    stand_in = _Archive()
    monkeypatch.setattr(requests, "Session", lambda: stand_in)
    return stand_in


@pytest.fixture
def unreachable_archive(monkeypatch: pytest.MonkeyPatch) -> _Archive:
    """Refuse every request to the archive's S3 bucket."""
    stand_in = _Archive(reachable=False)
    monkeypatch.setattr(requests, "Session", lambda: stand_in)
    return stand_in


@pytest.mark.ai_generated
def test_dandisets_with_public_assets_are_listed(archive: _Archive) -> None:
    # 000004 is embargoed and 000005 is empty.
    assert list_dandisets() == ["000003", "000006"]
    assert [params.get("continuation-token") for params in archive.listings] == [None, "page-2"]
    # The empty one is left out by its size, so its manifest is not asked for.
    assert sorted(archive.heads) == ["000003", "000004", "000006"]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "ask",
    [list_dandisets, lambda: check_dandiset_ids(["000003"])],
    ids=["listing", "selection"],
)
def test_dandisets_are_not_listed_or_checked_without_s3(
    unreachable_archive: _Archive,
    ask: collections.abc.Callable[[], list[str]],
) -> None:
    with pytest.raises(DandisetListingError, match=r"the archive's S3 bucket failed \(Connection refused\)"):
        ask()
    assert len(unreachable_archive.listings) + len(unreachable_archive.heads) == 1


@pytest.mark.ai_generated
def test_public_dandisets_are_selected_once_and_in_order(archive: _Archive) -> None:
    assert check_dandiset_ids(["000006", "000003", "000006"]) == ["000003", "000006"]
    # A selection is checked by its own manifests, without a listing of the bucket.
    assert archive.listings == []
    assert sorted(archive.heads) == ["000003", "000006"]


@pytest.mark.ai_generated
@pytest.mark.usefixtures("archive")
@pytest.mark.parametrize(
    "dandiset_id",
    ["000004", "000005", "999999"],
    ids=["embargoed", "empty", "not in the archive"],
)
def test_a_dandiset_that_the_archive_does_not_list_as_public_is_refused(dandiset_id: str) -> None:
    with pytest.raises(InvalidDandisetError, match=f"no public Dandiset {dandiset_id}") as refusal:
        check_dandiset_ids(["000003", dandiset_id])
    # The one that is public is not named.
    assert "000003" not in str(refusal.value)


@pytest.mark.ai_generated
@pytest.mark.parametrize("dandiset_id", ["6", "0000060", "dandi", ""])
def test_a_malformed_identifier_is_refused_without_asking_the_archive(archive: _Archive, dandiset_id: str) -> None:
    with pytest.raises(InvalidDandisetError, match="six-digit"):
        check_dandiset_ids(["000003", dandiset_id])
    assert archive.listings == []
    assert archive.heads == []


WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("weekday", "expected"),
    [
        ("monday", ["000007", "001344"]),
        ("thursday", ["000003", "000010"]),
        ("sunday", ["000006", "000013"]),
        ("saturday", []),
    ],
)
def test_a_dandiset_takes_its_turn_on_the_weekday_of_its_number_modulo_7(weekday: str, expected: list[str]) -> None:
    dandiset_ids = ["000003", "000006", "000007", "000010", "000013", "001344"]
    assert dandisets_on_weekday(dandiset_ids=dandiset_ids, weekday=weekday) == expected


@pytest.mark.ai_generated
def test_the_weekdays_share_out_every_dandiset_once_and_in_order() -> None:
    dandiset_ids = [f"{number:06d}" for number in range(3, 120)]
    selections = [dandisets_on_weekday(dandiset_ids=dandiset_ids, weekday=weekday) for weekday in WEEKDAY_NAMES]
    assert sorted(dandiset_id for selection in selections for dandiset_id in selection) == dandiset_ids
    assert all(selection == sorted(selection) for selection in selections)
    # The shares of a week differ by at most one Dandiset when the numbers are consecutive.
    assert max(map(len, selections)) - min(map(len, selections)) <= 1
