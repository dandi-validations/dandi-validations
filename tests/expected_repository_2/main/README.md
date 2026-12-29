# DANDI Validations: Dandiset 000027

Records of [`dandi validate`](https://github.com/dandi/dandi-cli) runs over [Dandiset 000027](https://dandiarchive.org/dandiset/000027), made by [DANDI Validations](https://github.com/dandi-validations/dandi-validations).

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
https://github.com/dandi-validations/000027/   (main)
├── dataset_description.json  ← the derivative dataset that collects the capsules
├── code/  ← only if this Dandiset adds steps of its own to its capsules: steps.toml, and what they run
└── derivatives/
    ├── latest/
    │   └── pipeline-dandi+validate_tag-{tag}/  ← submodule: the newest successful capsule
    └── capsules/
        └── pipeline-dandi+validate_tag-{tag}/  ← submodule: branch {tag} of this repository
            ├── dataset_description.json  ← a study dataset: the provenance of its latest run
            ├── code/  ← run.sh, the two commands that are the capsule's run, with
            │   │        capsule.toml, the specification they read, and its parameters
            │   └── envs/dandi-validation/image  ← the image the code relies on
            ├── logs/  ← all runtime records for success or failure: duct's usage and
            │            output, the image's versions, the GitHub Actions run
            ├── derivatives/  ← present only when the validation completed:
            │                   validation.jsonl and all the results
            └── sourcedata/  ← the manifest (000027.assets.jsonld) as downloaded from S3,
                               and in 000027/ the dataset minted from it,
                               which the run validates
```

To look at the latest results:

```bash
git clone https://github.com/dandi-validations/000027
cd 000027
git submodule update --init derivatives/latest
dandi validate --load derivatives/latest/*/derivatives/validation.jsonl --summary
```

`git submodule update --init` without a path gets every capsule.

To rerun a capsule's latest validation, with DataLad, git-annex and Apptainer:

```bash
datalad clone https://github.com/dandi-validations/000027
cd 000027
datalad get -n derivatives/capsules/pipeline-dandi+validate_tag-{tag}
cd derivatives/capsules/pipeline-dandi+validate_tag-{tag}
datalad rerun "$(git log --format=%H --grep='DATALAD RUNCMD' -1)"
```

A capsule that holds a `code/run.sh` says its whole run there, in two lines, and `bash code/run.sh` runs it again, with the dandi-validations of the capsule's tag installed.

---

[^sourcedata]: The run records the manifest as its input and the dataset as one of its outputs, both in the capsule's `sourcedata/`.
The manifest is annexed with the URL of the S3 version it was downloaded from.
Any file of either downloads with `datalad get`.
