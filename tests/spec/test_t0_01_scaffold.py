from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class MonorepoScaffoldTests(unittest.TestCase):
    def test_required_monorepo_directories_exist(self) -> None:
        expected = (
            "backend/app/api",
            "backend/app/collector",
            "backend/app/worker",
            "backend/app/core",
            "backend/app/models",
            "backend/app/services",
            "backend/app/schemas",
            "backend/app/entry",
            "backend/tests",
            "frontend/src/views",
            "frontend/src/components",
            "frontend/src/stores",
            "frontend/src/api",
            "frontend/src/styles",
            "mock-ems",
            "deploy/migrations",
            "deploy/nginx",
            "tests/e2e",
        )
        for relative in expected:
            self.assertTrue((ROOT / relative).is_dir(), relative)

    def test_repository_tooling_contract_exists(self) -> None:
        gitignore_path = ROOT / ".gitignore"
        self.assertTrue(gitignore_path.is_file(), ".gitignore")
        gitignore = gitignore_path.read_text(encoding="utf-8").splitlines()
        for ignored_path in (
            ".env",
            ".venv/",
            "__pycache__/",
            ".ruff_cache/",
            "node_modules/",
            "dist/",
        ):
            self.assertIn(ignored_path, gitignore)

        editorconfig_path = ROOT / ".editorconfig"
        self.assertTrue(editorconfig_path.is_file(), ".editorconfig")
        editorconfig = editorconfig_path.read_text(encoding="utf-8")
        self.assertRegex(editorconfig, r"(?m)^root\s*=\s*true$")

        makefile_path = ROOT / "Makefile"
        self.assertTrue(makefile_path.is_file(), "Makefile")
        makefile = makefile_path.read_text(encoding="utf-8")
        self.assertRegex(makefile, r"(?m)^PYTHON\s+\?=\s+python3\.12$")
        for target in ("dev", "test", "ci"):
            self.assertRegex(makefile, rf"(?m)^{target}:")

    def test_backend_dependencies_are_declared_and_exactly_locked(self) -> None:
        manifest_path = ROOT / "backend/requirements.txt"
        lock_path = ROOT / "backend/requirements.lock"
        self.assertTrue(manifest_path.is_file(), "backend/requirements.txt")
        self.assertTrue(lock_path.is_file(), "backend/requirements.lock")

        declared = manifest_path.read_text(encoding="utf-8").lower()
        for requirement in (
            "fastapi~=0.115",
            "uvicorn[standard]",
            "sqlalchemy[asyncio]~=2.0",
            "asyncpg",
            "redis~=5.0",
            "httpx",
            "pydantic-settings~=2.0",
            "ldap3",
            "cryptography",
            "openpyxl",
            "loguru",
            "apscheduler~=3.10",
            "websockets",
            "pytest",
            "pytest-asyncio",
            "ruff",
        ):
            self.assertIn(requirement, declared)
        self.assertNotIn("python-ldap", declared)
        self.assertIsNone(re.search(r"(?m)^celery(?:[<>=~!]|$)", declared))

        locked = lock_path.read_text(encoding="utf-8").lower()
        for package in (
            "apscheduler",
            "asyncpg",
            "cryptography",
            "fastapi",
            "httpx",
            "ldap3",
            "loguru",
            "openpyxl",
            "pydantic-settings",
            "pytest",
            "pytest-asyncio",
            "redis",
            "ruff",
            "sqlalchemy",
            "uvicorn",
            "websockets",
        ):
            self.assertRegex(locked, rf"(?m)^{package}==\S+(?:\s+;\s+.+)?$")

        effective_lines = (
            line
            for line in locked.splitlines()
            if line and not line.startswith((" ", "#"))
        )
        for line in effective_lines:
            self.assertRegex(
                line,
                r"^[a-z0-9][a-z0-9._-]*==\S+(?:\s+;\s+.+)?$",
                f"lock entry is not exact: {line}",
            )


if __name__ == "__main__":
    unittest.main()
