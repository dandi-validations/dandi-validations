"""
Do the steps of ``run.sh`` that are written in Python.

This runs INSIDE the dandi-validation image, on the image's Python, with the standard library
only. It is copied into every job capsule's ``code/`` directory beside ``run.sh``, so the capsule
holds the exact code that ran.

Usage: ``python run_steps.py STEP ARGUMENT...`` (``python run_steps.py --help`` lists the steps).
"""

import argparse
import gzip
import importlib.metadata
import json
import pathlib
import shutil
import sys
import urllib.request

# What of the image's version record the run's log shows.
IMAGE_VERSION_FIELDS = ("validator_versions", "tool_versions", "git", "git_annex")
SHA256_DIGEST = "dandi:sha2-256"
DOWNLOAD_TIMEOUT_SECONDS = 120
# What a run reports of a file that the manifest gives no SHA-256 digest. dandi validate --load only
# takes dandi-cli's own validators, so the result names dandi, and its ID names DANDI Validations.
SHA256_MISSING_ID = "DANDI_VALIDATIONS.FILE_SHA256_MISSING"
SHA256_MISSING_MESSAGE = (
    "The Dandiset's manifest gives this file no SHA-256 digest (dandi:sha2-256), which streaming it needs, "
    "so it was not validated."
)


class UnstreamableAssetsError(ValueError):
    """Signal assets that cannot be streamed, since they have no blob on S3."""


def read_parameter(*, parameters_file: pathlib.Path, name: str) -> object:
    """
    Read one parameter of the capsule's parameter set.

    Parameters
    ----------
    parameters_file : pathlib.Path
        The parameter set, a JSON file in the capsule's ``code/``.
    name : str
        The parameter's name.

    Returns
    -------
    object
        Its value.

    """
    return json.loads(parameters_file.read_text())[name]


def read_image_versions(versions_file: pathlib.Path, /) -> dict:
    """
    Read what the image records about the software it holds, for the run's log.

    Parameters
    ----------
    versions_file : pathlib.Path
        The image's version record, which ``dandi-validation-versions`` wrote when it was built.

    Returns
    -------
    dict
        The versions of the validators, of the tools, of git and of git-annex.

    """
    versions = json.loads(versions_file.read_text())
    return {field: versions[field] for field in IMAGE_VERSION_FIELDS}


def _s3_blob_urls(asset: dict, /) -> list[str]:
    return [url for url in asset.get("contentUrl", []) if "amazonaws.com" in url and "/blobs/" in url]


def _without_sha256(assets: list[dict], /) -> list[dict]:
    return [asset for asset in assets if _s3_blob_urls(asset) and not asset.get("digest", {}).get(SHA256_DIGEST)]


def build_addurls_records(assets: list[dict], /) -> list[dict[str, str]]:
    """
    List the fields of each asset that ``datalad addurls`` needs, as it reads them.

    An asset whose blob the manifest gives no SHA-256 digest is left out, since its git-annex key is
    made from it (see ``sha256_missing_results``).

    Parameters
    ----------
    assets : list[dict]
        The assets of the Dandiset's ``assets.jsonld`` manifest.

    Returns
    -------
    list[dict[str, str]]
        One flat record per asset that is streamed, with its ``path``, ``size``, ``sha256`` and the
        ``url`` of its blob on S3.

    Raises
    ------
    UnstreamableAssetsError
        If an asset has no blob on S3 (e.g., a Zarr asset).

    """
    unstreamable = [asset.get("path") for asset in assets if not _s3_blob_urls(asset)]
    if unstreamable:
        message = f"{len(unstreamable)} assets have no blob on S3, so they cannot be streamed: {unstreamable}"
        raise UnstreamableAssetsError(message)
    left_out = {id(asset) for asset in _without_sha256(assets)}
    return [
        {
            "path": asset["path"],
            "size": str(asset["contentSize"]),
            "sha256": asset["digest"][SHA256_DIGEST],
            "url": _s3_blob_urls(asset)[0],
        }
        for asset in assets
        if id(asset) not in left_out
    ]


def _dandi_version() -> str:
    try:
        return importlib.metadata.version("dandi")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def sha256_missing_results(*, assets: list[dict], dataset_directory: pathlib.Path) -> list[dict]:
    """
    Report each file that is not streamed, since the manifest gives its blob no SHA-256 digest.

    Each is a result as ``dandi validate --format json_lines`` writes one, of severity ``ERROR``,
    so that the results, their summary and the tables made from them count it.

    Parameters
    ----------
    assets : list[dict]
        The assets of the Dandiset's ``assets.jsonld`` manifest.
    dataset_directory : pathlib.Path
        The dataset that the run mints and validates, where the file would have been.

    Returns
    -------
    list[dict]
        One result per such file, in the manifest's order.

    """
    dataset = dataset_directory.resolve()
    origin = {
        "standard": None,
        "standard_schema_version": None,
        "standard_version": None,
        "type": "VALIDATION",
        "validator": "dandi",
        "validator_version": _dandi_version(),
    }
    return [
        {
            "asset_paths": None,
            "dandiset_path": str(dataset),
            "dataset_path": None,
            "id": SHA256_MISSING_ID,
            "message": SHA256_MISSING_MESSAGE,
            "metadata": None,
            "origin": origin,
            "path": str(dataset / asset["path"]),
            "path_regex": None,
            "record_version": "1",
            "scope": "file",
            "severity": "ERROR",
            "within_asset_paths": None,
        }
        for asset in _without_sha256(assets)
    ]


