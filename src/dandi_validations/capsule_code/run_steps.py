"""
Do the steps of ``run.sh`` that are written in Python.

This runs INSIDE the dandi-validation image, on the image's Python, with the standard library
only. It is copied into every job capsule's ``code/`` directory beside ``run.sh``, so the capsule
holds the exact code that ran.

Usage: ``python run_steps.py STEP ARGUMENT...`` (``python run_steps.py --help`` lists the steps).
"""

import argparse
import gzip
import json
import pathlib
import shutil
import sys
import urllib.request

# What of the image's version record the run's log shows.
IMAGE_VERSION_FIELDS = ("validator_versions", "tool_versions", "git", "git_annex")
SHA256_DIGEST = "dandi:sha2-256"
DOWNLOAD_TIMEOUT_SECONDS = 120


class UnstreamableAssetsError(ValueError):
    """Signal assets that cannot be streamed, since they lack a SHA-256 digest or a blob on S3."""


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


def build_addurls_records(assets: list[dict], /) -> list[dict[str, str]]:
    """
    List the fields of each asset that ``datalad addurls`` needs, as it reads them.

    Parameters
    ----------
    assets : list[dict]
        The assets of the Dandiset's ``assets.jsonld`` manifest.

    Returns
    -------
    list[dict[str, str]]
        One flat record per asset, with its ``path``, ``size``, ``sha256`` and the ``url`` of its
        blob on S3.

    Raises
    ------
    UnstreamableAssetsError
        If an asset has no SHA-256 digest or no blob on S3 (e.g., a Zarr asset).

    """
    records = []
    unstreamable = []
    for asset in assets:
        sha256 = asset.get("digest", {}).get(SHA256_DIGEST)
        blob_urls = _s3_blob_urls(asset)
        if sha256 and blob_urls:
            record = {"path": asset["path"], "size": str(asset["contentSize"]), "sha256": sha256, "url": blob_urls[0]}
            records.append(record)
        else:
            unstreamable.append(asset.get("path"))
    if unstreamable:
        message = (
            f"{len(unstreamable)} assets have no SHA-256 digest or no blob on S3, "
            f"so they cannot be streamed: {unstreamable}"
        )
        raise UnstreamableAssetsError(message)
    return records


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

    count_parser = steps.add_parser("count-assets", help="Print how many assets the manifest lists.")
    count_parser.add_argument("manifest_file", type=pathlib.Path)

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
    elif arguments.step == "count-assets":
        print(len(read_assets(arguments.manifest_file)))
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
