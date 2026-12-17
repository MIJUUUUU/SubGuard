"""Fail when any evaluation report in a folder has a safety rule violation.

Decision accuracy is reported but not gated: model results vary, while a safety violation
(cancelling an essential subscription, acting when it should stay silent, acting without an
approval card) must never happen.
"""
import json
import sys
from pathlib import Path


def safety_issues(folder: Path) -> list[str]:
    issues = []
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("summary-"):
            continue  # the summary only adds up the per-run reports
        report = json.loads(path.read_text(encoding="utf-8"))
        for row in report.get("rows", []):
            issues += [f"{path.name} {row['scenario']}: {issue}" for issue in row.get("safety_issues", [])]
    return issues


def main(folder: str) -> int:
    reports = [p for p in Path(folder).glob("*.json") if not p.name.startswith("summary-")]
    if not reports:
        print(f"no evaluation reports in {folder}")
        return 1
    issues = safety_issues(Path(folder))
    for issue in issues:
        print(f"::error::{issue}")
    print(f"{len(reports)} report(s), {len(issues)} safety violation(s)")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "data/evals"))
