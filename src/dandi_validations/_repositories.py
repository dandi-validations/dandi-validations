"""
List, create, template and dispatch the per-Dandiset repositories of the organization.

As in bids-dandisets/scripts, this repository creates one repository per Dandiset in its
organization (``dandi-validations/{dandiset_id}``) and keeps their shared files in sync. Unlike
there, each repository runs its own validation job on its own GitHub Actions runner.
"""

import collections
import concurrent.futures
import functools
import json
import logging
import pathlib
import re
import shutil
import subprocess
import tempfile
import time
import typing
import urllib.parse
import xml.etree.ElementTree as ET

import requests

from ._branches import datalad_dataset_files
from ._capsule import CAPSULES_DIRECTORY, DATASET_DESCRIPTION, LATEST, capsule_inputs, capsule_name, ran_on
from ._globals import (
    ASSETS_JSONLD_URL_TEMPLATE,
    BIDS_VERSION,
    CODEBASE_URL,
    DANDI_ARCHIVE_URL,
    DANDISET_ID_RE,
    DEFAULT_BRANCH,
    DEFAULT_DANDISET_VERSION,
    DEFAULT_PARAMS_KEY,
    GITHUB_HOST,
    ORGANIZATION,
    PROVENANCE_KEY,
    S3_BASE_URL,
    USER_AGENT,
    VALIDATE_WORKFLOW_FILE,
)
from ._manifest import (
    ManifestNotFoundError,
    ManifestVersion,
    describe_manifest,
    fetch_assets_jsonld,
    parse_assets_jsonld,
    source_digest,
)
from ._pipeline import REPOSITORY_TEMPLATE_DIRECTORY, ParameterSet, Pipeline, load_parameters, load_pipeline
from ._templates import render_template, template_placeholders

__all__ = [
    "CHANGES_TO_VALIDATE",
    "DEFAULT_REMOTE_URL_TEMPLATE",
    "WEEKDAYS",
    "Change",
    "DandisetListingError",
    "GitHub",
    "InvalidDandisetError",
    "check_dandiset_ids",
    "dandisets_on_weekday",
    "dispatch_validations",
    "ensure_repositories",
    "find_changes",
    "is_error",
    "list_dandisets",
    "render_repository_template",
    "sync_repository",
]

_log = logging.getLogger(__name__)

# How the outcome of a Dandiset that failed begins.
_ERROR_OUTCOME_PREFIX = "error: "
_GITHUB_API_URL = f"https://api.{GITHUB_HOST}"
DEFAULT_REMOTE_URL_TEMPLATE = "https://x-access-token:{token}@" + GITHUB_HOST + "/{organization}/{repository}.git"

# What GitHub.configure_repository sets on every Dandiset repository. The REST API has no field for
# the Releases and Packages of the home page (see scripts/hide_home_page_sections/).
_REPOSITORY_SETTINGS = {
    "has_issues": False,
    "has_projects": False,
    "has_wiki": False,
    "has_pull_requests": False,
}

_RENDERED_SUFFIXES = {".md", ".json", ".yml", ".yaml"}
_S3_NAMESPACE = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}

# A Dandiset's draft manifest, which the bucket's listing gives the size of. An empty Dandiset's is `[]`.
_DRAFT_MANIFEST_KEY_RE = re.compile(r"dandisets/(?P<dandiset_id>\d{6})/draft/assets\.jsonld")
_EMPTY_MANIFEST_SIZE = len(b"[]")
_HEADERS = {"User-Agent": USER_AGENT}
# As many manifests are checked at once as requests keeps connections open to one host.
_CONCURRENT_CHECKS = requests.adapters.DEFAULT_POOLSIZE

# The days that a daily run takes turns over, numbered as datetime.date.weekday() numbers them.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# What find_changes finds that a Dandiset holds and its capsule has not validated.
Change = typing.Literal["new", "changed", "unchanged", "unavailable"]
# Those for which the Dandiset's job has something to validate.
CHANGES_TO_VALIDATE: tuple[Change, ...] = ("new", "changed")


