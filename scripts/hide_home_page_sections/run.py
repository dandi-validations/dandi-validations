"""
Hide the Releases and Packages sections from the home page of every Dandiset repository.

GitHub keeps them as the "Include in the home page" checkboxes of a repository's About dialog,
which no API can change (https://github.com/cli/cli/issues/8755). This script unticks them in a
browser instead, signed in as an owner of the organization. ``run.sh`` beside it installs what
it needs in a scratch directory, runs it and cleans up. README.md beside it says how to run that.

A sweep records each repository it finished in ``~/.local/state/dandi-validations/`` (under
``XDG_STATE_HOME`` if set), outside the clone that README.md removes, and skips those when run
again, so a sweep that stopped carries on from there. It stops after a few failures in a row,
which mean that the session expired or that GitHub changed the dialog. The repositories are
listed without a token unless ``GITHUB_TOKEN`` is set.
"""

import argparse
import contextlib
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
STATE_HOME = pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state")
RECORD = STATE_HOME / "dandi-validations" / "hide_home_page_sections.txt"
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


# The gear beside About, whose label GitHub has worded as "Edit repository metadata".
EDIT_BUTTON_LABEL = re.compile(r"^edit repository", re.IGNORECASE)
# What a failure lists of the page, so that a changed page can be matched again.
_INVENTORY_SCRIPT = """
(root) => [...new Set([...root.querySelectorAll(
    'button, summary, [role="button"], [role="dialog"], dialog, input[type="checkbox"]'
)]
    .filter((element) => element.checkVisibility())
    .map((element) => {
        const label = element.getAttribute('aria-label') || element.labels?.[0]?.innerText || element.innerText || '';
        const kind = element.type === 'checkbox' ? 'checkbox' : element.getAttribute('role') || element.localName;
        return `${kind} "${label.trim().replace(/\\s+/g, ' ').slice(0, 60)}"`;
    }))].slice(0, 80).join('; ')
"""


def _inventory(root: playwright.sync_api.Page | playwright.sync_api.Locator, /) -> str:
    handle = root.locator("body") if isinstance(root, playwright.sync_api.Page) else root
    inventory: str = handle.evaluate(_INVENTORY_SCRIPT)
    return inventory


def _signed_in_user(page: playwright.sync_api.Page, /) -> str | None:
    # GitHub names the user in this tag, which is empty when nobody is signed in.
    tag = page.locator('meta[name="user-login"]')
    if tag.count() == 0:
        return None
    return tag.first.get_attribute("content") or ""


def _open_about_dialog(page: playwright.sync_api.Page, /) -> playwright.sync_api.Locator:
    # GitHub may also render a hidden copy of the About section for narrow windows.
    gear = page.get_by_label(EDIT_BUTTON_LABEL).filter(visible=True).first
    try:
        gear.click()
    except playwright.sync_api.TimeoutError as error:
        message = f"found no visible button labelled 'Edit repository ...'. The page shows: {_inventory(page)}"
        raise RuntimeError(message) from error
    dialog = page.get_by_role("dialog").filter(has_text="Include in the home page").filter(visible=True)
    try:
        dialog.wait_for()
    except playwright.sync_api.TimeoutError as error:
        message = f"found no dialog with 'Include in the home page'. The page shows: {_inventory(page)}"
        raise RuntimeError(message) from error
    return dialog


def _checkbox(*, dialog: playwright.sync_api.Locator, section: str) -> playwright.sync_api.Locator:
    checkbox = dialog.get_by_role("checkbox", name=section, exact=True)
    if checkbox.count() != 1:
        message = f"found {checkbox.count()} '{section}' checkboxes. The dialog shows: {_inventory(dialog)}"
        raise RuntimeError(message)
    return checkbox


