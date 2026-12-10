"""
Hide the Releases and Packages sections from the home page of every Dandiset repository.

GitHub keeps them as the "Include in the home page" checkboxes of a repository's About dialog,
which no API can change (https://github.com/cli/cli/issues/8755). This script ticks them off in a
browser instead, signed in as an owner of the organization. Run it on your own computer. The
browser keeps your GitHub session in a profile directory there, so delete that directory when
you are done.

Once::

    pip install playwright requests
    python -m playwright install chromium
    python scripts/hide_home_page_sections.py --login

``--login`` opens a browser window. Sign in to GitHub there, then press Enter in the terminal.

Try one repository while watching the browser::

    python scripts/hide_home_page_sections.py --repositories 000003 --headed

Then sweep every Dandiset repository::

    python scripts/hide_home_page_sections.py

A sweep records each repository it finished and skips those when run again, so a sweep that
stopped can be started again. It also stops after a few failures in a row. These mean that the
session expired or that GitHub changed the dialog. Repositories created since need another sweep,
since GitHub ticks both sections for a new repository. The repositories are listed without a
token unless ``GITHUB_TOKEN`` is set.
"""

import argparse
import os
import pathlib
import re
import sys
import time

import playwright.sync_api
import requests

ORGANIZATION = "dandi-validations"
SECTIONS = ("Releases", "Packages")
DANDISET_ID_RE = re.compile(r"^\d{6}$")
STATE_DIRECTORY = pathlib.Path.home() / ".cache" / "dandi-validations"
FAILURES_IN_A_ROW_TO_STOP = 5
API_URL = "https://api.github.com"
WEB_URL = "https://github.com"


def list_dandiset_repositories(organization: str, /) -> list[str]:
    """
    List the public Dandiset repositories of an organization.

    Parameters
    ----------
    organization : str
        The organization.

    Returns
    -------
    list[str]
        Their names, which are Dandiset identifiers, sorted.

    """
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    names: list[str] = []
    page = 1
    while True:
        response = requests.get(
            f"{API_URL}/orgs/{organization}/repos?type=public",
            headers=headers,
            params={"per_page": 100, "page": page},
            timeout=60,
        )
        response.raise_for_status()
        batch = response.json()
        names.extend(repository["name"] for repository in batch if DANDISET_ID_RE.match(repository["name"]))
        if len(batch) < 100:
            break
        page += 1
    return sorted(names)


def _open_about_dialog(page: playwright.sync_api.Page, /) -> playwright.sync_api.Locator:
    page.get_by_label("Edit repository metadata").first.click()
    dialog = page.get_by_role("dialog").filter(has_text="Include in the home page")
    dialog.wait_for()
    return dialog


def _ticked_sections(dialog: playwright.sync_api.Locator, /) -> list[str]:
    return [section for section in SECTIONS if dialog.get_by_role("checkbox", name=section, exact=True).is_checked()]


def hide_sections(*, page: playwright.sync_api.Page, repository: str) -> bool:
    """
    Untick the sections in the About dialog of a repository, and check that GitHub kept them unticked.

    Parameters
    ----------
    page : playwright.sync_api.Page
        A page of a browser signed in as an administrator of the repository.
    repository : str
        The repository, as ``{owner}/{name}``.

    Returns
    -------
    bool
        Whether any section was ticked.

    Raises
    ------
    RuntimeError
        If a section is still ticked after saving.

    """
    page.goto(f"{WEB_URL}/{repository}")
    dialog = _open_about_dialog(page)
    ticked = _ticked_sections(dialog)
    if not ticked:
        page.keyboard.press("Escape")
        return False
    for section in ticked:
        dialog.get_by_role("checkbox", name=section, exact=True).uncheck()
    dialog.get_by_role("button", name="Save changes").click()
    dialog.wait_for(state="hidden")

    page.reload()
    still_ticked = _ticked_sections(_open_about_dialog(page))
    page.keyboard.press("Escape")
    if still_ticked:
        message = f"{', '.join(still_ticked)} still ticked after saving"
        raise RuntimeError(message)
    return True


