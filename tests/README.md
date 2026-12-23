# Tests

## The expected output

The integration tests all run on one example, so that what a job should produce can be read here, file by file: **Dandiset 000006**.

**Input:** [`example_dandiset/000006/`](example_dandiset/000006) holds the archive's S3 manifest of the Dandiset's draft (`assets.jsonld`, pretty-printed for reading, and `dandiset.yaml`).
Its `assets.jsonld` is cut down to the first three sessions of the first two subjects, so that a run streams only six files.
It is frozen so that the expectations don't drift with the archive.
Jobs read it instead of S3 (`dandi-validations run --manifest ...`), from a copy in the test's temporary directory.
Its `dandiset.yaml` is exactly the S3 version that `EXAMPLE_DANDISET_YAML_URL` of [`conftest.py`](conftest.py) names, which jobs record and download it from.

**Expected output:** [`expected_output/`](expected_output) shows what the Dandiset's repository, `https://github.com/dandi-validations/000006`, holds after one validation.
It has one directory per branch:

- [`main/`](expected_output/main) is the derivative dataset, with the capsule's submodule in `derivatives/capsules/`, and its second one in `derivatives/latest/`.
- [`d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2v0.1.0/`](expected_output/d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2v0.1.0) is the capsule's branch, named by the image's tag and the version of dandi-validations. It is a study dataset with these side by side:
  - `code/` holds the specification of the run (`capsule.toml`), with its steps, the scripts of two of them (`check_image.py`, `summarize.py`) and the parameters, and in `envs/` the registration of the image.
  - `logs/` holds duct's records of each step in a directory of its own (`image/`, `validate/`, `summarize/`, each with `duct_info.json`, `duct_usage.jsonl`, `duct_stdout`, `duct_stderr`), the image's versions (`container_versions.json`), the run's record (`run.json`), and what the run and the minting of the dataset printed (`run.log`, `source-000006.log`).
  - `derivatives/` holds every result in `validation.jsonl`, the same gzipped in `validation.jsonl.gz`, and their counts by severity, validator and standard in `validation_summary.txt` (`dandi validate --summary`).
    `dandi validate` writes the results in whatever order its workers finish, so they are compared sorted by file, then issue.
  - `sourcedata/` holds the example's manifest (`000006.assets.jsonld`), the URL of its `dandiset.yaml` (`000006.files.jsonl`), and in `000006/` the dataset minted from them: a link to the annexed key of each of the 6 files validated, and of the `dandiset.yaml`, the only file the run downloads.

[`test_expected_output.py`](test_expected_output.py) checks it with three tests.
The first two run a job offline against local stand-ins for github.com, and compare what it makes with the expected output.
The third checks the expected output itself.

- `test_claimed_capsule_matches_expected_output` forms and claims the capsule without running it.
  The repository must then hold everything the expected output holds besides what the run writes: `logs/`, `derivatives/`, `code/envs/` and `sourcedata/000006/` in the capsule, and `derivatives/latest/` in `main`. The run itself registers the image in the capsule's `.datalad/config`, adds its key to the capsule's `dataset_description.json`, and registers the submodule of `derivatives/latest/` in `main`'s `.gitmodules`, so those files are only checked to be there.
- `test_validated_capsule_matches_expected_output` runs the job for real, streaming the Dandiset's files from S3, and compares the whole repository. It needs Apptainer and the example's image (see below), so it is marked `container` and skipped without them. The **EndToEnd** job runs it through [`scripts/e2e_local.sh`](../scripts/e2e_local.sh), which pulls that image from GHCR first. Any directory that holds it as `dandi-validation_{version code}.sif`, named by `DANDI_VALIDATIONS_IMAGE_CACHE`, does too, such as one the image's release was downloaded into.
- `test_expected_output_is_a_valid_bids_dataset` lays the expected output out as a clone of `main` with its submodules checked out, and runs the BIDS validator (`bids-validator-deno`) on `main` and on the capsule in `derivatives/capsules/`, each on its own.
  The validator must report no error for either.
  It needs the validator, which the `test` extra installs, and is skipped without it.

## A live Dandiset