def read_assets(manifest_file: pathlib.Path, /) -> list[dict]:
    """
    Read the assets of the Dandiset's manifest.

    Parameters
    ----------
    manifest_file : pathlib.Path
        The ``assets.jsonld`` manifest in the capsule's ``sourcedata/``.

    Returns
    -------
    list[dict]
        Its assets.

    """
    return json.loads(manifest_file.read_text())


def download(*, url: str, destination: pathlib.Path) -> None:
    """
    Download a file.

    Parameters
    ----------
    url : str
        Where to download it from. A ``file://`` URL is read too, as a frozen copy of a Dandiset's
        ``dandiset.yaml`` is given by one.
    destination : pathlib.Path
        Where to write it.

    """
    with (
        urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response,  # noqa: S310
        destination.open("wb") as file,
    ):
        shutil.copyfileobj(response, file)


def write_gzipped(*, source: pathlib.Path, destination: pathlib.Path) -> None:
    """
    Write a gzipped copy of a file.

    The copy records neither the file's name nor a time, so the same content always gives the same
    copy.

    Parameters
    ----------
    source : pathlib.Path
        The file to copy.
    destination : pathlib.Path
        Where to write its gzipped copy.

    """
    with (
        source.open("rb") as file,
        destination.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=0) as compressed,
    ):
        shutil.copyfileobj(file, compressed)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run_steps.py", description="Do one step of run.sh.")
    steps = parser.add_subparsers(dest="step", required=True)

    parameter_parser = steps.add_parser("parameter", help="Print one parameter of the parameter set.")
    parameter_parser.add_argument("parameters_file", type=pathlib.Path)
    parameter_parser.add_argument("name")

    versions_parser = steps.add_parser("image-versions", help="Print the versions the image records, as JSON.")
    versions_parser.add_argument("versions_file", type=pathlib.Path)

    records_parser = steps.add_parser("addurls-records", help="Print the manifest as records for datalad addurls.")
    records_parser.add_argument("manifest_file", type=pathlib.Path)

    count_parser = steps.add_parser("count-streamed", help="Print how many assets of the manifest are streamed.")
    count_parser.add_argument("manifest_file", type=pathlib.Path)

    missing_parser = steps.add_parser(
        "sha256-missing-results",
        help="Print a result for each file without a SHA-256 digest, as JSON Lines.",
    )
    missing_parser.add_argument("manifest_file", type=pathlib.Path)
    missing_parser.add_argument("dataset_directory", type=pathlib.Path)

    download_parser = steps.add_parser("download", help="Download a file.")
    download_parser.add_argument("url")
    download_parser.add_argument("destination", type=pathlib.Path)

    gzip_parser = steps.add_parser("gzip", help="Write a gzipped copy of a file.")
    gzip_parser.add_argument("source", type=pathlib.Path)
    gzip_parser.add_argument("destination", type=pathlib.Path)
    return parser


def _run_step(arguments: argparse.Namespace, /) -> None:
    if arguments.step == "parameter":
        print(read_parameter(parameters_file=arguments.parameters_file, name=arguments.name))
    elif arguments.step == "image-versions":
        print(json.dumps(read_image_versions(arguments.versions_file), indent=2))
    elif arguments.step == "addurls-records":
        json.dump(build_addurls_records(read_assets(arguments.manifest_file)), sys.stdout)
    elif arguments.step == "count-streamed":
        print(len(build_addurls_records(read_assets(arguments.manifest_file))))
    elif arguments.step == "sha256-missing-results":
        assets = read_assets(arguments.manifest_file)
        for result in sha256_missing_results(assets=assets, dataset_directory=arguments.dataset_directory):
            print(json.dumps(result, sort_keys=True))
    elif arguments.step == "download":
        download(url=arguments.url, destination=arguments.destination)
    elif arguments.step == "gzip":
        write_gzipped(source=arguments.source, destination=arguments.destination)


def main(argv: list[str] | None = None, /) -> int:
    """
    Do one step of ``run.sh``.

    Parameters
    ----------
    argv : list[str] or None, default=None
        The step and its arguments, if not those of this process.

    Returns
    -------
    int
        The exit code, which is 1 when the step fails, with the reason on standard error.

    """
    arguments = _build_parser().parse_args(argv)
    try:
        _run_step(arguments)
    except (OSError, KeyError, ValueError) as error:
        print(f"run_steps.py {arguments.step}: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