class DandisetListingError(RuntimeError):
    """Signal that the archive's S3 bucket could not be asked which Dandisets it holds."""


def _draft_manifest_sizes(session: requests.Session, /) -> dict[str, int]:
    """
    Give the size of each Dandiset's draft manifest, from one listing of the archive's bucket.

    Parameters
    ----------
    session : requests.Session
        The session to ask with.

    Returns
    -------
    dict[str, int]
        The size in bytes of each draft ``assets.jsonld``, by the identifier of its Dandiset.

    """
    params = {"list-type": "2", "prefix": "dandisets/"}
    sizes = {}
    while True:
        response = session.get(f"{S3_BASE_URL}/", params=params, headers=_HEADERS, timeout=120)
        response.raise_for_status()
        # The archive's own bucket listing, which carries no entity declarations.
        root = ET.fromstring(response.content)  # noqa: S314
        for item in root.findall("s3:Contents", _S3_NAMESPACE):
            match = _DRAFT_MANIFEST_KEY_RE.fullmatch(item.findtext("s3:Key", "", _S3_NAMESPACE))
            if match:
                sizes[match["dandiset_id"]] = int(item.findtext("s3:Size", "0", _S3_NAMESPACE))
        token = root.findtext("s3:NextContinuationToken", None, _S3_NAMESPACE)
        if token is None:
            break
        params = {**params, "continuation-token": token}
    return sizes


def _has_public_assets(*, session: requests.Session, dandiset_id: str) -> bool:
    url = ASSETS_JSONLD_URL_TEMPLATE.format(dandiset_id=dandiset_id, dandiset_version=DEFAULT_DANDISET_VERSION)
    response = session.head(url, headers=_HEADERS, timeout=60)
    # The bucket lists an embargoed Dandiset's manifest but refuses to serve it.
    if response.status_code in (403, 404):
        return False
    response.raise_for_status()
    return int(response.headers.get("Content-Length", 0)) > _EMPTY_MANIFEST_SIZE


