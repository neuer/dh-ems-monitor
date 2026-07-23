from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class DevelopmentComposeTests(unittest.TestCase):
    def test_backend_image_uses_locked_python_312_dependencies(self) -> None:
        dockerfile_path = ROOT / "backend/Dockerfile"
        self.assertTrue(dockerfile_path.is_file(), "backend/Dockerfile")

        dockerfile = dockerfile_path.read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("COPY requirements.lock", dockerfile)
        self.assertIn("-r requirements.lock", dockerfile)
        self.assertIn("COPY app", dockerfile)

    def test_mock_image_uses_the_pinned_runtime_and_port(self) -> None:
        dockerfile_path = ROOT / "mock-ems/Dockerfile"
        self.assertTrue(dockerfile_path.is_file(), "mock-ems/Dockerfile")

        dockerfile = dockerfile_path.read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("EXPOSE 9000", dockerfile)
        self.assertIn(
            'CMD ["python", "-m", "http.server", "9000", "--bind", "0.0.0.0"]',
            dockerfile,
        )

    def test_compose_build_contexts_and_dev_addresses_match_the_contract(self) -> None:
        compose = (ROOT / "deploy/docker-compose.dev.yml").read_text(
            encoding="utf-8"
        )
        self.assertEqual(compose.count("build: ../backend"), 3)
        self.assertIn("build: ../mock-ems", compose)
        self.assertIn('"${MOCK_EMS_PORT:-29000}:9000"', compose)
        self.assertIn('"${COLLECTOR_RECV_PORT:-28800}:8800"', compose)

        expected = (
            "base_url=http://mock-ems:9000, "
            "recv_host=collector, recv_port=8800"
        )
        env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
        dev_spec = (ROOT / "docs/DEV-SPEC.md").read_text(encoding="utf-8")
        self.assertIn(expected, env_example)
        self.assertIn("http://mock-ems:9000", dev_spec)
        self.assertIn("recv_host=collector, recv_port=8800", dev_spec)


if __name__ == "__main__":
    unittest.main()
