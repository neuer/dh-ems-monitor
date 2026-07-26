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
            "migrate",
        ):
            self.assertRegex(source, rf"(?m)^  {service}:$")
        self.assertNotIn("mock-ems", source)
        self.assertNotIn("vite", source.lower())
        self.assertIn("internal: true", source)
        self.assertIn("archive_mode=on", source)
        self.assertIn("nginx:1.30.4-alpine", source)
        self.assertIn("read_only: true", source)
        self.assertIn("cap_drop: [ALL]", source)
        self.assertIn("no-new-privileges:true", source)
        self.assertIn("restart: always", source)
        self.assertIn("driver: local", source)
        self.assertIn("DATABASE_URL_FILE: /run/secrets/database_url", source)
        self.assertIn(
            "APP_DB_PASSWORD_FILE: /run/secrets/database_app_password",
            source,
        )
        self.assertIn("OUTBOUND_CA_BUNDLE_PATH", source)
        self.assertIn("API_TRUSTED_PROXIES", source)
        self.assertNotRegex(source, r"(?m)^\s+DB_PORT:")
        self.assertNotRegex(source, r"(?m)^\s+REDIS_PORT:")

    def test_nginx_terminates_tls_and_enforces_self_hosted_fonts(self) -> None:
        nginx = (
            ROOT / "deploy/nginx/nginx.conf"
        ).read_text(encoding="utf-8")
        for contract in (
            "listen 8443 ssl",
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
        self.assertIn("FROM nginx:1.30.4-alpine", dockerfile)
        self.assertIn("@sha256:", dockerfile)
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
            "barlow-latin-400-normal.woff2",
            "barlow-latin-500-normal.woff2",
            "barlow-latin-600-normal.woff2",
            "barlow-latin-700-normal.woff2",
            "barlow-semi-condensed-latin-500-normal.woff2",
            "barlow-semi-condensed-latin-600-normal.woff2",
            "barlow-semi-condensed-latin-700-normal.woff2",
            "jetbrains-mono-latin-400-normal.woff2",
            "jetbrains-mono-latin-500-normal.woff2",
            "jetbrains-mono-latin-600-normal.woff2",
            "noto-sans-sc-chinese-simplified-400-normal.woff2",
            "noto-sans-sc-chinese-simplified-500-normal.woff2",
            "noto-sans-sc-chinese-simplified-700-normal.woff2",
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
            "20??????T??????Z",
        ):
            self.assertIn(contract, basebackup)
        self.assertIn("86400", scheduler)
        self.assertTrue(
            os.access(ROOT / "deploy/backup/basebackup.sh", os.X_OK)
        )
        self.assertTrue(
            os.access(ROOT / "deploy/backup/scheduler.sh", os.X_OK)
        )
        migration = (
            ROOT / "deploy/migrations/apply.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("schema_migrations", migration)
        self.assertIn("sha256sum", migration)
        self.assertIn("pg_advisory_xact_lock", migration)
        self.assertIn("sanitized_body", migration)
        self.assertIn(
            "unbalanced migration transaction wrapper",
            migration,
        )
        role_script = (
            ROOT / "deploy/postgres/provision-runtime-role.sh"
        ).read_text(encoding="utf-8")
        for contract in (
            "NOSUPERUSER",
            "NOCREATEDB",
            "NOCREATEROLE",
            "NOINHERIT",
            "NOREPLICATION",
            "NOBYPASSRLS",
            "pg_auth_members",
            "REVOKE TEMPORARY ON DATABASE",
            "REVOKE CREATE ON SCHEMA public",
            "GRANT SELECT, INSERT, UPDATE, DELETE",
        ):
            self.assertIn(contract, role_script)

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
        self.assertRegex(makefile, r"(?m)^security-scan:")
        self.assertRegex(makefile, r"(?m)^restore-drill:")
        self.assertRegex(makefile, r"(?m)^release-ci:")
        self.assertTrue((ROOT / ".github/workflows/ci.yml").is_file())
        self.assertTrue((ROOT / "tests/prod/security-scan.sh").is_file())
        restore = ROOT / "tests/prod/restore-drill.sh"
        self.assertTrue(restore.is_file())
        restore_source = restore.read_text(encoding="utf-8")
        self.assertIn("pg_verifybackup", restore_source)
        self.assertIn("--network none", restore_source)
        self.assertIn("schema_migrations", restore_source)
        self.assertIn("MIGRATION_MIN_COUNT", restore_source)


if __name__ == "__main__":
    unittest.main()