[`test_live_dandiset.py`](test_live_dandiset.py) runs the same job on a Dandiset as the archive holds it now, which the expected output cannot show.
It reads the Dandiset's current manifest from S3, streams every file it lists, and checks what a reader of the repository relies on: both submodules pinned to the capsule's branch, the capsule's files, the `datalad containers-run` record, a link and a recorded S3 URL for every asset, the URL of the manifest's S3 version, and a row of the capsule table that counts every file as streamed.
A second run must skip.
It runs the image that `pipeline.json` pins, not the example's, so it is the test that checks a new image.
It is marked `container` and `network`, and is skipped without the image or without a Dandiset in `DANDI_VALIDATIONS_LIVE_DANDISET`.
`scripts/e2e_local.sh DANDISET_ID` provides both, building the image from `pixi.lock`, and the **EndToEnd** job runs it on Dandiset 000006.

## How the expected output is shown

Files are shown as GitHub shows them:
- submodules as a file holding `Subproject commit <commit>`
- symbolic links as a file holding `-> <target>`
- JSON logs indented
- a gzipped copy of a file as `<name, gzipped>`, e.g. `<validation.jsonl, gzipped>`, when it unpacks to exactly that file, and as what it unpacks to otherwise

Values that differ from run to run appear as placeholders:

| Placeholder | Stands for |
| --- | --- |
| `<datalad dataset id>` | the random ID `datalad create` gives each dataset |
| `<head of branch d0.82.0...>` | the capsule branch's latest commit, which main's submodules pin |
| `<annex key of the image>` | where git-annex keeps the image, which depends on the image's build |
| `<capsule>` | where the capsule was checked out on the runner, in result paths |
| `<tmp>`, `<image cache>`, `<python>` | the test's directory, the image's cache and the host's Python |
| `<identity of the run>` | generic-stamped-capsule's digest of the run's inputs, which names the image by its path |
| `<key of the image>`, `<sha256 of the image>` | the image's key and SHA-256, which depend on its build |
| `<varies>` | measurements and host details in `duct_info.json` and `run.json` |

Logs that hold progress output and samples taken during the run (`duct_stdout`, `duct_stderr`, `duct_usage.jsonl`, `run.log` and `source-000006.log`) show one run of the container test, from whichever machine last regenerated them.
Only their presence is checked.

The rest is fixed in [`conftest.py`](conftest.py), which its `world` fixture applies:
- the clock, 2026-11-05T20:31:05Z
- the GitHub Actions run, run 1, attempt 1, of `dandi-validations/000006`
- the image digest (`sha256:000...`) and the dandi-validations commit (`000...`)
- the version of dandi-validations, its first release 0.1.0, so that a release doesn't rename the capsule's branch and directory here
- the image, the published `d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2` (`EXAMPLE_VERSION_CODE`), in place of the one `pipeline.json` pins, so that a new image doesn't rename the capsule's branch or change the results here.

The keys in `sourcedata/` are the frozen example's, so they are shown as they are.
The example's manifest is a copy that no S3 version serves, so no URL is recorded for it.

To regenerate the expected output after an intended change, run the following and review the diff before committing it.
Without the image, the first command updates everything but the run's outputs.

```bash
DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1 python -m pytest tests/test_expected_output.py
DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1 bash scripts/e2e_local.sh 000006
```

A new image in `pipeline.json` changes nothing here, so the pull requests of the **Update container** workflow leave the expected output as it is.
To move the example to a newer image on purpose, set `EXAMPLE_VERSION_CODE` to one that is published and run the second command, which replaces the whole expected output, renamed directory included.
Then replace the old code wherever this file names it.

[`test_branches.py`](test_branches.py) checks, on the same example, how capsule branches and `main`'s submodules behave across jobs.
It covers other runners, reruns, deleted branches, what `derivatives/latest/` holds, moving submodules and `latest` from where earlier versions held them into `derivatives/capsules/` and `derivatives/latest/`, the template sync, the collect step, and downloading a capsule's image and manifest from where they are published.
It also runs the BIDS validator on a repository a job made, and on its capsule.
It also checks that capsules record the URL of a manifest they share once between them.

## Unit tests

The other test files check single functions on small synthetic inputs (see [`conftest.py`](conftest.py)).
They cover version codes, manifests, templates, the command line, the capsule table, and capsule behavior without git.
