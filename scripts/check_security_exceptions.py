#!/usr/bin/env python3
"""Validate deploy/security-exceptions.yaml (issue #70).

Runs before any scanner in the supply-chain gate. An exception that has
expired, or that never carried an owner and a reason, must fail the build
rather than keep suppressing a finding nobody is accountable for.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "deploy" / "security-exceptions.yaml"

SCOPES = frozenset({"secrets", "python", "npm", "iac", "license"})
MAX_WINDOW = dt.timedelta(days=90)
REQUIRED = ("id", "scope", "owner", "reason", "expires")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def problems(document: Any, today: dt.date) -> list[str]:
    if not isinstance(document, dict) or "exceptions" not in document:
        return ["policy file must be a mapping with an 'exceptions' key"]
    entries = document["exceptions"]
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        return ["'exceptions' must be a list"]

    found: list[str] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(entries):
        label = f"exceptions[{index}]"
        if not isinstance(entry, dict):
            found.append(f"{label}: must be a mapping")
            continue
        missing = [field for field in REQUIRED if not entry.get(field)]
        if missing:
            found.append(f"{label}: missing {', '.join(missing)}")
            continue
        identifier = str(entry["id"])
        scope = str(entry["scope"])
        owner = str(entry["owner"]).strip()
        reason = str(entry["reason"]).strip()
        if not _ID.match(identifier):
            found.append(f"{label}: invalid id {identifier!r}")
        if scope not in SCOPES:
            found.append(
                f"{label}: scope must be one of {sorted(SCOPES)}"
            )
        if len(owner) < 2 or owner.startswith("@team"):
            # A team alias is nobody; findings need a person.
            found.append(f"{label}: owner must name a person")
        if len(reason) < 12:
            found.append(f"{label}: reason must explain the acceptance")
        key = (identifier, scope)
        if key in seen:
            found.append(f"{label}: duplicate {identifier} for {scope}")
        seen.add(key)

        expires = entry["expires"]
        if isinstance(expires, dt.datetime):
            expires = expires.date()
        if not isinstance(expires, dt.date):
            found.append(f"{label}: expires must be a YYYY-MM-DD date")
            continue
        if expires < today:
            found.append(
                f"{label}: expired on {expires.isoformat()} "
                f"(owner {owner})"
            )
        elif expires - today > MAX_WINDOW:
            found.append(
                f"{label}: expires {expires.isoformat()} is more than "
                f"{MAX_WINDOW.days} days out"
            )
    return found


def main() -> int:
    if not POLICY.exists():
        print(f"missing {POLICY}", file=sys.stderr)
        return 1
    document = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    found = problems(document, dt.date.today())
    if found:
        print("security exception policy rejected:", file=sys.stderr)
        for problem in found:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    count = len((document or {}).get("exceptions") or [])
    print(f"security exception policy ok ({count} active)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
