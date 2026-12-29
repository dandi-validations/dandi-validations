# Tests

## The expected repositories

The integration tests run on two examples, so that what a job should produce can be read here, file by file.

| | Dandiset | What it shows |
| --- | --- | --- |
| [`expected_repository_1/`](expected_repository_1) | **000006** | A Dandiset as most are. Its capsule runs the image's `dandi-validation` command, and its `code/` holds nothing but the specification and the parameters. |
| [`expected_repository_2/`](expected_repository_2) | **000027** | A Dandiset that adds a step of its own. Its `main` holds the step and the script it runs in `code/`, and its capsule runs that step after the validation. |

**Input:** two directories hold what a job on an example starts from.
Neither is a capsule, nor laid out as one: a capsule is what the job makes of them, in the expected repository.

```
tests/
├── example_dandiset/            ← the Dandiset, as the archive's S3 bucket serves its draft (dandisets/{dandiset_id}/draft/)
│   ├── 000006/
│   │   ├── assets.jsonld
│   │   └── dandiset.yaml
│   └── 000027/
│       ├── assets.jsonld
│       └── dandiset.yaml
└── example_dandiset_steps/      ← what a Dandiset's repository adds on its main, for its own capsules
    └── 000027/
        └── code/
            ├── steps.toml
            └── count_issues_by_file.py
```

- [`example_dandiset/{dandiset_id}/`](example_dandiset) is the archive's S3 manifest of the Dandiset's draft (`assets.jsonld`, pretty-printed for reading, and `dandiset.yaml`).
  The `assets.jsonld` of 000006 is cut down to the first three sessions of the first two subjects, so that a run streams only six files.
  That of 000027 lists the Dandiset's one file.
  They are frozen so that the expectations don't drift with the archive.
  Jobs read them instead of S3 (`dandi-validations run --manifest ...`), from a copy in the test's temporary directory.
  Each `dandiset.yaml` is exactly the S3 version that `EXAMPLES` of [`conftest.py`](conftest.py) names, which jobs record and download it from.
  A capsule holds both under its `sourcedata/`: the manifest as `sourcedata/{dandiset_id}.assets.jsonld`, and the `dandiset.yaml` in the dataset minted from it, `sourcedata/{dandiset_id}/`.
- [`example_dandiset_steps/000027/code/`](example_dandiset_steps/000027/code) is the one operation that is the second example's own: `steps.toml` names a step that its capsules run after the validation, and `count_issues_by_file.py` is the script that the step runs.
  The maintainers of a Dandiset's repository, `dandi-validations/{dandiset_id}`, commit such files to `code/` on its `main`, and the tests do so before the job.
  They show again in [`expected_repository_2/main/code/`](expected_repository_2/main/code), and the script in the capsule's `code/`, where the step finds it.
  The first example has none, as most Dandisets.

**Expected repository:** each shows what the Dandiset's repository, `https://github.com/dandi-validations/{dandiset_id}`, holds after one validation.
It has one directory per branch:

- `main/` is the derivative dataset, with the capsule's submodule in `derivatives/capsules/`, and its second one in `derivatives/latest/`.
  That of the second example also holds its own steps, in [`code/`](expected_repository_2/main/code).
