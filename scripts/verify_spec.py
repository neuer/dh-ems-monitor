#!/usr/bin/env python3
"""Deterministic repository-spec verification without changing workspace state."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(args), flush=True)
    return subprocess.run(args, cwd=ROOT, check=False, text=True)


def load_yaml_with_ruby(path: Path) -> dict[str, Any]:
    ruby = shutil.which("ruby")
    if not ruby:
        raise RuntimeError("ruby is required for bootstrap OpenAPI syntax validation")
    program = (
        "require 'yaml'; require 'json'; "
        "doc = YAML.load_file(ARGV[0]); "
        "abort('root must be mapping') unless doc.is_a?(Hash); "
        "STDOUT.write(JSON.generate(doc))"
    )
    result = subprocess.run(
        [ruby, "-e", program, str(path)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "OpenAPI YAML parse failed")
    return json.loads(result.stdout)


def resolve_refs(document: dict[str, Any]) -> None:
    missing: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            ref = value.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/"):
                target: Any = document
                try:
                    for token in ref[2:].split("/"):
                        target = target[token.replace("~1", "/").replace("~0", "~")]
                except (KeyError, TypeError):
                    missing.append(ref)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(document)
    if missing:
        raise RuntimeError("unresolved OpenAPI refs: " + ", ".join(sorted(set(missing))))


def ensure_read_only_scope() -> None:
    forbidden = ("set_event_rules", "/north/setting")
    source_roots = [ROOT / name for name in ("backend", "frontend", "mock-ems")]
    violations: list[str] = []
    for source_root in source_roots:
        if not source_root.exists():
            continue
        for path in source_root.rglob("*"):
            if not path.is_file() or any(
                part in {".venv", "node_modules", "dist", ".polish"}
                for part in path.parts
            ):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if any(token in text for token in forbidden):
                violations.append(str(path.relative_to(ROOT)))
    if violations:
        raise RuntimeError("phase-1 EMS write surface found: " + ", ".join(sorted(violations)))


def main() -> int:
    tests = run([sys.executable, "-m", "unittest", "discover", "-s", "tests/spec", "-p", "test_*.py", "-v"])
    if tests.returncode:
        return tests.returncode

    try:
        openapi = load_yaml_with_ruby(ROOT / "openapi.yaml")
        resolve_refs(openapi)
        if openapi.get("openapi") != "3.0.3":
            raise RuntimeError("openapi version must remain 3.0.3")
        ensure_read_only_scope()
    except (RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    diff_check = run(["git", "diff", "--check"])
    if diff_check.returncode:
        return diff_check.returncode

    compose = run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "-f",
            "deploy/docker-compose.dev.yml",
            "config",
            "--no-env-resolution",
            "--no-path-resolution",
            "-q",
        ]
    )
    if compose.returncode:
        return compose.returncode

    print("SPEC_VERIFY=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
