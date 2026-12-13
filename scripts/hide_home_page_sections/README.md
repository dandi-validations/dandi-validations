# Hide the Releases and Packages of the Dandiset repositories

GitHub has no API for these home page sections, so `run.sh` unticks them in a browser.
Paste this into a bash terminal (on WSL, one with WSLg), then sign in to GitHub in the window it opens.

```bash
{
  git clone --depth 1 https://github.com/dandi-validations/dandi-validations ~/hide-home-page-sections &&
  bash ~/hide-home-page-sections/scripts/hide_home_page_sections/run.sh
  rm -rf ~/hide-home-page-sections
}
```

To try one repository first, add `--repositories 000003 --headed` after `run.sh`.

Each repository it finishes is listed in `~/.local/state/dandi-validations/hide_home_page_sections.txt`, which stays after the clone is removed.
Paste the same lines again to carry on from where a run stopped, or later to reach the repositories made since.
To check every repository again, delete that file first.