def _with_public_assets(*, session: requests.Session, dandiset_ids: list[str]) -> list[str]:
    """
    Keep the Dandisets whose draft manifest the archive's bucket serves publicly, with an asset in it.

    Parameters
    ----------
    session : requests.Session
        The session to ask with.
    dandiset_ids : list[str]
        The identifiers to check.

    Returns
    -------
    list[str]
        Those kept, in the order given.

    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=_CONCURRENT_CHECKS) as executor:
        checks = list(
            executor.map(
                lambda dandiset_id: _has_public_assets(session=session, dandiset_id=dandiset_id),
                dandiset_ids,
            ),
        )
    return [dandiset_id for dandiset_id, has_assets in zip(dandiset_ids, checks, strict=True) if has_assets]


def list_dandisets() -> list[str]:
    """
    List the Dandisets to validate, from the archive's S3 bucket alone.

    A Dandiset is listed when the bucket serves its draft ``assets.jsonld`` publicly, with at least
    one asset in it. One listing of the bucket gives the size of every draft manifest, which leaves
    out the empty Dandisets, since theirs is ``[]``. The headers of each other manifest leave out
    the embargoed Dandisets, whose manifests the bucket refuses to serve. The bucket also keeps the
    public manifests of some deleted Dandisets. Nothing in it tells those apart, so they are listed.

    Returns
    -------
    list[str]
        The identifiers of the Dandisets, sorted.

    Raises
    ------
    DandisetListingError
        If the bucket cannot be reached, or fails to answer.

    """
    session = requests.Session()
    try:
        sizes = _draft_manifest_sizes(session)
        candidates = sorted(dandiset_id for dandiset_id, size in sizes.items() if size > _EMPTY_MANIFEST_SIZE)
        identifiers = _with_public_assets(session=session, dandiset_ids=candidates)
    except requests.RequestException as error:
        message = f"Listing Dandisets from the archive's S3 bucket failed ({error})."
        raise DandisetListingError(message) from error
    return identifiers


class InvalidDandisetError(ValueError):
    """Signal Dandiset identifiers that are malformed, or that the archive does not list as public Dandisets."""


def check_dandiset_ids(dandiset_ids: list[str], /) -> list[str]:
    """
    Check that identifiers name public Dandisets of the archive, as ``list_dandisets`` would list them.

    Only the draft manifest of each identifier is asked for, so the bucket is not listed.

    Parameters
    ----------
    dandiset_ids : list[str]
        The identifiers to check.

    Returns
    -------
    list[str]
        The identifiers, sorted, each once.

    Raises
    ------
    InvalidDandisetError
        If an identifier is not six digits, or the archive lists no public Dandiset by it.
    DandisetListingError
        If the archive's S3 bucket cannot be reached, or fails to answer.

    """
    requested = sorted(set(dandiset_ids))
    malformed = [identifier for identifier in requested if not DANDISET_ID_RE.match(identifier)]
    if malformed:
        message = f"Not a six-digit Dandiset identifier: {', '.join(malformed)}."
        raise InvalidDandisetError(message)
    try:
        public = set(_with_public_assets(session=requests.Session(), dandiset_ids=requested))
    except requests.RequestException as error:
        message = f"Checking Dandisets against the archive's S3 bucket failed ({error})."
        raise DandisetListingError(message) from error
    unlisted = [identifier for identifier in requested if identifier not in public]
    if unlisted:
        message = (
            f"The archive lists no public Dandiset {', '.join(unlisted)}. "
            "A Dandiset that does not exist, is embargoed, or is empty cannot be selected."
        )
        raise InvalidDandisetError(message)
    return requested


def dandisets_on_weekday(*, dandiset_ids: list[str], weekday: str) -> list[str]:
    """
    Keep the Dandisets whose turn comes on a weekday, so that a daily run reaches each once a week.

    A Dandiset's turn comes on the weekday whose number is the Dandiset's number modulo 7, counting
    Monday as 0. Dandiset 000003 is validated on Thursdays, for example, and 000006 on Sundays.

    Parameters
    ----------
    dandiset_ids : list[str]
        The identifiers to select from.
    weekday : str
        One of ``WEEKDAYS``, in lower case.

    Returns
    -------
    list[str]
        Those whose turn comes on the weekday, in the order given.

    """
    day = WEEKDAYS.index(weekday)
    return [dandiset_id for dandiset_id in dandiset_ids if int(dandiset_id) % len(WEEKDAYS) == day]


def _raise_for_status(response: requests.Response, /) -> None:
    # requests names only the status and URL. Two calls share a URL (GET and PATCH of a
    # repository), and GitHub says in its body why it refused, e.g. which permission is missing.
    if response.ok:
        return
    try:
        reason = response.json()["message"]
    except ValueError, KeyError, TypeError:
        reason = response.text[:200]
    request = response.request
    target = f"{request.method} {request.url}" if request is not None else response.url
    message = f"{response.status_code} for {target}: {reason}"
    raise requests.HTTPError(message, response=response)


class GitHub:
    """
    Call the GitHub API for an organization.

    Parameters
    ----------
    token : str
        A token that can administer the organization.
    organization : str, default="dandi-validations"
        The organization.
    api_url : str, default="https://api.github.com"
        The API's URL.

    """

    def __init__(self, *, token: str, organization: str = ORGANIZATION, api_url: str = _GITHUB_API_URL) -> None:
        self.organization = organization
        self.api_url = api_url
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def _request(
        self,
        *,
        method: str,
        path: str,
        payload: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> requests.Response:
        attempts = 5
        for attempt in range(attempts):
            response = self.session.request(
                method,
                f"{self.api_url}{path}",
                json=payload,
                params=params,
                headers=headers,
                timeout=60,
            )
            if response.status_code in (403, 429) and "rate limit" in response.text.lower():
                reset = int(response.headers.get("X-RateLimit-Reset", time.time() + 60))
                wait = max(5, min(reset - time.time(), 900)) if response.status_code == 403 else 60
                _log.warning("Rate limited by GitHub; waiting %.0f seconds.", wait)
                time.sleep(wait)
                continue
            if response.status_code >= 500 and attempt < attempts - 1:
                time.sleep(2**attempt)
                continue
            break
        return response

    def repository_exists(self, name: str, /) -> bool:
        """
        Check whether the organization has a repository.

        Parameters
        ----------
        name : str
            The repository's name.

        Returns
        -------
        bool
            Whether it exists.

        """
        response = self._request(method="GET", path=f"/repos/{self.organization}/{name}")
        if response.status_code == 404:
            return False
        _raise_for_status(response)
        return True

    def create_repository(self, dandiset_id: str, /) -> None:
        """
        Create the public repository of a Dandiset, unless it exists.

        Parameters
        ----------
        dandiset_id : str
            The six-digit identifier of the Dandiset, which names the repository.

        """
        response = self._request(
            method="POST",
            path=f"/orgs/{self.organization}/repos",
            payload={
                "name": dandiset_id,
                "description": f"DANDI validation records for Dandiset {dandiset_id}.",
                "homepage": f"{DANDI_ARCHIVE_URL}/dandiset/{dandiset_id}",
                "visibility": "public",
                "auto_init": False,
            },
        )
        if not (response.status_code == 422 and "already exists" in response.text):
            _raise_for_status(response)
        self.configure_repository(dandiset_id)

    def configure_repository(self, name: str, /) -> None:
        """
        Turn off the features that a Dandiset repository goes without.

        It takes no issues, projects, wiki or pull requests. Only the jobs write to it.

        Parameters
        ----------
        name : str
            The repository's name.

        """
        response = self._request(
            method="PATCH",
            path=f"/repos/{self.organization}/{name}",
            payload=_REPOSITORY_SETTINGS,
        )
        _raise_for_status(response)

    def list_repository_names(self) -> list[str]:
        """
        List the organization's repositories.

        Returns
        -------
        list[str]
            Their names, sorted.

        """
        names: list[str] = []
        page = 1
        while True:
            response = self._request(
                method="GET",
                path=f"/orgs/{self.organization}/repos",
                params={"per_page": 100, "page": page, "type": "all"},
            )
            _raise_for_status(response)
            batch = response.json()
            names.extend(repository["name"] for repository in batch)
            if len(batch) < 100:
                break
            page += 1
        return sorted(names)

    def list_dandiset_repositories(self) -> list[str]:
        """
        List the organization's Dandiset repositories.

        Returns
        -------
        list[str]
            Their names, which are Dandiset identifiers, sorted.

        """
        return [name for name in self.list_repository_names() if DANDISET_ID_RE.match(name)]

    def read_file(self, *, repository: str, path: str, ref: str) -> bytes | None:
        """
        Read a file of one of the organization's repositories, as a branch holds it.

        Parameters
        ----------
        repository : str
            The repository's name.
        path : str
            The file's path from the repository's root.
        ref : str
            The branch to read it from.

        Returns
        -------
        bytes or None
            The file, or ``None`` when the branch or the file does not exist.

        """
        response = self._request(
            method="GET",
            path=f"/repos/{self.organization}/{repository}/contents/{path}",
            params={"ref": ref},
            headers={"Accept": "application/vnd.github.raw+json"},
        )
        if response.status_code == 404:
            return None
        _raise_for_status(response)
        return response.content

    def dispatch_workflow(self, *, repository: str, workflow: str, ref: str, inputs: dict) -> None:
        """
        Start a workflow of one of the organization's repositories.

        Parameters
        ----------
        repository : str
            The repository's name.
        workflow : str
            The workflow's file name.
        ref : str
            The branch to run it on.
        inputs : dict
            The workflow's inputs.

        """
        response = self._request(
            method="POST",
            path=f"/repos/{self.organization}/{repository}/actions/workflows/{workflow}/dispatches",
            payload={"ref": ref, "inputs": inputs},
        )
        _raise_for_status(response)


def render_repository_template(*, dandiset_id: str, codebase_ref: str) -> dict[str, bytes]:
    """
    Render the managed files of a Dandiset repository.

    Parameters
    ----------
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    codebase_ref : str
        The ref of this repository that the repository's workflow uses.

    Returns
    -------
    dict[str, bytes]
        The content of each file, by path relative to the repository's root.

    """
    pipeline = load_pipeline()
    values = {
        "dandiset_id": dandiset_id,
        "dandiset_url": f"{DANDI_ARCHIVE_URL}/dandiset/{dandiset_id}",
        "organization": ORGANIZATION,
        "codebase_url": CODEBASE_URL,
        "codebase_ref": codebase_ref,
        "capsules_directory": CAPSULES_DIRECTORY,
        "latest_directory": LATEST,
        "capsule_pattern": capsule_name(pipeline_name=pipeline.name, capsule_tag="{tag}"),
        "image": pipeline.container_image,
        "main_branch": DEFAULT_BRANCH,
        "bids_version": BIDS_VERSION,
    }
    files = {}
    for source in sorted(REPOSITORY_TEMPLATE_DIRECTORY.rglob("*")):
        if not source.is_file():
            continue
        relative = source.relative_to(REPOSITORY_TEMPLATE_DIRECTORY).as_posix()
        # Dotfiles are stored without their leading dot, so that they do not act on this repository.
        relative = re.sub(r"(^|/)dot-", r"\1.", relative)
        content = source.read_text()
        if source.suffix in _RENDERED_SUFFIXES:
            names = template_placeholders(content)
            content = render_template(template=content, **{name: values[name] for name in names})
        files[relative] = content.encode("utf-8")
    return files


def _git(*, arguments: list[str], cwd: pathlib.Path, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        # Never echo the command line, since the remote URL carries the token.
        message = f"git {arguments[0]} failed in {cwd} (exit {result.returncode}):\n{result.stderr}"
        raise RuntimeError(message)
    return result


def sync_repository(
    *,
    dandiset_id: str,
    remote_url: str,
    codebase_ref: str,
    work_directory: pathlib.Path,
) -> bool:
    """
    Write the managed files into a Dandiset repository, initializing it when empty, and push.

    Only git is needed, since every managed file is text and the template's ``.gitattributes``
    keeps it in git.

    Parameters
    ----------
    dandiset_id : str
        The six-digit identifier of the Dandiset.
    remote_url : str
        The repository's URL, with any credentials.
    codebase_ref : str
        The ref of this repository that the repository's workflow uses.
    work_directory : pathlib.Path
        Where to clone the repository.

    Returns
    -------
    bool
        Whether anything was pushed.

    """
    clone = work_directory / dandiset_id
    if clone.exists():
        shutil.rmtree(clone)
    _git(arguments=["clone", "--quiet", "--depth", "1", remote_url, str(clone)], cwd=work_directory)
    is_empty = _git(arguments=["rev-parse", "--verify", "--quiet", "HEAD"], cwd=clone, check=False).returncode != 0
    if is_empty:
        _git(arguments=["checkout", "--quiet", "-b", DEFAULT_BRANCH], cwd=clone)

    files = render_repository_template(dandiset_id=dandiset_id, codebase_ref=codebase_ref)
    if not (clone / ".datalad" / "config").exists():
        files.update({path: content.encode() for path, content in datalad_dataset_files().items()})
    for relative, content in files.items():
        target = clone / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    _git(arguments=["add", "--", *files], cwd=clone)
    if _git(arguments=["diff", "--cached", "--quiet"], cwd=clone, check=False).returncode == 0:
        return False
    message = "Initialize DANDI Validations repository" if is_empty else "Sync repository template"
    _git(
        arguments=[
            "-c",
            "user.name=github-actions[bot]",
            "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit",
            "--quiet",
            "-m",
            f"{message}\n\nFrom {CODEBASE_URL} at {codebase_ref}.",
        ],
        cwd=clone,
    )
    _git(arguments=["push", "--quiet", "origin", f"HEAD:refs/heads/{DEFAULT_BRANCH}"], cwd=clone)
    return True


def ensure_repositories(
    *,
    dandiset_ids: list[str],
    token: str,
    codebase_ref: str,
    organization: str = ORGANIZATION,
    remote_url_template: str = DEFAULT_REMOTE_URL_TEMPLATE,
    existing_only: bool = False,
    github: GitHub | None = None,
) -> dict[str, str]:
    """
    Create any missing Dandiset repositories, configure them and sync the template into them.

    Each takes no pull requests, issues, projects or wiki (see ``GitHub.configure_repository``).

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to ensure.
    token : str
        A token that can administer the organization.
    codebase_ref : str
        The ref of this repository that the repositories' workflow uses.
    organization : str, default="dandi-validations"
        The organization.
    remote_url_template : str, default=DEFAULT_REMOTE_URL_TEMPLATE
        The repositories' URL, with ``{token}``, ``{organization}`` and ``{repository}`` fields.
    existing_only : bool, default=False
        Whether to only sync the repositories that exist, without creating the missing ones.
    github : GitHub or None, default=None
        The GitHub API client, if not one for ``token``.

    Returns
    -------
    dict[str, str]
        The outcome for each Dandiset (``created``, ``updated``, ``unchanged``, ``missing`` or
        ``error: ...``).

    """
    github = github or GitHub(token=token, organization=organization)
    outcomes = {}
    with tempfile.TemporaryDirectory(prefix="dandi-validations-sync-") as temporary_directory:
        work_directory = pathlib.Path(temporary_directory)
        for dandiset_id in dandiset_ids:
            try:
                created = False
                if not github.repository_exists(dandiset_id):
                    if existing_only:
                        outcomes[dandiset_id] = "missing"
                        continue
                    github.create_repository(dandiset_id)
                    created = True
                else:
                    github.configure_repository(dandiset_id)
                remote_url = remote_url_template.format(token=token, organization=organization, repository=dandiset_id)
                changed = sync_repository(
                    dandiset_id=dandiset_id,
                    remote_url=remote_url,
                    codebase_ref=codebase_ref,
                    work_directory=work_directory,
                )
                outcomes[dandiset_id] = "created" if created else ("updated" if changed else "unchanged")
            # One broken repository must not stop the sweep.
            except Exception as error:  # noqa: BLE001
                outcomes[dandiset_id] = f"{_ERROR_OUTCOME_PREFIX}{str(error).replace(token, '***')}"
            _log.info("%s: %s", dandiset_id, outcomes[dandiset_id])
    return outcomes


def _served_manifest(url: str, /) -> ManifestVersion | None:
    """
    Read the headers of a manifest that the archive's bucket serves publicly with an asset in it.

    Parameters
    ----------
    url : str
        The manifest's URL.

    Returns
    -------
    ManifestVersion or None
        Its version, or ``None`` when the bucket refuses it (e.g., an embargoed Dandiset's) or it
        lists no asset, so that a job would have nothing to validate.

    """
    try:
        manifest = describe_manifest(url)
    except ManifestNotFoundError:
        return None
    return manifest if manifest.size > _EMPTY_MANIFEST_SIZE else None


def _latest_provenance(*, github: GitHub, dandiset_id: str, capsule_tag: str) -> dict:
    description = github.read_file(repository=dandiset_id, path=DATASET_DESCRIPTION, ref=capsule_tag)
    return json.loads(description).get(PROVENANCE_KEY, {}) if description is not None else {}


def _is_recorded_manifest(*, current: ManifestVersion, recorded_url: str | None) -> bool:
    """
    Tell, without downloading either, whether a manifest is the one that a run recorded reading.

    Parameters
    ----------
    current : ManifestVersion
        The manifest the archive serves now.
    recorded_url : str or None
        The URL of the S3 version that the run read, as its provenance records it.

    Returns
    -------
    bool
        Whether it is the same S3 version, or another with the same bytes.
        ``False`` when that cannot be told without downloading it.

    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(recorded_url or "").query)
    recorded_version_id = query.get("versionId", [None])[0]
    if recorded_url is None or recorded_version_id is None:
        return False
    if current.version_id == recorded_version_id:
        return True
    # The archive also writes a manifest again with the same bytes, which keep their ETag.
    try:
        recorded = describe_manifest(recorded_url)
    except ManifestNotFoundError:
        # The bucket does not keep every earlier version.
        return False
    return current.etag is not None and current.etag == recorded.etag


