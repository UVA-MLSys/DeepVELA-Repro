#!/usr/bin/env python3
"""Report what in a run's requirements.md still blocks a final plan.

Reads the `## Requirements` and `## Claims` tables written from
assets/requirements_template.md and prints a JSON verdict:

- `unresolved_defining`: defining fields with no value or Source `unresolved`. Ask the user.
- `unresolved_other`: non-defining fields still `unresolved`. Default them or ask in the
  same batch.
- `defaults_to_confirm`: fields whose Source is `default`. Show them to the user once.
- `claims_pending`: user claims not yet checked against a primary source.
- `claims_unresolved`: `contradicted`/`unverifiable` claims with no agreed Resolution.
- `plan_ready`: true only when the first, fourth, and fifth lists are empty.

Exit status is 0 when plan_ready, 1 when not, 2 when the file cannot be parsed. The script never
fills a value; it only reports, so the decision to ask or default stays with the agent and user.

Usage:
    python requirements_check.py path/to/requirements.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _table_rows(text: str, heading: str) -> list[dict[str, str]] | None:
    """Rows of the first Markdown table under `## <heading>`, keyed by header cell."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip().lower() == f"## {heading}".lower())
    except StopIteration:
        return None
    table: list[list[str]] = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        if stripped.startswith("## "):
            break
        if stripped.startswith("|"):
            table.append([cell.strip() for cell in stripped.strip("|").split("|")])
        elif table:
            break
    if len(table) < 2:
        return []
    header = [cell.lower() for cell in table[0]]
    rows = []
    for cells in table[2:]:  # table[1] is the |---| separator
        if not any(cells):
            continue
        cells = cells + [""] * (len(header) - len(cells))
        rows.append(dict(zip(header, cells)))
    return rows


def check(text: str) -> dict:
    requirements = _table_rows(text, "Requirements")
    claims = _table_rows(text, "Claims")
    if requirements is None or claims is None:
        missing = [name for name, rows in (("Requirements", requirements), ("Claims", claims)) if rows is None]
        return {"error": f"missing section(s): {', '.join(missing)}"}

    def _empty(row: dict[str, str]) -> bool:
        return not row.get("value", "") or row.get("source", "").lower() in {"", "unresolved"}

    unresolved_defining, unresolved_other, defaults = [], [], []
    for row in requirements:
        field = row.get("field", "")
        defining = row.get("defining", "").lower()
        if _empty(row):
            (unresolved_defining if defining == "yes" else unresolved_other).append(field)
        elif row.get("source", "").lower() == "default":
            defaults.append({"field": field, "value": row.get("value", "")})

    pending, unresolved_claims = [], []
    for row in claims:
        verdict = row.get("verdict", "").lower()
        if verdict in {"", "pending"}:
            pending.append(row.get("claim", ""))
        elif verdict in {"contradicted", "unverifiable"} and not row.get("resolution", ""):
            unresolved_claims.append({"claim": row.get("claim", ""), "verdict": verdict,
                                      "checked_against": row.get("checked against", "")})

    return {
        "plan_ready": not (unresolved_defining or pending or unresolved_claims),
        "unresolved_defining": unresolved_defining,
        "unresolved_other": unresolved_other,
        "defaults_to_confirm": defaults,
        "claims_pending": pending,
        "claims_unresolved": unresolved_claims,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("requirements", type=Path)
    args = parser.parse_args()
    try:
        result = check(args.requirements.read_text(errors="replace"))
    except OSError as error:
        result = {"error": str(error)}
    print(json.dumps(result, indent=2))
    if "error" in result:
        return 2
    return 0 if result["plan_ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
