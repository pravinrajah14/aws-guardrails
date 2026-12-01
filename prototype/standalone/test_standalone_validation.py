"""Failures in the local validation launcher remain visible and fail closed."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eval import standalone_validation as runner


class ValidationLauncherTests(unittest.TestCase):
    def test_nonzero_exit_preserves_stdout_and_stderr(self):
        result = subprocess.CompletedProcess(
            ["test"], 1, "partial trace", "validation failed"
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(runner.subprocess, "run", return_value=result),
        ):
            path = Path(directory)
            row, stdout = runner.phase("failed-check", ["test"], path)
            self.assertFalse(row["passed"])
            self.assertEqual(stdout, "partial trace")
            self.assertEqual(
                (path / "failed-check.stderr.txt").read_text(), "validation failed"
            )

    def test_timeout_keeps_partial_diagnostics_and_never_passes(self):
        error = subprocess.TimeoutExpired(
            ["test"], 1, output=b"last tool call", stderr=b"solver pending"
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(runner.subprocess, "run", side_effect=error),
        ):
            path = Path(directory)
            row, stdout = runner.phase("timeout", ["test"], path, timeout=1)
            self.assertFalse(row["passed"])
            self.assertEqual(stdout, "last tool call")
            self.assertIn("solver pending", (path / "timeout.stderr.txt").read_text())

    def test_missing_program_is_an_explicit_failure(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(
                runner.subprocess, "run", side_effect=FileNotFoundError("missing")
            ),
        ):
            row, _ = runner.phase("missing", ["test"], Path(directory))
            self.assertFalse(row["passed"])

    def test_remote_model_host_is_rejected_before_any_phase(self):
        with (
            patch.dict(runner.os.environ, {"OLLAMA_HOST": "https://example.com"}),
            patch.object(runner, "phase") as phase,
        ):
            with self.assertRaises(SystemExit):
                runner.main(["--with-model"])
            phase.assert_not_called()

    def test_child_assertions_are_enabled_and_component_checks_stay_local(self):
        result = subprocess.CompletedProcess(["test"], 0, "", "")
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                runner.os.environ,
                {"PYTHONOPTIMIZE": "1", "OLLAMA_HOST": "https://example.com"},
            ),
            patch.object(runner.subprocess, "run", return_value=result) as run,
        ):
            runner.phase("core", ["test"], Path(directory))
            self.assertEqual(run.call_args.kwargs["env"]["PYTHONOPTIMIZE"], "0")
            self.assertEqual(
                run.call_args.kwargs["env"]["OLLAMA_HOST"], "http://localhost:11434"
            )

    def test_missing_or_grammar_only_model_evidence_cannot_pass(self):
        metrics = {
            "evidence_cases": 8,
            "new_evidence_checks_passed": 8,
            "behavioral_probes": 11,
            "behavioral_probes_passed": 11,
            "latency": {"solver_question": {"n": 10}},
        }
        self.assertTrue(runner.evidence_checks(metrics, False)["passed"])
        self.assertFalse(runner.evidence_checks(metrics, True)["passed"])
        metrics["model_smoke_tests"] = [
            {
                "model_called": False,
                "status": "draft_ready",
                "form_matches": True,
                "probes": 11,
                "probes_passed": 11,
            }
        ]
        self.assertFalse(runner.evidence_checks(metrics, True)["passed"])
        metrics["model_smoke_tests"][0]["model_called"] = True
        self.assertTrue(runner.evidence_checks(metrics, True)["passed"])
        metrics["behavioral_probes_passed"] = 10
        self.assertFalse(runner.evidence_checks(metrics, True)["passed"])

    def test_removed_snapshot_source_is_reported_as_a_change(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(runner, "ROOT", Path(directory)),
        ):
            self.assertEqual(
                runner.source_changes({"deleted.py": "abc"}), ["deleted.py"]
            )


if __name__ == "__main__":
    unittest.main()