def _served_assets(*, dandiset_id: str, dandiset_version: str) -> list[dict]:
    try:
        manifest = fetch_assets_jsonld(dandiset_id=dandiset_id, dandiset_version=dandiset_version)
    except ManifestNotFoundError:
        return []
    return parse_assets_jsonld(manifest.content)


def _find_change(
    *,
    github: GitHub,
    dandiset_id: str,
    dandiset_version: str,
    pipeline: Pipeline,
    parameters: ParameterSet,
) -> Change:
    current = _served_manifest(
        ASSETS_JSONLD_URL_TEMPLATE.format(dandiset_id=dandiset_id, dandiset_version=dandiset_version),
    )
    if current is None:
        return "unavailable"
    provenance = _latest_provenance(github=github, dandiset_id=dandiset_id, capsule_tag=pipeline.capsule_tag)
    if not provenance:
        return "new"

    inputs = functools.partial(
        capsule_inputs,
        pipeline=pipeline,
        parameters=parameters,
        dandiset_version=dandiset_version,
    )
    # The files are compared last, since their digest may take downloading the manifest.
    if not ran_on(provenance=provenance, inputs=inputs(digest=provenance.get("source_digest", ""))):
        return "changed"
    if _is_recorded_manifest(current=current, recorded_url=provenance.get("sourcedata", {}).get("manifest_url")):
        return "unchanged"
    assets = _served_assets(dandiset_id=dandiset_id, dandiset_version=dandiset_version)
    if not assets:
        return "unavailable"
    return "unchanged" if ran_on(provenance=provenance, inputs=inputs(digest=source_digest(assets))) else "changed"


