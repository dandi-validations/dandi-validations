# DANDI Validations: setting up and development

The overview is in the [README](../README.md).

## Setting up

1. Add the `_GITHUB_API_KEY` repository secret, a [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token) with:
  - Resource owner as the `dandi-validations` organization.
  - Access to all its repositories.
  - Read and write permissions for:
    - Administration (to create repositories and turn off their pull requests).
    - Contents (to push the template).
    - Workflows (to push workflow files).
    - Actions (to dispatch workflows).
2. Run **Build and publish container**, then make the `dandi-validation` package public (Package settings → Change visibility), so that every repository's runner can pull it anonymously.
   The workflow also publishes each SIF as a release of this repository, from which `datalad get` downloads a capsule's image.
   An image published before its release existed gets one the next time the workflow runs.
3. [Optional] Manually run **Make one repository** (e.g., `dandiset_id: 000003`) with its dispatch option, or run **Dispatch one validation** afterwards.
4. [Optional] Manually run **Make all repositories**, then **Dispatch all validations**, to make and validate the repository of every Dandiset.
   Dispatch all validations only reaches repositories that exist, so it validates nothing for a Dandiset until its repository is made.
   Make all repositories lists the Dandisets from the DANDI API and stops when the API cannot be reached, so it is run again once the API answers.
   Each takes `dandisets`, which is `all` by default or lists Dandiset IDs separated by spaces or commas (e.g., `000003, 000005`).
   Each also takes a `limit`, a whole number of at least 1, which keeps the first that many in order of Dandiset ID, so raising it over a few runs rolls out in stages.
5. [Optional] Hide the Releases and Packages sections from the home page of each Dandiset repository.
   No API can change them, so `scripts/hide_home_page_sections.py` unticks them in a browser signed in as an owner of the organization.
   Its docstring says how to run it on your own computer.
   GitHub shows both sections on every new repository, so run it again after Make all repositories creates some.
6. Add the `MAIL_USERNAME` and `MAIL_PASSWORD` repository secrets, the login of the Gmail account that **Daily tests** sends its email with.
   Without them, a failed daily run is only marked as failed on GitHub.

## Command line

From the root of this repository:

```bash
pip install .
dandi-validations list-dandisets --source s3 --limit 5
dandi-validations version-code --lock containers/dandi-validation/pixi.lock
dandi-validations prepare --dandiset 000006 --path /path/to/dataset   # form a capsule only
dandi-validations run --dandiset 000006 --push origin                 # what the Validate workflow runs
dandi-validations ensure-repos --dandisets 000006 --ref main
dandi-validations dispatch --dandisets 000006
dandi-validations dispatch --dandisets all --limit 5                  # every Dandiset repository, said in full
dandi-validations collect --output records --tags                     # one table per capsule tag
```

To run jobs locally end to end (needs Docker and Apptainer, and `pip install ".[test]"`):

```bash
bash scripts/e2e_local.sh 000006
```

It builds the image and runs the two tests that need it.
One validates the frozen example of `tests/` and compares the result with `tests/expected_output`.
The other validates the Dandiset given, on the manifest the archive holds now, so any public Dandiset can be tried before a change is merged.

## Development

Code style, tests, commits and the changelog follow [`AGENTS.md`](../AGENTS.md).
The repository template (`src/dandi_validations/repository_template/`) and each capsule's `submit.sh` (`src/dandi_validations/templates/`) are [Jinja2](https://jinja.palletsprojects.com) templates.
Rendering fails if a variable has no value, so wrap GitHub Actions expressions (`${{ ... }}`) in `{% raw %}...{% endraw %}`.
A pull request that changes `src/` or `pyproject.toml` must bump the version in `pyproject.toml`, which the **Version Check** workflow enforces.
Each capsule's `dataset_description.json` records that version, with the commit, as the version of this code that formed it.
The version also ends the name of each capsule's branch and directory (`vX.Y.Z`), so a new version validates every Dandiset again in new capsules.
The **Tests** workflow runs the unit tests, and one job end to end, on every pull request and on every push to `main`.
**Daily tests** runs both every day at 12:00 UTC, and emails when either fails.
Between pull requests, that is what notices a new release of the BIDS validator that rejects the layout of the Dandiset repositories, or a change on S3 that breaks a run.
The [pre-commit](https://pre-commit.com) hooks run black, ruff, numpydoc validation, mypy, codespell, shellcheck, actionlint, sentence-lines, the workflow schema checks and `reuse lint`.
shellcheck reads the `.sh` files, and through [`scripts/lint_run_steps.py`](../scripts/lint_run_steps.py) every `run:` step of the workflows, of the composite actions and of the repository template's workflow:

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```
