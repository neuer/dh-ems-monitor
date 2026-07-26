from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class T605E2EDeliveryContract(unittest.TestCase):
    def test_compose_e2e_runner_is_isolated_and_covers_a6_restart(self) -> None:
        runner = ROOT / "tests/e2e/run.sh"
        self.assertTrue(runner.is_file())
        self.assertTrue(os.access(runner, os.X_OK))
        source = runner.read_text(encoding="utf-8")
        for contract in (
            "COMPOSE_PROJECT_NAME",
            "docker compose",
            "restart api collector worker",
            "pytest",
            "test:e2e",
            "down --volumes",
        ):
            self.assertIn(contract, source)

    def test_black_box_suite_maps_all_automated_acceptance_scenarios(
        self,
    ) -> None:
        source = (
            ROOT / "tests/e2e/test_acceptance.py"
        ).read_text(encoding="utf-8")
        scenario_ids = {
            int(value)
            for value in re.findall(r"@pytest\.mark\.a(\d+)", source)
        }
        self.assertEqual(
            scenario_ids,
            {1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12},
        )
        self.assertIn("fake_outbox", source)
        self.assertIn("dedup_count", source)
        self.assertIn("storm_summary", source)
        self.assertIn("hmac", source.lower())
        self.assertIn("openpyxl", source)

    def test_browser_regression_is_pinned_and_has_visual_baselines(self) -> None:
        package = json.loads(
            (ROOT / "frontend/package.json").read_text(encoding="utf-8")
        )
        self.assertIn("@playwright/test", package["devDependencies"])
        self.assertIn("test:e2e", package["scripts"])
        config = (
            ROOT / "frontend/e2e/playwright.config.mjs"
        ).read_text(encoding="utf-8")
        suite = (
            ROOT / "frontend/e2e/a14.spec.mjs"
        ).read_text(encoding="utf-8")
        for viewport in (
            "393",
            "852",
            "430",
            "932",
            "1366",
            "768",
            "1920",
            "1080",
        ):
            self.assertIn(viewport, config + suite)
        self.assertIn('browserName: "webkit"', config)
        self.assertIn('channel: "msedge"', config)
        self.assertIn("toHaveScreenshot", suite)
        self.assertIn("FORBIDDEN_EMS_WRITES", suite)
        self.assertIn("rejectEmsWrites", suite)
        for project, screenshot in (
            ("desktop-1366x768", "overview.png"),
            ("mobile-webkit-393x852", "overview.png"),
        ):
            self.assertTrue(
                (
                    ROOT
                    / "frontend/e2e/__screenshots__"
                    / project
                    / screenshot
                ).is_file()
            )

    def test_capacity_smoke_and_manual_soak_are_separate(self) -> None:
        smoke = (ROOT / "tests/perf/smoke.sh").read_text(encoding="utf-8")
        soak = (ROOT / "tests/perf/soak.sh").read_text(encoding="utf-8")
        for source in (smoke, soak):
            self.assertIn("MOCK_DEVICES=500", source)
            self.assertIn("MOCK_POINTS=10000", source)
            self.assertIn("collect_metrics.py", source)
        self.assertIn("24", soak)
        self.assertNotIn("soak", (ROOT / "Makefile").read_text(encoding="utf-8").split("ci:", 1)[1].splitlines()[0])

    def test_make_ci_includes_e2e_and_capacity_smoke(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        ci_header = next(
            line for line in makefile.splitlines() if line.startswith("ci:")
        )
        self.assertIn("e2e", ci_header)
        self.assertIn("perf-smoke", ci_header)


if __name__ == "__main__":
    unittest.main()