def sweep(*, context: playwright.sync_api.BrowserContext, names: list[str], record: pathlib.Path, delay: float) -> int:
    """
    Hide the sections of each repository, recording each that is done.

    Parameters
    ----------
    context : playwright.sync_api.BrowserContext
        A browser signed in as an owner of the organization.
    names : list[str]
        The names of the repositories.
    record : pathlib.Path
        The file that lists the repositories done, one per line.
    delay : float
        How many seconds to wait after each repository.

    Returns
    -------
    int
        The exit status: 0 if every repository is done, and 1 otherwise.

    """
    page = context.new_page()
    page.set_default_timeout(20_000)
    failures_in_a_row = 0
    failed = []
    with record.open("a") as done:
        for index, name in enumerate(names, start=1):
            progress = f"[{index}/{len(names)}] {name}:"
            try:
                hidden = hide_sections(page=page, repository=f"{ORGANIZATION}/{name}")
            except (playwright.sync_api.Error, RuntimeError) as error:
                failed.append(name)
                failures_in_a_row += 1
                print(progress, "failed,", str(error).splitlines()[0])
                if failures_in_a_row >= FAILURES_IN_A_ROW_TO_STOP:
                    print(
                        f"Stopped after {failures_in_a_row} failures in a row. Sign in again with --login, "
                        "or watch one repository with --headed to see whether GitHub changed the dialog.",
                    )
                    break
                continue
            failures_in_a_row = 0
            done.write(f"{name}\n")
            done.flush()
            print(progress, "hidden" if hidden else "already hidden")
            time.sleep(delay)
    if failed:
        print(f"{len(failed)} failed: {' '.join(failed)}")
    return 1 if failed else 0


def main() -> int:
    """
    Run the command line.

    Returns
    -------
    int
        The exit status.

    """
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Open a browser to sign in to GitHub, and do nothing else.",
    )
    parser.add_argument(
        "--repositories",
        nargs="+",
        help="Only these repositories, even if done before (default: every Dandiset repository not done yet).",
    )
    parser.add_argument("--limit", type=int, help="At most this many repositories.")
    parser.add_argument("--headed", action="store_true", help="Show the browser.")
    parser.add_argument("--delay", type=float, default=1.0, help="Seconds to wait after each repository.")
    parser.add_argument(
        "--profile",
        type=pathlib.Path,
        default=STATE_DIRECTORY / "browser-profile",
        help="The browser's profile directory, which holds the GitHub session.",
    )
    parser.add_argument(
        "--record",
        type=pathlib.Path,
        default=STATE_DIRECTORY / "home-page-sections-hidden.txt",
        help="The file that lists the repositories done.",
    )
    arguments = parser.parse_args()

    with playwright.sync_api.sync_playwright() as driver:
        context = driver.chromium.launch_persistent_context(
            arguments.profile,
            headless=not (arguments.headed or arguments.login),
        )
        try:
            if arguments.login:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(f"{WEB_URL}/login")
                input("Sign in to GitHub in the browser window, then press Enter here. ")
                status = 0
            else:
                status = sweep(
                    context=context,
                    names=_select(arguments),
                    record=arguments.record,
                    delay=arguments.delay,
                )
        finally:
            context.close()
    return status


def _select(arguments: argparse.Namespace, /) -> list[str]:
    arguments.record.parent.mkdir(parents=True, exist_ok=True)
    if arguments.repositories:
        names = arguments.repositories
    else:
        done = set(arguments.record.read_text().split()) if arguments.record.exists() else set()
        names = [name for name in list_dandiset_repositories(ORGANIZATION) if name not in done]
    return names[: arguments.limit]


if __name__ == "__main__":
    sys.exit(main())
