from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class ContinuousIntegrationContractTests(unittest.TestCase):
    def test_frontend_manifest_and_exact_lock_are_committed(self) -> None:
        manifest_path = ROOT / "frontend/package.json"
        lock_path = ROOT / "frontend/package-lock.json"
        index_path = ROOT / "frontend/index.html"
        entry_path = ROOT / "frontend/src/main.js"
        self.assertTrue(manifest_path.is_file(), "frontend/package.json")
        self.assertTrue(lock_path.is_file(), "frontend/package-lock.json")
        self.assertTrue(index_path.is_file(), "frontend/index.html")
        self.assertTrue(entry_path.is_file(), "frontend/src/main.js")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertTrue(manifest["private"])
        self.assertEqual(manifest["packageManager"], "npm@10.8.2")
        self.assertEqual(manifest["engines"]["node"], ">=20")
        self.assertEqual(manifest["scripts"]["dev"], "vite")
        self.assertEqual(manifest["scripts"]["build"], "vite build")

        dependencies = manifest["dependencies"]
        for package in ("axios", "pinia"):
            self.assertIn(package, dependencies)
        for package, expected_major in (
            ("vue", "3"),
            ("vue-router", "4"),
            ("echarts", "5"),
        ):
            self.assertRegex(dependencies[package], rf"^\^{expected_major}\.")
        self.assertRegex(manifest["devDependencies"]["vite"], r"^\^5\.")

        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        self.assertEqual(lock["lockfileVersion"], 3)
        for package in (*dependencies, *manifest["devDependencies"]):
            entry = lock["packages"][f"node_modules/{package}"]
            self.assertRegex(entry["version"], r"^\d+\.\d+\.\d+")

    def test_make_ci_uses_both_language_locks(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        for target in (
            "backend-test",
            "frontend-install",
            "frontend-test",
            "frontend-build",
            "test",
            "ci",
        ):
            self.assertRegex(makefile, rf"(?m)^{re.escape(target)}:")

        self.assertIn("uv pip sync", makefile)
        self.assertIn("backend/requirements.lock", makefile)
        self.assertIn("$(VENV)/bin/python -m pytest backend/tests", makefile)
        self.assertIn("mock-ems/tests", makefile)
        self.assertIn("PYTHONPATH=mock-ems", makefile)
        self.assertRegex(makefile, r"npm ci --prefix frontend(?:\s|$)")
        self.assertIn("npm test --prefix frontend", makefile)
        self.assertIn("npm run build --prefix frontend", makefile)
        ci_line = next(
            line for line in makefile.splitlines() if line.startswith("ci:")
        )
        self.assertTrue(
            {
                "backend-test",
                "frontend-test",
                "frontend-build",
            }.issubset(ci_line.split()[1:])
        )
        self.assertIn("mock-ems/mock_ems", makefile)

    def test_compose_isolates_container_node_modules_from_the_host(self) -> None:
        compose = (ROOT / "deploy/docker-compose.dev.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("frontend-node-modules:/app/node_modules", compose)
        self.assertRegex(compose, r"(?m)^  frontend-node-modules:$")
        self.assertIn("npm ci --no-audit --fund=false", compose)


if __name__ == "__main__":
    unittest.main()
