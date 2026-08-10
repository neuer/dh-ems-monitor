#!/usr/bin/env python3
"""Stop the modules split in issue #71 from growing back.

The thresholds are ratchets, not targets: each is set just above the file's
current size, so the gate only fails when a file gets *worse*. Lowering a
number after a further split is expected; raising one needs a reason in the
commit that raises it.
"""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# path -> maximum lines. Only files this issue actually addressed, so the gate
# stays honest instead of pretending to bound the whole codebase.
LIMITS: dict[str, int] = {
    "backend/app/api/application.py": 1800,
    "backend/app/api/protocols.py": 400,
    "backend/app/api/schemas.py": 700,
    "backend/app/worker/notification_pipeline.py": 1700,
    "backend/app/worker/notification_rendering.py": 300,
}


def main() -> int:
    failures: list[str] = []
    for relative, limit in sorted(LIMITS.items()):
        path = ROOT / relative
        if not path.exists():
            failures.append(f"{relative}: missing (update LIMITS if renamed)")
            continue
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > limit:
            failures.append(
                f"{relative}: {lines} lines exceeds {limit}; "
                "split it or justify raising the limit"
            )
    if failures:
        print("module size ratchet failed:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(f"module size ratchet ok ({len(LIMITS)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
