"""
Count the issues of each file of the Dandiset, by severity, from the results of its validation.

Usage: python count_issues_by_file.py RESULTS DANDISET_DIRECTORY TABLE
"""

import collections
import json
import pathlib
import sys

SEVERITIES = ("CRITICAL", "ERROR", "WARNING", "HINT")

results_path, dandiset_directory, table_path = map(pathlib.Path, sys.argv[1:])
counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
for line in results_path.read_text().splitlines():
    result = json.loads(line)
    if result.get("path") and result.get("severity") in SEVERITIES:
        file = pathlib.Path(result["path"]).relative_to(dandiset_directory.resolve()).as_posix()
        counts[file][result["severity"]] += 1

rows = ["\t".join(["path", *(severity.lower() for severity in SEVERITIES)])]
rows += ["\t".join([file, *(str(counts[file][severity]) for severity in SEVERITIES)]) for file in sorted(counts)]
table_path.write_text("\n".join(rows) + "\n")
