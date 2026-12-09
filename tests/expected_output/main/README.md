# DANDI Validations: Dandiset 000006

Records of [`dandi validate`](https://github.com/dandi/dandi-cli) runs over [Dandiset 000006](https://dandiarchive.org/dandiset/000006), made by [DANDI Validations](https://github.com/dandi-validations/dandi-validations).

Each run happens on this repository's own GitHub Actions runner (the **Validate** workflow):

1. A DataLad dataset of the Dandiset is minted directly from the archive's manifest from S3: every file gets its SHA-256 git-annex key and its S3 URL, and nothing is downloaded.[^sourcedata]
2. `dandi validate --missing-file-content=stream` validates it, streaming only the parts of each file the validators need.
3. The validation runs inside the `dandi-validation` image from the GitHub Container Registry (`ghcr.io/dandi-validations/dandi-validation:{version code}`), through Apptainer, with `datalad containers-run`, whose commit records the command, its inputs and its outputs.
   [duct](https://github.com/con/duct) records its resource usage.

## Layout

The repository is a DataLad dataset laid out as a standalone [BIDS derivative dataset (type 2)](https://bids-specification.readthedocs.io/en/stable/common-principles.html#storage-of-derived-datasets) of the Dandiset, with one [BIDS Study](https://bids-specification.readthedocs.io/en/stable/common-principles.html#study-dataset) capsule per `dandi-validation` image and version of DANDI Validations.
Each capsule is a DataLad dataset on its own branch, named by its `{tag}`.
That is the image's tag (its validator version code), followed by `v` and the version of DANDI Validations that formed it.
`main` holds a submodule for each of those branches in `derivatives/capsules/`, and a second one for the newest capsule that completed a validation in `derivatives/latest/`:

```
https://github.com/dandi-validations/000006/   (main)
├── dataset_description.json  ← the derivative dataset that collects the capsules
└── derivatives/
    ├── latest/
    │   └── pipeline-dandi+validate_tag-{tag}/  ← submodule: the newest successful capsule, at the commit of that run
    └── capsules/
        └── pipeline-dandi+validate_tag-{tag}/  ← submodule: branch {tag} of this repository
            ├── dataset_description.json  ← a study dataset: the provenance of its latest run
            ├── .bidsignore  ← names envs/, which BIDS does not
            ├── envs/dandi-validation/image  ← the image's registration (annexed, on GHCR and in a release of https://github.com/dandi-validations/dandi-validations)
            ├── code/  ← the exact code: submit.sh, run.sh with run_steps.py, and the parameters
            ├── logs/  ← all runtime records for success or failure: duct's usage and
            │            output, the image's versions, the GitHub Actions run
            ├── derivatives/  ← present only when the validation completed: validation.jsonl, all the
            │                   results, and validation_summary.txt, their counts (dandi validate --summary)
            └── sourcedata/  ← the run's input, the manifest (assets.jsonld) as downloaded from S3, and in
                               000006/ its output: the dataset the run mints from it and
                               validates, with the Dandiset's dandiset.yaml
```

The [BIDS validator](https://github.com/bids-standard/bids-validator) accepts this repository, and each capsule in `derivatives/capsules/` too, on its own (`bids-validator-deno derivatives/capsules/pipeline-dandi+validate_tag-{tag}`).
A capsule registers its image in `envs/`, which BIDS does not name, so its `.bidsignore` names it.
Capsules formed by versions 0.8.0 to 0.9.1 of DANDI Validations register their image in `code/envs/` instead.
Those formed before version 0.8.0 register it in `envs/` without a `.bidsignore`.

A capsule keeps its path in `derivatives/capsules/` for good, so links to it stay valid when newer capsules arrive.
Repositories formed before version 0.10.0 of DANDI Validations held the capsules directly in `derivatives/`, and their next run moved them.
`derivatives/latest/` moves only when a run succeeds, and never back to an older version of DANDI Validations.
So a pending or failed run, of a newer version or of the same capsule, does not hide the results before it.
git records a commit for a submodule, never a branch, so GitHub opens each one at the commit `main` pins.
The one in `derivatives/latest/` opens the newest results, and each one in `derivatives/capsules/` opens its branch as of its last run.

A capsule holds the latest validation of the Dandiset with its image and version of DANDI Validations.
It is not run again while the Dandiset's files are unchanged.
When they change, the next run replaces its contents in a new commit on its branch, whose history keeps every earlier run and its `datalad containers-run` record.
To look at the latest results:

```bash
git clone https://github.com/dandi-validations/000006
cd 000006
git submodule update --init derivatives/latest  # the newest successful capsule, without the content of the Dandiset's files
dandi validate --load derivatives/latest/*/derivatives/validation.jsonl --summary
```

`git submodule update --init` without a path gets every capsule.

To rerun a capsule's latest validation, with DataLad, git-annex and Apptainer:

```bash
datalad clone https://github.com/dandi-validations/000006
cd 000006
datalad get -n derivatives/capsules/pipeline-dandi+validate_tag-{tag}
cd derivatives/capsules/pipeline-dandi+validate_tag-{tag}
datalad rerun "$(git log --format=%H --grep='DATALAD RUNCMD' -1)"  # downloads the image first
```

---

This repository's shared files are managed by [dandi-validations/dandi-validations](https://github.com/dandi-validations/dandi-validations).

[^sourcedata]: The run records the manifest as its input and the dataset as one of its outputs, both in the capsule's `sourcedata/`.
The manifest is annexed with the URL of the S3 version it was downloaded from.
Any file of either downloads with `datalad get`.