- `d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.1x0.1.0v0.1.0/` is the capsule's branch, named by the image's tag and the version of dandi-validations ([first](expected_repository_1/d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.1x0.1.0v0.1.0), [second](expected_repository_2/d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.1x0.1.0v0.1.0)). It is a study dataset with these side by side:
  - `code/` holds the run of the capsule (`run.sh`, the two `generic-stamped-capsule dandi-validations` commands that the job ran), the specification they read (`capsule.toml`, which says how the image's `dandi-validation` command is called), the parameters, and in `envs/` the registration of the image.
    That of the second example also holds `count_issues_by_file.py`, and its `capsule.toml` the step that runs it.
  - `logs/` holds duct's records of each step in a directory of its own (`validate/`, and `issues-by-file/` in the second example, each with `duct_info.json`, `duct_usage.jsonl`, `duct_stdout`, `duct_stderr`), the image's versions (`container_versions.json`), the run's record (`run.json`), and what the run and the minting of the dataset printed (`run.log`, `source-{dandiset_id}.log`).
  - `derivatives/` holds every result in `validation.jsonl`, the same gzipped in `validation.jsonl.gz`, and their counts by severity, validator and standard in `validation_summary.txt` (`dandi validate --summary`).
    `dandi validate` writes the results in whatever order its workers finish, so they are compared sorted by file, then issue.
    That of the second example also holds what its own step wrote, `issues_by_file.tsv`.
  - `sourcedata/` holds the example's manifest (`{dandiset_id}.assets.jsonld`), the URL of its `dandiset.yaml` (`{dandiset_id}.files.jsonl`), and in `{dandiset_id}/` the dataset minted from them: a link to the annexed key of each file validated, and of the `dandiset.yaml`, the only file the run downloads.

[`test_expected_output.py`](test_expected_output.py) checks each with three tests.
The first two run a job offline against local stand-ins for github.com, and compare what it makes with the expected repository.
The third checks the expected repository itself.
Two more check what the two are there to show: that a capsule's `run.sh` runs it again, and what each capsule's `code/` holds.

- `test_claimed_capsule_matches_expected_repository` forms and claims the capsule without running it.
  The repository must then hold everything the expected repository holds besides what the run writes: `logs/`, `derivatives/`, `code/envs/` and `sourcedata/{dandiset_id}/` in the capsule, and `derivatives/latest/` in `main`. The run itself registers the image in the capsule's `.datalad/config`, adds its key to the capsule's `dataset_description.json`, and registers the submodule of `derivatives/latest/` in `main`'s `.gitmodules`, so those files are only checked to be there.
- `test_validated_capsule_matches_expected_repository` runs the job for real, streaming the Dandiset's files from S3, and compares the whole repository. It needs Apptainer and the examples' image (see below), so it is marked `container` and skipped without them. The **EndToEnd** job runs it through [`scripts/e2e_local.sh`](../scripts/e2e_local.sh), which builds that image, or pulls it from GHCR once `pipeline.json` pins a newer one. Any directory that holds it as `dandi-validation_{version code}.sif`, named by `DANDI_VALIDATIONS_IMAGE_CACHE`, does too, such as one the image's release was downloaded into.
- `test_expected_repository_is_a_valid_bids_dataset` lays the expected repository out as a clone of `main` with its submodules checked out, and runs the BIDS validator (`bids-validator-deno`) on `main` and on the capsule in `derivatives/capsules/`, each on its own.
  The validator must report no error for either.
  It needs the validator, which the `test` extra installs, and is skipped without it.
- `test_a_capsule_is_run_again_from_a_clone_by_its_script` clones the first example's capsule once a job validated it, and runs `bash code/run.sh` in the clone, which holds neither the image nor any content of the Dandiset. The Dandiset's folder is left as it is minted, the validation runs again, and its results must be the same. It is marked `container` too.
- `test_a_capsule_holds_only_the_code_of_its_own_operation` checks that the first capsule's `code/` holds no script but its `run.sh`, that the second's also holds its Dandiset's own, and that the Dandiset is all that differs between the two `run.sh`.

## A live Dandiset

[`test_live_dandiset.py`](test_live_dandiset.py) runs the same job on a Dandiset as the archive holds it now, which the expected repositories cannot show.
It reads the Dandiset's current manifest from S3, streams every file it lists, and checks what a reader of the repository relies on: both submodules pinned to the capsule's branch, the capsule's files, the `datalad containers-run` record, a link and a recorded S3 URL for every asset, the URL of the manifest's S3 version, and a row of the capsule table that counts every file as streamed.
A second run must skip.
It runs the image that `pipeline.json` pins, not the examples', so it is the test that checks a new image.
It is marked `container` and `network`, and is skipped without the image or without a Dandiset in `DANDI_VALIDATIONS_LIVE_DANDISET`.
`scripts/e2e_local.sh DANDISET_ID` provides both, building the image from `pixi.lock`, and the **EndToEnd** job runs it on Dandiset 000006.

## How the expected repositories are shown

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
| `<varies>` | measurements and host details in each `duct_info.json` and in `run.json` |

Logs that hold progress output and samples taken during the run (each step's `duct_stdout`, `duct_stderr` and `duct_usage.jsonl`, `run.log` and `source-{dandiset_id}.log`) show one run of the container test, from whichever machine last regenerated them.
Only their presence is checked.

The rest is fixed in [`conftest.py`](conftest.py), which its `build_example_world` applies:
- the clock, 2026-11-05T20:31:05Z
- the GitHub Actions run, run 1, attempt 1, of `dandi-validations/{dandiset_id}`
- the image digest (`sha256:000...`) and the dandi-validations commit (`000...`)
- the version of dandi-validations, its first release 0.1.0, so that a release doesn't rename the capsule's branch and directory here
- the image, `d0.82.0s0.14.0n0.7.2p4.2.0h6.3.0b3.1.1x0.1.0` (`EXAMPLE_VERSION_CODE`), the first that holds the `dandi-validation` command, in place of the one `pipeline.json` pins, so that a new image doesn't rename the capsule's branch or change the results here.

The keys in `sourcedata/` are the frozen examples', so they are shown as they are.
Each example's manifest is a copy that no S3 version serves, so no URL is recorded for it.

To regenerate the expected repositories after an intended change, run the following and review the diff before committing it.
Without the image, the first command updates everything but the run's outputs.

```bash
DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1 python -m pytest tests/test_expected_output.py
DANDI_VALIDATIONS_REGENERATE_EXPECTED_OUTPUT=1 bash scripts/e2e_local.sh 000006
```

A new image in `pipeline.json` changes nothing here, so the pull requests of the **Update container** workflow leave the expected repositories as they are.
To move the examples to a newer image on purpose, set `EXAMPLE_VERSION_CODE` to one that is published, or that `pipeline.json` pins, and run the second command, which replaces both expected repositories, renamed directories included.
Then replace the old code wherever this file names it.

[`test_branches.py`](test_branches.py) checks, on the first example, how capsule branches and `main`'s submodules behave across jobs.
It covers other runners, reruns, deleted branches, what `derivatives/latest/` holds, moving submodules and `latest` from where earlier versions held them into `derivatives/capsules/` and `derivatives/latest/`, the template sync, the collect step, and downloading a capsule's image and manifest from where they are published.
It also runs the BIDS validator on a repository a job made, and on its capsule.
It also checks that capsules record the URL of a manifest they share once between them.

## Unit tests

The other test files check single functions on small synthetic inputs (see [`conftest.py`](conftest.py)).
They cover version codes, manifests, templates, the command line, the capsule table, the steps of a Dandiset's own ([`test_steps.py`](test_steps.py)), and capsule behavior without git.
[`test_image_command.py`](test_image_command.py) runs the image's `dandi-validation` command outside the image, with stand-ins for `dandi` and for the image's versions script.
[`test_run_script.py`](test_run_script.py) checks the two commands of a capsule's `code/run.sh`, which are the group that this package adds to the `generic-stamped-capsule` command line: `setup` mints the first example's dataset for real, and `validate`, which runs the image, is checked for what it refuses.
