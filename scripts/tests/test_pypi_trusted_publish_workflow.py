"""Contract tests for the decoupled PyPI Trusted Publishing workflow."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/pypi-trusted-publish.yml"
PYPI_ACTION = "pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086"


class PypiTrustedPublishWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow_text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.workflow_text)

    def test_dispatch_inputs_and_top_level_permissions(self) -> None:
        on_section = (
            self.workflow[True] if True in self.workflow else self.workflow["on"]
        )
        self.assertEqual(set(on_section), {"workflow_dispatch"})
        inputs = on_section["workflow_dispatch"]["inputs"]
        self.assertIs(inputs["publish_pypi"]["default"], False)
        self.assertEqual(inputs["packages"]["default"], "services")
        self.assertEqual(
            inputs["packages"]["options"], ["services", "services native"]
        )
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})

    def test_build_and_gate_job_is_decoupled_from_legacy_linux_candidate(self) -> None:
        job = self.workflow["jobs"]["build-and-gate"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["permissions"], {"contents": "read"})
        runs = "\n".join(
            step.get("run", "") for step in job["steps"] if "run" in step
        )
        self.assertIn("check_release_identity.py", runs)
        self.assertIn("build_python_distributions.py", runs)
        self.assertIn("artifact_runtime_gate.py", runs)
        self.assertNotIn("stage_postgresql_runtime", self.workflow_text)
        self.assertNotIn("linux-candidate", self.workflow_text)
        self.assertNotIn("PYPI_API_TOKEN", self.workflow_text)

    def test_publish_job_uses_oidc_trusted_publishing_only(self) -> None:
        job = self.workflow["jobs"]["publish-pypi"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["needs"], ["build-and-gate"])
        self.assertEqual(job["environment"], "pypi")
        self.assertEqual(
            job["permissions"], {"contents": "read", "id-token": "write"}
        )
        publish_steps = [
            step
            for step in job["steps"]
            if step.get("uses", "").startswith(PYPI_ACTION)
        ]
        self.assertEqual(len(publish_steps), 1)
        with_cfg = publish_steps[0].get("with", {})
        self.assertNotIn("password", with_cfg)
        self.assertNotIn("user", with_cfg)


if __name__ == "__main__":
    unittest.main()
