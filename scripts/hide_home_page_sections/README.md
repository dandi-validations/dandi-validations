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
