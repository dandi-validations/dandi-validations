<p align="center">
  <img src="branding/dandi-validations-logo.svg" width="160" alt="DANDI Validations logo"/>
</p>

<h1 align="center">DANDI Validations</h1>

<p align="center">
  <a href="https://github.com/dandi-validations/dandi-validations/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/dandi-validations/dandi-validations/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/dandi-validations/dandi-validations/actions/workflows/daily_tests.yml"><img alt="Daily tests" src="https://github.com/dandi-validations/dandi-validations/actions/workflows/daily_tests.yml/badge.svg"></a>
  <a href="https://github.com/dandi-validations/dandi-validations/actions/workflows/daily_link_checker.yml"><img alt="Daily link checker" src="https://github.com/dandi-validations/dandi-validations/actions/workflows/daily_link_checker.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-yellow.svg"></a>
</p>

Running DANDI validation via DataLad-FUSE streaming adapters and collecting their records across this organization's repositories.

Every Dandiset gets its own repository, `https://github.com/dandi-validations/{dandiset_id}`, whose own GitHub Actions runner validates it with [`dandi validate --missing-file-content=stream`](https://github.com/dandi/dandi-cli/pull/1956).
Nothing is downloaded: the content-dependent validators (pynwb, nwbinspector) read only what they need, straight from S3.
Each run is recorded in a **capsule** per image and version of this code, laid out after [DANDI Compute's job capsules](https://github.com/dandi-compute/001697): a DataLad dataset on its own branch of the Dandiset's repository, which `main` holds as a submodule.
Each capsule is formed, minted, run and recorded by [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule), from a specification this code writes for each run.
What this repository keeps of its own is the operation, which is the image's `dandi-validation` command, and how a Dandiset's repository holds its capsules.
A capsule's `code/` therefore holds only what is its own: its run, as the two commands of `run.sh`, the specification and the parameters they read, and what the steps that a Dandiset adds of its own run.

The validation runs in a `dandi-validation` image that this repository mints on GHCR, tagged by its **validator version code** following the convention of [dandi/dandi-archive#2987](https://github.com/dandi/dandi-archive/pull/2987), e.g.
`ghcr.io/dandi-validations/dandi-validation:d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2`.

This repository holds the container recipe, the orchestration code and the template of the Dandiset repositories.
The records collected from them, a table of every capsule, live in [dandi-validations/dandi-validations-records](https://github.com/dandi-validations/dandi-validations-records), so that their commits stay out of this repository's history.

## Dandiset repositories

Each `https://github.com/dandi-validations/{dandiset_id}` is a BIDS derivative ([type 2](https://bids-specification.readthedocs.io/en/stable/common-principles.html#storage-of-derived-datasets)) dataset:

```
https://github.com/dandi-validations/{dandiset_id}/   (main)
├── dataset_description.json  ← the derivative dataset that collects the capsules
└── derivatives/
    ├── latest/
    │   └── pipeline-dandi+validate_tag-{tag}/  ← submodule: the newest successful capsule
    └── capsules/
        └── pipeline-dandi+validate_tag-{tag}/  ← submodule: branch {tag} of this repository
            ├── dataset_description.json  ← a study dataset: the provenance of its latest run
            ├── code/  ← run.sh, the run of the capsule: two `generic-stamped-capsule` commands,
            │   │        capsule.toml, the specification they read: how the image's
            │   │        dandi-validation command is called, and the Dandiset's own steps, if any,
            │   │        pipeline-dandi+validate_desc-default_parameters.json, the parameters,
            │   │        what the Dandiset's own steps run, if any,
            │   │        submitted_date-... (claim marker)
            │   └── envs/dandi-validation/image  ← the image, which holds the code of the validation
            ├── logs/  ← validate/ with duct's records of the validation, and {step}/ of each other step,
            │            container_versions.json, run.json, run.log, source-{dandiset_id}.log
            ├── derivatives/  ← validation.jsonl, as `dandi validate` writes it (plain text),
            │                   validation.jsonl.gz, the same gzipped (alone when the plain file would exceed 100 MiB),
            │                   and validation_summary.txt, its `--summary`
            └── sourcedata/  ← what the dataset to validate is minted from, and that dataset
                ├── {dandiset_id}.assets.jsonld  ← the manifest, as downloaded from S3 (annexed, with the URL of its S3 version)
                ├── {dandiset_id}.files.jsonl  ← the URL of the Dandiset's dandiset.yaml, which the manifest does not list
                └── {dandiset_id}/  ← the dataset the run validates, minted from them
                    ├── dandiset.yaml  ← annexed, with its S3 URL: the only file the run downloads
                    └── sub-.../...  ← every asset (annexed, with its S3 URL), streamed by dandi validate
```

- **Valid BIDS.** The [BIDS validator](https://github.com/bids-standard/bids-validator) accepts `main` and each capsule without a `.bidsignore`, each validated on its own (`bids-validator-deno derivatives/capsules/pipeline-dandi+validate_tag-{tag}`).
  Every directory of `main` and of a capsule is one that BIDS names.
  The validator does not look into `main`'s `derivatives/`, nor into a capsule's `code/`, `logs/`, `sourcedata/` or own `derivatives/`.
  `bids-validator-deno --recursive` finds no dataset directly in `main`'s `derivatives/`, which holds the capsules a level deeper.
  Capsules formed by versions 0.10.0 to 0.10.4 register their image in `envs/` at their root instead, which BIDS does not name, and keep doing so.
  Their `.bidsignore` names it.
  Those formed before version 0.8.0 register it in `envs/` without a `.bidsignore`.
- **Capsules on tag branches.** Each capsule is a DataLad dataset on the branch named by its tag. That is its image's tag, followed by `v` and the version of dandi-validations that formed it, e.g. `d0.82.0s0.14.0n0.7.2p4.2.0h6.2.0b3.0.2v0.6.0`. Capsules formed before version 0.6.0 joined their tags with `-`, as in `d0.82.0-s0.14.0-n0.7.2-p4.2.0-h6.2.0-b3.0.2-v0.5.0`, and keep those names. The branch holds `code/`, `logs/` and `derivatives/` at its root, the registration of its image (`code/envs/dandi-validation/image`, annexed), and the `[DATALAD RUNCMD]` records of every run: one that mints the Dandiset's dataset, and one that validates it. `datalad rerun --assume-ready inputs` reproduces any of them in any clone, without downloading the Dandiset. Branches are never merged. A new version of dandi-validations starts new branches. A capsule holds the latest validation of the Dandiset with its image and version of this code: a new run (after the Dandiset's files change, or a failure) replaces its contents in a new commit, so the branch's history keeps every earlier run.
- **Two `dataset_description.json`.** `main`'s describes the repository as a derivative dataset collecting the capsules. The template sync manages it. Each capsule's describes the capsule as a BIDS study dataset: it holds its raw data under `sourcedata/` and its results under `derivatives/`. A job writes it with the provenance of the run:
  - `GeneratedBy` names the run and generic-stamped-capsule, then dandi-cli, the image in BIDS's `Container` (tag and digest), and this code.
  - `SourceDatasets` names the Dandiset.
  - `DandiValidations` holds the run's inputs, image and six validator versions, and the S3 versions its manifest and `dandiset.yaml` were downloaded from.
  - `StampedCapsule` holds generic-stamped-capsule's record of the run: its specification, its source, and the key of its image.
- **sourcedata/** in each capsule holds the Dandiset as the run validated it.
  Its manifest (`{dandiset_id}.assets.jsonld`) is kept as it was downloaded from the archive's S3 bucket.
  The manifest is annexed, since a large Dandiset's manifest can take tens of megabytes.
  Its URL is that of the S3 version it was downloaded from, which stays downloadable after the draft changes.
  A run of its own mints the DataLad dataset to validate from it, in `sourcedata/{dandiset_id}/`, and records the manifest as its input and the dataset as its output.
  Each asset there is annexed by its SHA-256 key, with the URL of its blob on S3, and nothing is downloaded.
  An asset whose blob the manifest gives no SHA-256 digest is annexed by a key made from its URL instead, and validated like any other.
  An asset without a blob, such as a Zarr asset, cannot be minted, and fails the run.
  The Dandiset's `dandiset.yaml` is minted beside the assets, from the S3 version the claim names (`{dandiset_id}.files.jsonl`), since `dandi validate` finds the Dandiset's root by it.
  It is the only file that the validation downloads.
- **main** holds one git submodule per tag branch that has content, in `derivatives/capsules/`, pointing at this same repository and branch, pinned to the branch's latest commit. If a branch is deleted, the next run that is not skipped removes its submodule.
  Until then, `git submodule update --init` cannot get that capsule.
  The daily **Check submodules** workflow reports such a submodule, and **Dispatch one validation** with `force` removes it.
  git records a commit for a submodule, never a branch, so GitHub opens a capsule at the commit `main` pins, which is its branch's latest as of its last run.
  A capsule keeps its path from then on, so links to it stay valid when newer capsules arrive.
  Repositories formed before version 0.10.0 held their submodules directly in `derivatives/`, those formed before version 0.8.0 in `capsules/`, and the first ones at `main`'s root. Their next run moves them.
- **derivatives/latest/** holds a second submodule for the newest capsule that completed a validation, named as the capsule is.
  GitHub opens the capsule from it, where a symbolic link would only show its target.
  It is pinned to the commit of the capsule's last run that succeeded.
  Capsules are ordered by the version of dandi-validations that formed them, which every new image also bumps.
  A run moves `derivatives/latest/` only when it succeeds, and never back to an older version.
  So a pending or failed run, of a newer version or of the same capsule, does not hide the results before it.
  Each capsule is its own DataLad dataset on an unrelated branch, so each gets its own submodule in `derivatives/latest/`, which follows that branch alone.
  When a newer capsule takes over, the older one's submodule is removed, and none jumps between unrelated histories.
  `git submodule update --init` without a path checks that capsule out twice.
  Repositories formed before version 0.8.0 held it in `latest/`, at `main`'s root, and the first ones held `latest` as a symbolic link to the capsule's path. Their next run moves it.
- **Status** is read from what a capsule holds: *pending* (code only), *stalled* (claimed, nothing logged), *failed* (logs, no results), *successful* (results under `derivatives/`).
- **One clone, one annex.** On a runner, every capsule branch is a `git worktree` of the single clone of the repository, checked out at its submodule's path, so all of them share one object store and one git-annex. git-annex is initialized with `annex.private`, so ephemeral clones leave no trace.
  The capsules of a Dandiset share most of its files, and each file's S3 URL is recorded once for all of them.
- **Where the image downloads from.** Besides GHCR, each SIF is published as the release `sif-{version code}` of this repository, which needs no token to download. After a run, the job records that release's URL for the image's git-annex key, but only if the SHA-256 published with it matches the key.
- **Where content downloads from.** Each repository's `git-annex` branch holds only URLs: each image's release, each version of the manifest, and each of the Dandiset's files on S3. So `datalad get` fetches any of them in any clone.
- **Readable files.** Capsule files are kept in git, uncompressed, so they can be read on GitHub.
  Only the image, the manifest and the Dandiset's files are annexed. GitHub refuses files over 100 MiB, so a run whose results would exceed that keeps them gzipped only, in `validation.jsonl.gz`, which `gunzip` unpacks to `validation.jsonl`.
  Only a run whose results exceed 100 MiB even gzipped records no results and is left *failed*, saying so in its logs.

To get a Dandiset's latest results:

```bash
git clone https://github.com/dandi-validations/000006
cd 000006
git submodule update --init derivatives/latest  # the newest successful capsule, without the content of the Dandiset's files
dandi validate --load derivatives/latest/*/derivatives/validation.jsonl --summary
```

`git submodule update --init` without a path gets every capsule.

A capsule's run is its `code/run.sh`, whose two lines are all that a job runs in it, and all that differs between two capsules is the Dandiset:

```bash
generic-stamped-capsule dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006
generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000006
```

`generic-stamped-capsule` is the framework's command line, a click group, and `dandi-validations` is the group of commands that this package adds to it wherever it is installed.

- `setup` mints the Dandiset's dataset in its folder, from the manifest the capsule holds: every asset annexed with its S3 URL, none downloaded.
- `validate` validates that folder in the capsule's image, streaming, then runs the Dandiset's own steps, if any.

Each is a recorded operation of the capsule, which generic-stamped-capsule runs with `datalad run` and `datalad containers-run`, wrapped in duct.
Both read the rest (the image, the parameters, the steps) from the capsule's `code/capsule.toml`.

To run a capsule's validation again, with Apptainer and the dandi-validations of the capsule's tag (which brings DataLad, git-annex and generic-stamped-capsule):

```bash
datalad clone https://github.com/dandi-validations/000006
cd 000006
datalad get -n derivatives/capsules/pipeline-dandi+validate_tag-{tag}
cd derivatives/capsules/pipeline-dandi+validate_tag-{tag}
bash code/run.sh  # leaves the Dandiset's folder as it is minted, downloads the image, and streams the Dandiset
```

`datalad rerun --assume-ready inputs {commit}` runs any one of its `[DATALAD RUNCMD]` records again instead.

## How a job runs

On the runner of `https://github.com/dandi-validations/{dandiset_id}` (its **Validate** workflow), `dandi-validations run`, from a checkout of `main`, decides what to validate and where the capsule lives, and hands the rest to [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule):

1. **Plans the run.** It reads the Dandiset's manifest from the archive's S3 bucket (`dandisets/{id}/draft/assets.jsonld`), noting its S3 version, and notes the S3 version of the `dandiset.yaml` beside it. It checks the capsule's branch (the pinned image's tag and this code's version) out at the capsule's path as a worktree, or starts it. It stops there if the capsule's latest run already succeeded on the same inputs: the Dandiset version, the image's version code, the parameters and a digest of each asset's path, size and SHA-256.
2. **Writes the specification** of the run, `capsule.toml`: the Dandiset as its source, minted from the manifest with its `dandiset.yaml` beside its assets; the image, as the SIF published as a release of this repository; and the operation, which is one call of the image's `dandi-validation` command with the parameters, followed by the steps that the Dandiset's repository adds, if any. It also resolves the image's digest on GHCR, for the provenance it adds to the capsule's `dataset_description.json`.
   A new image is pinned before it is published, so a job then waits up to 15 minutes for its SIF. If it does not appear, the job fails without claiming the capsule, which can still be dispatched as *new*.
3. **Claims it.** generic-stamped-capsule writes the capsule's `code/`, with its `run.sh`, `sourcedata/` and `dataset_description.json`, commits them to the branch, and pushes the branch. The job then pins `main`'s submodule to it and pushes `main`. A run that never reports back therefore reads as *stalled*.
   The `git-annex` branch, which records where the manifest downloads from, is pushed too.
4. **Runs the capsule's `code/run.sh`**, whose two lines are steps 5 and 6. The memory cap of the Validate workflow reaches its second line as `DANDI_VALIDATIONS_MEMORY_RESERVE_GIB`, since it is the runner's and not the capsule's.
5. **Sets the Dandiset's folder up** (`generic-stamped-capsule dandi-validations setup`): mints the Dandiset's dataset in `sourcedata/{dandiset_id}/`, with `datalad addurls --key 'et:SHA256-s{size}--{sha256}'`, as a run of its own: every asset gets its git-annex key and S3 URL, and nothing is fetched. A run that cannot mint every asset is recorded as *failed*, with the reason in `logs/error.txt`.
6. **Validates it** (`generic-stamped-capsule dandi-validations validate`) in the `dandi-validation` image, registered with `datalad containers-add`, with `datalad containers-run`, wrapped in [duct](https://github.com/con/duct), whose records go to `logs/validate/`:

   ```bash
   duct --output-prefix logs/validate/duct_ --fail-time 0 \
       datalad containers-run --container-name dandi-validation --explicit --assume-ready inputs \
           --input code/... --input sourcedata/{dandiset_id} \
           --output logs/container_versions.json --output derivatives/validation.jsonl --output derivatives/validation_summary.txt \
           "dandi-validation run {dandiset_id} --parameters code/... --tag {version code}"
   ```

   `dandi-validation` is the image's own command, so a capsule holds no code for it. It:
   - records the image's software in `logs/container_versions.json`, and refuses to go on unless the image's validators and the command itself make up the expected version code;
   - runs `dandi validate --missing-file-content=stream`, following the recipe at the top of [dandi/dandi-cli#1956](https://github.com/dandi/dandi-cli/pull/1956), which reads only what the validators need of each asset, straight from S3, and writes its results to `derivatives/validation.jsonl`;
   - writes the summary that `dandi validate --summary` prints of the results to `derivatives/validation_summary.txt`.

   The steps that the Dandiset's repository adds then run, each as a run of its own (see [Steps of a Dandiset's own](#steps-of-a-dandisets-own)).
   generic-stamped-capsule then gzips the results, as a run of its own, and keeps them gzipped only when they would exceed GitHub's 100 MiB limit for a file.
   `--assume-ready inputs` keeps DataLad from downloading the Dandiset. Only `dandiset.yaml` is fetched, as the image's registration names it.
   The Validate workflow caps each step's memory, without swap, at the runner's less 2 GiB (`--reserve 2`). A step that needs more is stopped by the kernel and the run recorded as *failed*, with its logs, rather than taking the runner down with it, which left it *stalled*. `logs/run.json` records the cap, the most memory charged to a step at once (page cache included), and how many processes the kernel stopped.
7. **Records it.** duct's records, the image's versions, the host's tools, the GitHub Actions run and everything the run printed go to `logs/`. generic-stamped-capsule commits them to the branch and pushes it. The job records the URL of the image's release for its git-annex key, pins `main`'s submodule again, and, if the run succeeded, the capsule's submodule in `main`'s `derivatives/latest/` too, unless that holds a newer capsule. Both are pushed.
   The `git-annex` branch, which now also records the URLs of the files minted and of the image's release, is pushed too.

`dandi validate` exits 1 whenever it reports an error, which is still a completed validation: it writes `--output` only once every file has been validated, so that file is what marks success.
`dandi-validation` therefore exits 0 once that file is written and `dandi validate` exited with 0 or 1, and with the exit code of `dandi validate`, or 1, otherwise.
A run that fails, runs out of memory or hits the time limit keeps its logs and leaves no `derivatives/`, which marks the capsule *failed*.

## Steps of a Dandiset's own

A Dandiset whose results call for more than the validation adds steps to its capsules, in `code/` on its repository's `main`:

```
https://github.com/dandi-validations/{dandiset_id}/   (main)
└── code/
    ├── steps.toml              ← the steps, each a command in the image, in the order they run
    └── count_issues_by_file.py ← what they run
```

```toml
[[steps]]
name = "issues-by-file"
command = ["python", "code/count_issues_by_file.py", "derivatives/validation.jsonl", "sourcedata/000027", "derivatives/issues_by_file.tsv"]
inputs = ["derivatives/validation.jsonl"]
outputs = ["derivatives/issues_by_file.tsv"]
```

- `steps.toml` holds `[[steps]]` tables as [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule#the-specification) reads them.
  They run after the validation, each as a `datalad containers-run` of its own in the image, with its duct records in `logs/{name}/`.
- Every other file of `code/` is copied into each capsule's `code/`, which is flat, and is recorded as an input of every step.
  It is the only code a capsule holds besides its specification and its parameters.
- The steps are an input of the run: a capsule is validated again when they are added, changed or removed, the next time its validation is dispatched.
  **Dispatch all validations** does not look at them, so dispatch that Dandiset's validation by hand after changing them.
- A step that fails fails the run, which then leaves no `derivatives/`.

[`tests/expected_repository_2/`](tests/expected_repository_2) shows such a repository, Dandiset 000027, after one validation.
[`tests/expected_repository_1/`](tests/expected_repository_1) shows one without steps of its own, Dandiset 000006.

## The image

`containers/dandi-validation/` follows the image design of dandi/dandi-archive#2987:

- **Environment:** `pixi.toml` lists what the recipe at the top of dandi/dandi-cli#1956 installs (git-annex, con-duct, `dandi[datalad]`), plus DataLad and datalad-container. `pixi.lock` pins all of it with checksums, including Python, git and git-annex from conda-forge. dandi-cli and datalad-fuse are pinned to commits until their streaming support is released.
- **Build:** a two-stage `Dockerfile`. The official pixi image runs `pixi install --locked`, and a plain Ubuntu image receives only the environment, its lock and an activation script. Both base images are pinned by digest.
- **Operation:** [`dandi-validation`](containers/dandi-validation/dandi-validation), the command that every capsule runs (see [How a job runs](#how-a-job-runs)), and `dandi-validation-versions`, which prints the image's software. Both are copied into the image beside the environment.
- **Version code:** the tag lists the six validator versions, each behind its one-letter code, without separators, then the version of the image's own `dandi-validation` command: `d<dandi>s<dandischema>n<nwbinspector>p<pynwb>h<hdmf>b<bids-validator-deno>x<dandi-validation>`. The convention of dandi/dandi-archive#2987 covers the validators only. The last entry is this repository's, so that an image whose command alone changes has a tag of its own. Images published before the command have six entries. Each must be a plain `MAJOR.MINOR.PATCH` release, except that a local segment is dropped. For example, dandi `0.82.0+28.gbec91fa4`, installed from the #1956 commit, appears as `d0.82.0`. Its full version stays in the image's `/opt/dandi-validation/versions.json` and in each job's `logs/container_versions.json`. `dandi-validations version-code --lock` computes the code.

The **Build and publish container** workflow mints, for the code that `pixi.lock` makes up:

| Reference | What |
| --- | --- |
| `ghcr.io/dandi-validations/dandi-validation:<version code>` (and `:latest`) | the OCI image, with `pixi.lock` attached (ORAS) |
| `oras://ghcr.io/dandi-validations/dandi-validation:sif-<version code>` | the same image as an Apptainer SIF |
| release `sif-<version code>` of this repository | the same SIF and its SHA-256, which download without a token, so git-annex can fetch them |

**Immutable images:** an image is never rebuilt, so one code always names one image.
- A code that is already published is skipped if it was built from the same lock and holds the same command, and is an error otherwise. A change to the command therefore needs a new `__version__` of it.
- The workflow also refuses to publish an image whose installed validators and command don't make up the code.

`src/dandi_validations/pipeline.json` names the image and version code that jobs run, and a test checks that it matches `pixi.lock` and the command's version.

Jobs download the SIF from the release, so every repository records the same image key.
If the release is unavailable, they convert the OCI image, pinned by digest.

**New releases:** the **Update container** workflow mints no image itself, but proposes one every day that a validator has a new release.
- It re-resolves only the six validators in `pixi.lock`, with `pixi update dandi dandischema nwbinspector pynwb hdmf bids-validator-deno`.
  A full `pixi update` would also move packages that the code does not name, which would change the lock without changing the code.
- When the code changes, it opens a pull request that pins the new code in `pipeline.json` and bumps the patch version of dandi-validations, which names the new capsules.
  Its **EndToEnd** check builds the new image and runs it on a live Dandiset.
  `tests/expected_repository_1/` and `tests/expected_repository_2/` are frozen with an older, published image, so the pull request leaves them as they are.
- Merging the pull request runs **Build and publish container**, which mints the image.
  Over the next week, **Dispatch all validations** validates every Dandiset into new capsules, each on its own weekday.
- dandi-cli comes from the commit of dandi/dandi-cli#1956 that `pixi.toml` pins, so a new release of dandi reaches the image only once that pin moves to a release.
  The other five validators come in through dandi's own requirements, so their releases reach it now.

To update the image by hand, e.g. to move a pin of `pixi.toml`:
1. Change `pixi.toml` and run `pixi lock` in `containers/dandi-validation/`.
2. Set `container.version` to the new code printed by `dandi-validations version-code --lock containers/dandi-validation/pixi.lock`.

## Workflows of this repository

| Workflow | What it does |
| --- | --- |
| **Build and publish container** | Builds the image for the version code of `pixi.lock` and pushes the OCI image, its SIF and its lock to GHCR, unless that code is already published. |
| **Update container** | Every day, re-resolves the six validators in `pixi.lock`. When a new release changes the version code, it opens a pull request for the new image, whose merge runs Build and publish container. The pull request pins the new code and bumps the version of dandi-validations. A newer code replaces its branch. |
| **Make one repository** | Creates `https://github.com/dandi-validations/{dandiset_id}` for one Dandiset, if it lacks one, and syncs the template (`src/dandi_validations/repository_template/`) into its `main`. It can also dispatch its validation. The run is named after the Dandiset. It stops when the archive's S3 bucket, whose draft manifest says whether the Dandiset is public, cannot be reached. |
| **Make all repositories** | Every day, creates and syncs the repository of every Dandiset whose draft manifest the archive's S3 bucket serves publicly with at least one asset, without starting any validation. That leaves out empty and embargoed Dandisets. The bucket still serves the manifests of some deleted Dandisets, so they are made too. It stops when the bucket cannot be reached. Its `dandisets` input narrows it to the Dandisets listed. The run's name says whether the schedule or a person started it. Neither touches capsule branches or submodules. |
| **Dispatch one validation** | Starts the Validate workflow of one Dandiset repository, for its draft or a published version. The run is named after the Dandiset. |
| **Dispatch all validations** | Every day, starts the Validate workflow of the Dandiset repositories whose capsule has not validated their draft: those whose files changed since its latest run, and, on their weekday, those whose capsule has no run yet. It tells which before any job starts, so no runner starts for a Dandiset that has not changed. By hand, its `only` input picks which of the two it starts, or `all` for every Dandiset repository, and its `weekday` input narrows either to the Dandisets whose turn comes on that day. It makes no repository, so a Dandiset that lacks one needs Make all repositories first. Its `dandisets` input narrows it to the Dandisets listed. The run's name says whether the schedule or a person started it. |
| **Check submodules** | Checks every day that each submodule of every Dandiset repository's `main` resolves to its branch. That branch must exist and hold the commit `main` pins. It emails when one does not. Its `dandisets` input narrows it to the Dandisets listed. |
| **Tests** | The tests, around two examples (Dandisets 000006 and 000027, see [`tests/README.md`](tests/README.md)). What each repository holds after a validation, branch by branch, is committed in `tests/expected_repository_1/` and `tests/expected_repository_2/`, and a real job on each runs end to end and is compared with it. |
| **Daily tests** | Runs Tests every day, and emails when it fails. |
| **Daily link checker** | Checks every link in the Markdown of this repository every day, and emails when one is broken. |

Make all repositories runs every day at 03:41 UTC, and Dispatch all validations every day at 06:23 UTC.
Dispatch all validations starts a Dandiset's job only when its capsule has not validated what its draft holds.
It reads the provenance of the capsule's latest run from its branch, and the headers of the draft's manifest from S3.
A draft whose manifest has the S3 version or the ETag that the run read has not changed.
Otherwise the manifest is downloaded, and its files are compared by the digest of their paths, sizes and SHA-256, so a change to metadata alone is not a change.
A Dandiset whose files change is validated again the next morning.
A run counts whatever its outcome, so a run that failed is not retried until its inputs change, since most such failures recur (an asset that cannot be streamed, a time limit).
A capsule with no run yet waits for its Dandiset's turn, which comes on one weekday, whose number is the Dandiset's number modulo 7, from Monday as 0.
Dandiset 000003's turn comes on Thursdays, for example, and 000006's on Sundays.
So a new Dandiset gets its repository within a day, and its first validation within a week.
A new image or version of this code reaches every Dandiset over a week, about a seventh of them each day, which keeps the queue on the organization's runners short.
Make one repository with its dispatch option, or Dispatch one validation, validates one Dandiset sooner, and retries a run that failed.

The **Collect records** workflow runs in [dandi-validations/dandi-validations-records](https://github.com/dandi-validations/dandi-validations-records).
Every 6 hours, it runs this repository's `dandi-validations collect --tags`, which reads every capsule of every Dandiset repository through `main`'s submodules, wherever they are.
It reads them with generic-stamped-capsule's `collect`, which writes the table of every capsule it could read, then names each repository or capsule that could not be cloned or read and exits 1, so the run fails.
Each capsule tag's records go to the branch of that repository named by the tag: `capsules.tsv`, one row per Dandiset, described by `capsules.json`, and the issues counted over their results.
Its `main` holds only the workflow and the scripts it runs.

## Setting up, the command line and development

See [`docs/README.md`](docs/README.md).
