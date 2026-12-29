# DANDI Validations: setting up and development

The overview is in the [README](../README.md).

## Setting up

1. Add the `_GITHUB_API_KEY` repository secret, a [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token) with:
  - Resource owner as the `dandi-validations` organization.
  - Access to all its repositories.
  - Read and write permissions for:
    - Administration (to create repositories and turn off their pull requests).
    - Contents (to push the template, and the branch of each new image).
    - Workflows (to push workflow files).
    - Actions (to dispatch workflows).
    - Pull requests (to open the pull request of each new image).
2. Run **Build and publish container**, then make the `dandi-validation` package public (Package settings → Change visibility), so that every repository's runner can pull it anonymously.
   The workflow also publishes each SIF as a release of this repository, from which `datalad get` downloads a capsule's image.
   An image published before its release existed gets one the next time the workflow runs.
   From then on, **Update container** opens a pull request for each new image, so none is minted by hand (see the [README](../README.md#the-image)).
   It runs every day, and can be run by hand.
   Its pull request is opened with `_GITHUB_API_KEY`, since one opened with the built-in token would run neither the Tests workflow nor pre-commit.ci.
   Review it, and merge it once its checks pass.
   The workflow replaces it only when the version code changes again, so one that falls behind `main` is closed by hand, and the next run opens a new one.
3. [Optional] Manually run **Make one repository** (e.g., `dandiset_id: 000003`) with its dispatch option, or run **Dispatch one validation** afterwards.
4. **Make all repositories** runs every day, and **Dispatch all validations** every day for the Dandisets whose files changed, and those whose turn comes that weekday whose capsule has no run yet, so every Dandiset gets its repository and its validations without anyone running them.
   In a new organization, their first scheduled runs make and validate every Dandiset at once.
   To roll out in stages instead, turn both off first (Disable workflow, on each one's page under Actions).
   Then run them by hand with a rising `limit` until every Dandiset has its repository, and turn them back on.
   Dispatch all validations only reaches repositories that exist, so it validates nothing for a Dandiset until its repository is made.
   Make all repositories lists the Dandisets from the archive's S3 bucket and stops when the bucket cannot be reached, so its next run makes up for it.
   Each takes `dandisets`, which is `all` by default or lists Dandiset IDs separated by spaces or commas (e.g., `000003, 000005`).
   Each also takes a `limit`, a whole number of at least 1, which keeps the first that many in order of Dandiset ID.
   Dispatch all validations also takes a `weekday`, which keeps the Dandisets whose turn comes on it, so a day that was missed can be made up.
   Its `only` input dispatches the Dandisets whose files `changed`, those whose capsule has no run yet (`new`), both, or `all` of them.
5. [Optional] Hide the Releases and Packages sections from the home page of each Dandiset repository.
   No API can change them, so `scripts/hide_home_page_sections/run.sh` unticks them in a browser signed in as an owner of the organization.
   Its [README](../scripts/hide_home_page_sections/README.md) says how to clone, run and clean up on your own computer, which needs only bash and curl.
   GitHub shows both sections on every new repository, so run it again after Make all repositories creates some.
6. Add the `MAIL_USERNAME` and `MAIL_PASSWORD` repository secrets, the login of the Gmail account that **Daily tests** and **Check submodules** send their emails with.
   Without them, a failed daily run is only marked as failed on GitHub.

## Command line

From the root of this repository:

```bash
pip install .
dandi-validations list-dandisets --limit 5
dandi-validations version-code --lock containers/dandi-validation/pixi.lock
dandi-validations run --dandiset 000006 --claim                      # form and claim a capsule only
dandi-validations run --dandiset 000006 --push origin                 # what the Validate workflow runs
dandi-validations ensure-repos --dandisets 000006 --ref main
dandi-validations dispatch --dandisets 000006
dandi-validations dispatch --dandisets all --limit 5                  # every Dandiset repository, said in full
dandi-validations dispatch --dandisets all --weekday monday           # those whose turn comes on Mondays
dandi-validations dispatch --dandisets all --only changed             # those whose files changed since their capsule's run
dandi-validations collect --output records --tags                     # one table per capsule tag
dandi-validations check-submodules                                    # every submodule of main resolves to its branch
```

The two commands of a capsule's `code/run.sh` are not among these, since they are a capsule's and not a job's.
They are a [click](https://click.palletsprojects.com) group, `dandi_validations.commands`, which `pyproject.toml` registers as an entry point of `generic_stamped_capsule.commands`.
The framework's command line offers the group under its name wherever this package is installed:

```bash
generic-stamped-capsule dandi-validations setup --dandiset-id 000006 --dandiset-folder sourcedata/000006  # in a capsule: line 1 of its code/run.sh
generic-stamped-capsule dandi-validations validate --dandiset-folder sourcedata/000006                    # in a capsule: line 2 of its code/run.sh
```

To run jobs locally end to end (needs Docker and Apptainer, and `pip install ".[test]"`):

```bash
bash scripts/e2e_local.sh 000006
```

It builds the image that `pipeline.json` pins, pulls the one the expected repositories are frozen with unless that is the same, and runs the four tests that need them.
Two validate the frozen examples of `tests/` with the frozen image and compare the results with `tests/expected_repository_1` and `tests/expected_repository_2`.
One clones the first example's capsule and runs it again with its `code/run.sh`, for the same results.
The other validates the Dandiset given with the pinned image, on the manifest the archive holds now, so any public Dandiset can be tried before a change is merged.

## Development

Code style, tests, commits and the changelog follow [`AGENTS.md`](../AGENTS.md).
The repository template (`src/dandi_validations/repository_template/`) is a [Jinja2](https://jinja.palletsprojects.com) template.
Each capsule's specification is not: `build_specification` forms it, and generic-stamped-capsule writes it as `code/capsule.toml`.
Rendering fails if a variable has no value, so wrap GitHub Actions expressions (`${{ ... }}`) in `{% raw %}...{% endraw %}`.
A pull request that changes `src/` or `pyproject.toml` must bump the version in `pyproject.toml`, which the **Version Check** workflow enforces.
Each capsule's `dataset_description.json` records that version, with the commit, as the version of this code that formed it.
The version also ends the name of each capsule's branch and directory (`vX.Y.Z`), so a new version validates every Dandiset again in new capsules.
The **Tests** workflow runs the unit tests, and one job end to end, on every pull request and on every push to `main`.
**Daily tests** runs both every day at 12:00 UTC, and emails when either fails.
Between pull requests, that is what notices a new release of the BIDS validator that rejects the layout of the Dandiset repositories, or a change on S3 that breaks a run.
**Update container** checks every day for a new release of the six validators, and opens a pull request for the new image (see [`scripts/update_container.py`](../scripts/update_container.py)).
That pull request bumps the version and adds its changelog entry, as any other must.
The expected repositories of the tests are frozen with an older image, so they stay as they are.
The [pre-commit](https://pre-commit.com) hooks run black, ruff, numpydoc validation, mypy, codespell, shellcheck, actionlint, sentence-lines, the workflow schema checks and `reuse lint`.
shellcheck reads the `.sh` files, and through [`scripts/lint_run_steps.py`](../scripts/lint_run_steps.py) every `run:` step of the workflows, of the composite actions and of the repository template's workflow:

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```
