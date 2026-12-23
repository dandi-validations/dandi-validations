"""
Record the dandi-validation image's software, and check that its validators make up its version code.

DANDI Validations pins an image by its tag, its version code: each validator's letter, then its
release. A capsule's run refuses to go on in an image whose validators make up another code.

Usage: python check_image.py VERSIONS_FILE VERSION_CODE
"""

import json
import pathlib
import subprocess
import sys

# Each validator's letter in a version code, in its order, as dandi-validations forms it.
LETTERS = {"dandi": "d", "dandischema": "s", "nwbinspector": "n", "pynwb": "p", "hdmf": "h", "bids-validator-deno": "b"}

versions_path, expected = pathlib.Path(sys.argv[1]), sys.argv[2]
report = subprocess.run(["dandi-validation-versions"], check=True, capture_output=True, text=True).stdout
versions_path.write_text(report)
versions = json.loads(report)["validator_versions"]
version_code = "".join(f"{letter}{versions[name].split('+', 1)[0]}" for name, letter in LETTERS.items())
if version_code != expected:
    sys.exit(f"The image's validators make up version code {version_code}, not {expected}.")
print(f"Version code {version_code}")
