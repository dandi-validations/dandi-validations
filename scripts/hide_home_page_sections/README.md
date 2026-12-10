# Hide the Releases and Packages of the Dandiset repositories

GitHub shows a Releases and a Packages section on the home page of every repository, and no API can turn them off.
`run.sh` unticks them in the About dialog of every Dandiset repository, in a browser signed in as an owner of the `dandi-validations` organization.

It needs only bash and curl, which a fresh Ubuntu on WSL has.
On WSL, the sign-in window needs WSLg, which Windows 11 has.
Everything else goes into a scratch directory that `run.sh` removes when it ends, however it ends.
That includes the browser profile that holds your GitHub session.
Only Chromium's system libraries stay.
If some are missing, Playwright installs them with `apt`, which asks for your password.

## Clone

```bash
git clone --depth 1 https://github.com/dandi-validations/dandi-validations ~/hide-home-page-sections
```

## Run

Try one repository first, and watch the browser to see that it unticks the right boxes.

```bash
bash ~/hide-home-page-sections/scripts/hide_home_page_sections/run.sh --repositories 000003 --headed
```

Then hide them on every Dandiset repository.

```bash
bash ~/hide-home-page-sections/scripts/hide_home_page_sections/run.sh
```

Each run opens a browser window first.
Sign in to GitHub there, then press Enter in the terminal.
The rest runs without a window, at a few seconds per repository.

Each finished repository is listed in `hidden.txt` beside `run.sh`, and the next run skips it.
So a run that stopped picks up where it left off.
A run also stops after five failures in a row, which mean that the session expired or that GitHub changed the dialog.
Run it again with `--headed` to watch what happens.
GitHub shows both sections on every new repository, so run it again after Make all repositories creates some.

`--limit N` stops after N repositories, and `--delay S` waits S seconds after each one (1 by default).

## Clean

```bash
rm -rf ~/hide-home-page-sections
```

This also deletes `hidden.txt`, so a later clone starts over and checks every repository again.