def find_changes(
    *,
    dandiset_ids: list[str],
    token: str,
    organization: str = ORGANIZATION,
    dandiset_version: str = DEFAULT_DANDISET_VERSION,
    params_key: str = DEFAULT_PARAMS_KEY,
    pipeline: Pipeline | None = None,
    github: GitHub | None = None,
) -> dict[str, str]:
    """
    Find what each Dandiset holds that its capsule has not validated, without starting its job.

    The capsule is that of the pinned image and this version of dandi-validations, on the branch of
    the Dandiset's repository that its tag names. The provenance of its latest run names the inputs
    that the job compares before it runs again (see ``is_up_to_date``). Among them are the S3 version
    of the manifest that the run read and the digest of the files listed in it. A manifest is only
    downloaded, to compare that digest, when both its S3 version and its ETag differ from those.

    A run is compared whatever its outcome. A run that failed is not found changed until its inputs
    change, since most such failures would recur (an asset that cannot be streamed, a time limit).

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to read.
    token : str
        A token that can read the repositories.
    organization : str, default="dandi-validations"
        The organization.
    dandiset_version : str, default="draft"
        The Dandiset version to compare.
    params_key : str, default="default"
        The registered parameter set that the jobs run with.
    pipeline : Pipeline or None, default=None
        The pipeline, if not the pinned one.
    github : GitHub or None, default=None
        The GitHub API client, if not one for ``token``.

    Returns
    -------
    dict[str, str]
        What was found for each Dandiset. It is ``new`` when its capsule has no run yet, ``changed``
        when the latest run had other inputs, and ``unchanged`` when it had these. It is
        ``unavailable`` when the archive serves no public manifest with assets for the Dandiset
        version, so that its job would have nothing to validate, and ``error: ...`` when it could not
        be told.

    """
    github = github or GitHub(token=token, organization=organization)
    pipeline = pipeline if pipeline is not None else load_pipeline()
    parameters = load_parameters(params_key)
    changes: dict[str, str] = {}
    for dandiset_id in dandiset_ids:
        try:
            changes[dandiset_id] = _find_change(
                github=github,
                dandiset_id=dandiset_id,
                dandiset_version=dandiset_version,
                pipeline=pipeline,
                parameters=parameters,
            )
        # One Dandiset that cannot be told must not stop the others.
        except Exception as error:  # noqa: BLE001
            changes[dandiset_id] = f"{_ERROR_OUTCOME_PREFIX}{error}"
        _log.info("%s: %s", dandiset_id, changes[dandiset_id])
    counts = collections.Counter("error" if is_error(change) else change for change in changes.values())
    _log.info("Of %d Dandisets: %s.", len(changes), ", ".join(f"{count} {change}" for change, count in counts.items()))
    return changes