def _ticked_sections(dialog: playwright.sync_api.Locator, /) -> list[str]:
    return [section for section in SECTIONS if _checkbox(dialog=dialog, section=section).is_checked()]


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
        If the browser is not signed in, if the page does not show what this expects, or if a
        section is still ticked after saving.

    """
    page.goto(f"{WEB_URL}/{repository}")
    if _signed_in_user(page) == "":
        message = "not signed in to GitHub"
        raise RuntimeError(message)
    dialog = _open_about_dialog(page)
    ticked = _ticked_sections(dialog)
    if not ticked:
        page.keyboard.press("Escape")
        return False
    for section in ticked:
        _checkbox(dialog=dialog, section=section).uncheck()
    save = dialog.get_by_role("button", name="Save changes")
    if save.count() != 1:
        message = f"found {save.count()} 'Save changes' buttons. The dialog shows: {_inventory(dialog)}"
        raise RuntimeError(message)
    save.click()
    dialog.wait_for(state="hidden")

    page.reload()
    still_ticked = _ticked_sections(_open_about_dialog(page))
    page.keyboard.press("Escape")
    if still_ticked:
        message = f"{', '.join(still_ticked)} still ticked after saving"
        raise RuntimeError(message)
    return True


def log_in(*, browser: playwright.sync_api.Browser, session: pathlib.Path) -> int:
    """
    Have the person sign in to GitHub in a browser window, and keep the session in a file.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        A browser with a window.
    session : pathlib.Path
        The file to keep the session in, which holds its cookies.

    Returns
    -------
    int
        The exit status: 0 if signed in, and 1 otherwise.

    """
    context = browser.new_context()
    page = context.new_page()
    page.goto(f"{WEB_URL}/login")
    input("Sign in to GitHub in the browser window, then press Enter here. ")
    page.goto(WEB_URL)
    user = _signed_in_user(page)
    if user == "":
        print("The browser is not signed in to GitHub. Run again, and press Enter once it shows you signed in.")
        return 1
    context.storage_state(path=session)
    print(f"Signed in as {user}." if user else "Kept the session.")
    return 0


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
    context.set_default_timeout(20_000)
    failures_in_a_row = 0
    failed = []
    with record.open("a") as done:
        for index, name in enumerate(names, start=1):
            progress = f"[{index}/{len(names)}] {name}:"
            try:
                hidden = _hide_sections_in_new_page(context=context, repository=f"{ORGANIZATION}/{name}")
            except (playwright.sync_api.Error, RuntimeError) as error:
                failed.append(name)
                failures_in_a_row += 1
                print(progress, "failed,", str(error).splitlines()[0])
                if failures_in_a_row >= FAILURES_IN_A_ROW_TO_STOP:
                    print(
                        f"Stopped after {failures_in_a_row} failures in a row. Run again to sign in again and "
                        "carry on, or watch one repository with --headed to see whether GitHub changed the dialog.",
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
    print(f"The repositories done are listed in {record}, which the next run skips.")
    return 1 if failed else 0


def _hide_sections_in_new_page(*, context: playwright.sync_api.BrowserContext, repository: str) -> bool:
    # A page that crashed fails every call after it, so each repository gets its own.
    page = context.new_page()
    try:
        return hide_sections(page=page, repository=repository)
    finally:
        with contextlib.suppress(playwright.sync_api.Error):
            page.close()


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
        help="Open a browser to sign in to GitHub, keep the session in --session, and do nothing else.",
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
        "--session",
        type=pathlib.Path,
        required=True,
        help="The file that holds the GitHub session, which --login writes and a sweep reads.",
    )
    parser.add_argument(
        "--record",
        type=pathlib.Path,
        default=RECORD,
        help="The file that lists the repositories done, which stays after run.sh and its clone are gone "
        "(default: %(default)s).",
    )
    arguments = parser.parse_args()

    with playwright.sync_api.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=not (arguments.headed or arguments.login))
        try:
            if arguments.login:
                status = log_in(browser=browser, session=arguments.session)
            else:
                status = sweep(
                    context=browser.new_context(storage_state=arguments.session),
                    names=_select(arguments),
                    record=arguments.record,
                    delay=arguments.delay,
                )
        finally:
            browser.close()
    return status


def _select(arguments: argparse.Namespace, /) -> list[str]:
    arguments.record.parent.mkdir(parents=True, exist_ok=True)
    if arguments.repositories:
        names = arguments.repositories
    else:
        done = set(arguments.record.read_text().split()) if arguments.record.exists() else set()
        listed = list_dandiset_repositories(ORGANIZATION)
        names = [name for name in listed if name not in done]
        if len(names) < len(listed):
            print(f"Skipping {len(listed) - len(names)} repositories done before, as listed in {arguments.record}.")
    return names[: arguments.limit]


if __name__ == "__main__":
    sys.exit(main())
