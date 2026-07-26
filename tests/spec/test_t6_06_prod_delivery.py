from __future__ import annotations

import json
import os
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class T606ProductionDeliveryContract(unittest.TestCase):
    def test_prod_compose_is_static_only_and_network_isolated(self) -> None:
        compose_path = ROOT / "deploy/docker-compose.prod.yml"
        self.assertTrue(compose_path.is_file())
        source = compose_path.read_text(encoding="utf-8")
        for service in (
            "timescaledb",
            "redis",
            "api",
            "collector",
            "worker",
            "nginx",
            "backup",
        ):
            self.assertRegex(source, rf"(?m)^  {service}:$")
        self.assertNotIn("mock-ems", source)
        self.assertNotIn("vite", source.lower())
        self.assertIn("internal: true", source)
        self.assertIn("archive_mode=on", source)
        self.assertIn("nginx:1.27-alpine", source)
        self.assertNotRegex(source, r"(?m)^\s+DB_PORT:")
        self.assertNotRegex(source, r"(?m)^\s+REDIS_PORT:")

    def test_nginx_terminates_tls_and_enforces_self_hosted_fonts(self) -> None:
        nginx = (
            ROOT / "deploy/nginx/nginx.conf"
        ).read_text(encoding="utf-8")
        for contract in (
            "listen 443 ssl",
            "ssl_protocols TLSv1.2 TLSv1.3",
            "Content-Security-Policy",
            "font-src 'self'",
            "proxy_pass http://api:8000",
            "try_files $uri $uri/ /index.html",
        ):
            self.assertIn(contract, nginx)
        dockerfile = (
            ROOT / "deploy/nginx/Dockerfile"
        ).read_text(encoding="utf-8")
        self.assertIn("FROM node:20-alpine", dockerfile)
        self.assertIn("FROM nginx:1.27-alpine", dockerfile)
        self.assertIn("npm ci", dockerfile)
        self.assertIn("npm run build", dockerfile)

    def test_frontend_fonts_are_local_and_exactly_locked(self) -> None:
        index = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
        self.assertNotIn("fonts.googleapis.com", index)
        self.assertNotIn("fonts.gstatic.com", index)
        package = json.loads(
            (ROOT / "frontend/package.json").read_text(encoding="utf-8")
        )
        for dependency in (
            "@fontsource/barlow",
            "@fontsource/barlow-semi-condensed",
            "@fontsource/jetbrains-mono",
            "@fontsource/noto-sans-sc",
        ):
            self.assertIn(dependency, package["dependencies"])
        fonts = (
            ROOT / "frontend/src/styles/fonts.css"
        ).read_text(encoding="utf-8")
        for family in (
            "barlow/400.css",
            "barlow/500.css",
            "barlow/600.css",
            "barlow/700.css",
            "barlow-semi-condensed/500.css",
            "barlow-semi-condensed/600.css",
            "barlow-semi-condensed/700.css",
            "jetbrains-mono/400.css",
            "jetbrains-mono/500.css",
            "jetbrains-mono/600.css",
            "noto-sans-sc/400.css",
            "noto-sans-sc/500.css",
            "noto-sans-sc/700.css",
        ):
            self.assertIn(family, fonts)

    def test_backup_scripts_cover_daily_basebackup_wal_and_retention(
        self,
    ) -> None:
        basebackup = (
            ROOT / "deploy/backup/basebackup.sh"
        ).read_text(encoding="utf-8")
        scheduler = (
            ROOT / "deploy/backup/scheduler.sh"
        ).read_text(encoding="utf-8")
        for contract in (
            "pg_basebackup",
            "pg_verifybackup",
            "backup_manifest",
            "BACKUP_RETENTION_DAYS",
            "WAL_RETENTION_DAYS",
        ):
            self.assertIn(contract, basebackup)
        self.assertIn("86400", scheduler)
        self.assertTrue(
            os.access(ROOT / "deploy/backup/basebackup.sh", os.X_OK)
        )
        self.assertTrue(
            os.access(ROOT / "deploy/backup/scheduler.sh", os.X_OK)
        )

    def test_ops_and_isolation_verifier_close_delivery_boundary(self) -> None:
        ops = (ROOT / "docs/OPS.md").read_text(encoding="utf-8")
        for heading in (
            "生产部署",
            "内部 CA",
            "备份",
            "恢复",
            "常见故障",
            "人工发布门禁",
        ):
            self.assertIn(heading, ops)
        verifier = ROOT / "tests/prod/verify.sh"
        self.assertTrue(verifier.is_file())
        self.assertTrue(os.access(verifier, os.X_OK))
        source = verifier.read_text(encoding="utf-8")
        for contract in (
            "openssl",
            "docker compose",
            "font-check.mjs",
            "curl",
            "down --volumes",
            "mktemp -d",
            'find "$VERIFY_DIR" -depth -delete',
        ):
            self.assertIn(contract, source)
        self.assertIn(
            "--entrypoint /opt/dcm/backup/basebackup.sh backup",
            ops,
        )
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertRegex(makefile, r"(?m)^prod-verify:")


if __name__ == "__main__":
    unittest.main()
