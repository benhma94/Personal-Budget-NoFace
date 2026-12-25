"""Copy the shared tax-parameter files from the site repo into NoFace.

    python app/scripts/sync_tax_params.py --site PATH [--check]

Reads ``PATH/data/tax-parameters/ca/*.json`` (benhma94.github.io), validates
every file with ``finance_hub.tax_params`` before writing anything, then copies
them byte for byte into ``app/src/finance_hub/tax_parameters/ca/`` and prints
which files changed. A JSON file in the snapshot that the site no longer has
is removed.

``--check`` changes nothing: it exits 1 when the snapshot differs from the
site files (or a site file is invalid), else 0.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "src"))

from finance_hub import tax_params  # noqa: E402

SITE_SUBDIR = Path("data") / "tax-parameters" / "ca"
DEST = APP / "src" / "finance_hub" / "tax_parameters" / "ca"


def validate_site_files(files: dict[str, bytes]) -> list[str]:
    """Problems across the site's files, each prefixed with its file name."""
    problems: list[str] = []
    docs = {}
    for name, data in sorted(files.items()):
        try:
            docs[name] = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            problems.append(f"{name}: not valid JSON ({error})")
    if "index.json" not in files:
        problems.append("index.json is missing")
    index = docs.get("index.json")
    history_name = "history.json"
    if isinstance(index, dict) and isinstance(index.get("history"), str):
        history_name = index["history"]
    year_names = {}
    for name, doc in docs.items():
        match = tax_params.YEAR_FILE.match(name)
        if name == "index.json":
            found = tax_params.validate_index_document(doc)
        elif match:
            year_names[int(match.group(1))] = name
            found = tax_params.validate_year_document(doc)
            if not found and doc["year"] != int(match.group(1)):
                found = [f"the file says year {doc['year']}"]
        elif name == history_name:
            found = tax_params.validate_history_document(doc)
        else:
            found = ["not a year, index or history file"]
        problems += [f"{name}: {problem}" for problem in found]
    if isinstance(index, dict) and isinstance(index.get("years"), list):
        if sorted(year_names) != index["years"]:
            problems.append(
                f"index.json: years {index['years']} do not match the year files {sorted(year_names)}"
            )
        history = index.get("history")
        if isinstance(history, str) and history not in files:
            problems.append(f"index.json: names {history}, which is missing")
    if not year_names:
        problems.append("no <year>.json files")
    return problems


def plan_changes(files: dict[str, bytes], dest: Path) -> list[tuple[str, str]]:
    """[(action, name)] where action is 'added', 'updated' or 'removed'."""
    changes = []
    for name, data in sorted(files.items()):
        target = dest / name
        if not target.is_file():
            changes.append(("added", name))
        elif target.read_bytes() != data:
            changes.append(("updated", name))
    if dest.is_dir():
        for path in sorted(dest.glob("*.json")):
            if path.name not in files:
                changes.append(("removed", path.name))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True, type=Path, help="checkout of benhma94.github.io")
    parser.add_argument("--check", action="store_true", help="report differences, change nothing")
    args = parser.parse_args(argv)

    source = args.site / SITE_SUBDIR
    if not source.is_dir():
        print(f"No tax-parameter folder at {source}", file=sys.stderr)
        return 2
    files = {path.name: path.read_bytes() for path in sorted(source.glob("*.json"))}

    problems = validate_site_files(files)
    if problems:
        print("The site files are not valid; nothing was copied:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1

    changes = plan_changes(files, DEST)
    if args.check:
        if changes:
            print("The NoFace snapshot differs from the site files:")
            for action, name in changes:
                print(f"  {name}: would be {action}")
            print("Run sync_tax_params.py without --check to update it.")
            return 1
        print(f"OK: the snapshot matches the site ({len(files)} files).")
        return 0

    DEST.mkdir(parents=True, exist_ok=True)
    for action, name in changes:
        if action == "removed":
            (DEST / name).unlink()
        else:
            (DEST / name).write_bytes(files[name])
    if changes:
        for action, name in changes:
            print(f"{name}: {action}")
    else:
        print("No changes: the snapshot already matches the site.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
