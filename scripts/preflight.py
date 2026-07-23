#!/usr/bin/env python3
"""Read-only readiness gate for unattended Sprint 0-6 development."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIN_FREE_GIB = float(os.environ.get("MIN_FREE_GIB", "25"))


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def run(*args: str, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def command_version(command: str, *args: str) -> tuple[bool, str]:
    path = shutil.which(command)
    if not path:
        return False, f"{command} not found"
    result = run(path, *args)
    text = (result.stdout or result.stderr).strip().splitlines()
    return result.returncode == 0, text[0] if text else f"{command} returned {result.returncode}"


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for filename in (".env.example", ".env"):
        path = ROOT / filename
        if not path.exists():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    values.update({key: value for key, value in os.environ.items() if key in values})
    return values


def port_available(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def main() -> int:
    checks: list[Check] = []

    required = {
        "PRD": ROOT / "docs/PRD.md",
        "EMS V2.23 PDF": ROOT / "docs/共济基础设施监控数据接入标准V2.23.pdf",
        "UI prototype": ROOT / "docs/ui-prototype.html",
        "AUTOPILOT": ROOT / "docs/AUTOPILOT.md",
        "PROGRESS": ROOT / "docs/PROGRESS.md",
    }
    for name, path in required.items():
        valid = path.is_file()
        if name == "EMS V2.23 PDF" and valid:
            valid = path.stat().st_size > 500_000 and path.read_bytes()[:4] == b"%PDF"
        checks.append(Check(name, valid, str(path.relative_to(ROOT)) if valid else f"missing: {path.relative_to(ROOT)}"))

    checks.append(Check("Python", sys.version_info >= (3, 12), sys.version.split()[0]))

    git_ok, git_version = command_version("git", "--version")
    checks.append(Check("Git", git_ok, git_version))

    node_ok, node_version = command_version("node", "--version")
    node_major = re.search(r"(\d+)", node_version)
    checks.append(
        Check(
            "Node >=20",
            node_ok and bool(node_major) and int(node_major.group(1)) >= 20,
            f"{node_version}; dev runtime remains pinned to node:20-alpine",
        )
    )

    docker_ok, docker_version = command_version("docker", "--version")
    checks.append(Check("Docker CLI", docker_ok, docker_version))
    compose = run("docker", "compose", "version") if docker_ok else None
    checks.append(
        Check(
            "Docker Compose",
            bool(compose and compose.returncode == 0),
            (compose.stdout or compose.stderr).strip() if compose else "docker unavailable",
        )
    )
    info = run("docker", "info", "--format", "{{.ServerVersion}}", timeout=15) if docker_ok else None
    checks.append(
        Check(
            "Docker daemon",
            bool(info and info.returncode == 0 and info.stdout.strip()),
            info.stdout.strip() if info and info.returncode == 0 else (info.stderr.strip() if info else "docker unavailable"),
        )
    )

    inside_git = run("git", "rev-parse", "--show-toplevel") if git_ok else None
    checks.append(
        Check(
            "Git repository",
            bool(inside_git and inside_git.returncode == 0 and Path(inside_git.stdout.strip()).resolve() == ROOT),
            inside_git.stdout.strip() if inside_git and inside_git.returncode == 0 else "not a repository",
        )
    )
    status = run("git", "status", "--porcelain") if inside_git and inside_git.returncode == 0 else None
    checks.append(
        Check(
            "Clean worktree",
            bool(status is not None and status.returncode == 0 and not status.stdout.strip()),
            "clean" if status is not None and not status.stdout.strip() else "commit or explain pending changes",
        )
    )

    free_gib = shutil.disk_usage(ROOT).free / (1024**3)
    checks.append(Check("Free disk", free_gib >= MIN_FREE_GIB, f"{free_gib:.1f} GiB free; require >= {MIN_FREE_GIB:g} GiB"))

    env = load_env()
    port_keys = ("DB_PORT", "REDIS_PORT", "MOCK_EMS_PORT", "API_PORT", "COLLECTOR_RECV_PORT", "FRONTEND_PORT")
    for key in port_keys:
        raw = env.get(key, "")
        try:
            port = int(raw)
            valid = 1 <= port <= 65535 and port_available(port)
            detail = f"{port} available" if valid else f"{port} occupied or invalid"
        except ValueError:
            valid = False
            detail = f"invalid integer: {raw!r}"
        checks.append(Check(f"Port {key}", valid, detail))

    ready = all(item.ok for item in checks)
    payload = {
        "status": "READY" if ready else "BLOCKED",
        "root": str(ROOT),
        "checks": [asdict(item) for item in checks],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