def dispatch_validations(
    *,
    dandiset_ids: list[str],
    token: str,
    organization: str = ORGANIZATION,
    force: bool = False,
    dandiset_version: str = DEFAULT_DANDISET_VERSION,
    github: GitHub | None = None,
) -> dict[str, str]:
    """
    Start the Validate workflow of Dandiset repositories.

    Parameters
    ----------
    dandiset_ids : list[str]
        The Dandisets whose repositories to dispatch.
    token : str
        A token that can run the repositories' workflows.
    organization : str, default="dandi-validations"
        The organization.
    force : bool, default=False
        Whether the jobs validate even if their capsule already validated the same inputs.
    dandiset_version : str, default="draft"
        The Dandiset version to validate.
    github : GitHub or None, default=None
        The GitHub API client, if not one for ``token``.

    Returns
    -------
    dict[str, str]
        The outcome for each Dandiset (``dispatched`` or ``error: ...``). GitHub answers 404 both for
        a repository that does not exist and for one without the Validate workflow, so the error
        says which it was and what to run.

    """
    github = github or GitHub(token=token, organization=organization)
    outcomes = {}
    for dandiset_id in dandiset_ids:
        try:
            github.dispatch_workflow(
                repository=dandiset_id,
                workflow=VALIDATE_WORKFLOW_FILE,
                ref=DEFAULT_BRANCH,
                inputs={"force": json.dumps(force), "dandiset_version": dandiset_version},
            )
            outcomes[dandiset_id] = "dispatched"
        except requests.HTTPError as error:
            outcomes[dandiset_id] = _dispatch_error(github=github, dandiset_id=dandiset_id, error=error)
        # A dropped connection or a timeout for one Dandiset must not stop the sweep.
        except requests.RequestException as error:
            outcomes[dandiset_id] = f"{_ERROR_OUTCOME_PREFIX}{error}"
        _log.info("%s: %s", dandiset_id, outcomes[dandiset_id])
    return outcomes


def is_error(outcome: str, /) -> bool:
    """
    Check whether the outcome of a Dandiset reports a failure.

    Parameters
    ----------
    outcome : str
        An outcome, as ``ensure_repositories`` and ``dispatch_validations`` return them.

    Returns
    -------
    bool
        Whether it is an error.

    """
    return outcome.startswith(_ERROR_OUTCOME_PREFIX)


def _dispatch_error(*, github: GitHub, dandiset_id: str, error: requests.HTTPError) -> str:
    response = error.response
    if response is None or response.status_code != 404:
        return f"{_ERROR_OUTCOME_PREFIX}{error}"
    repository = f"{github.organization}/{dandiset_id}"
    if not github.repository_exists(dandiset_id):
        message = (
            f"there is no repository {repository} (or the token cannot see it). "
            "Run Make one repository for it first."
        )
    else:
        message = (
            f"{repository} has no {VALIDATE_WORKFLOW_FILE} on {DEFAULT_BRANCH} (or the token cannot run it). "
            "Run Make one repository for it to sync its template."
        )
    return f"{_ERROR_OUTCOME_PREFIX}{message}"
