from __future__ import annotations

import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


class WorkflowConfigTests(unittest.TestCase):
    def test_quality_cache_path_uses_job_level_context(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "UV_CACHE_DIR: ${{ github.workspace }}/.uv-cache",
            workflow,
        )
        self.assertNotIn("UV_CACHE_DIR: ${{ runner.temp }}/uv-cache", workflow)

    def test_quality_job_discovers_every_test_module(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("unittest discover -s tests -t .", workflow)
        self.assertNotIn("pip install --disable-pip-version-check uv", workflow)

    def test_integration_tests_cover_minimum_and_latest_host(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('astrbot: ["v4.26.8", "latest"]', workflow)
        self.assertIn("continue-on-error: ${{ matrix.astrbot == 'latest' }}", workflow)


if __name__ == "__main__":
    unittest.main()
