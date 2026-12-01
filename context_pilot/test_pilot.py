"""Real verified jobs, isolation, tamper detection and distributable contents."""

import copy
import hashlib
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import pilot_server
from tools.package_pilot import build


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.pilot = pilot_server.Pilot(self.root / "jobs")
        self.addCleanup(self.pilot.executor.shutdown, wait=True)
        self.request = json.loads(
            (
                pilot_server.ROOT / "public_loop_examples/scoped-approval.request.json"
            ).read_text()
        )

    def wait(self, job):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            record = self.pilot.read(job["id"])
            if record["state"] not in ("queued", "running"):
                return record
            time.sleep(0.02)
        self.fail("Local pilot job did not finish")

    def create(self, request=None):
        return self.wait(
            self.pilot.submit("create", {"request": request or self.request})
        )

    def test_ui_jobs_release_exact_verified_policy_and_save_details(self):
        record = self.create()
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["result"]["status"], "verified")
        details = self.pilot.detail(record["id"])["details"]
        self.assertEqual(
            hashlib.sha256(details["policy"].encode()).hexdigest(),
            record["result"]["policy_sha256"],
        )
        self.assertEqual(details["requirements.json"]["form"], record["result"]["form"])
        self.assertTrue(details["attempts"])

    def test_repeated_rules_have_fresh_bundles_without_context_learning(self):
        context = pilot_server.ROOT / "context/records.json"
        before = context.read_bytes()
        first, second = self.create(), self.create()
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(
            first["result"]["policy_sha256"], second["result"]["policy_sha256"]
        )
        self.assertEqual(context.read_bytes(), before)

    def test_contradiction_cannot_be_executed_or_look_like_a_verified_job(self):
        request = copy.deepcopy(self.request)
        other = copy.deepcopy(request["sources"][0])
        other.update(id="contradicting", source_id="contradicting")
        other["values"]["window"] = "2h"
        request["sources"].append(other)
        record = self.create(request)
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["result"]["status"], "needs_clarification")
        with self.assertRaisesRegex(ValueError, "verified creation"):
            self.pilot.submit(
                "test",
                {
                    "bundle_id": record["id"],
                    "suite": "approval",
                    "scripted_only": True,
                    "guidance": True,
                },
            )

    def test_ui_testing_consumes_same_bundle_without_reauthoring(self):
        created = self.create()
        result = self.wait(
            self.pilot.submit(
                "test",
                {
                    "bundle_id": created["id"],
                    "suite": "approval",
                    "scripted_only": True,
                    "guidance": True,
                },
            )
        )
        self.assertEqual(result["result"]["status"], "component_checks_passed")
        self.assertFalse(result["result"]["passed"])
        self.assertEqual(result["result"]["agent_total"], 0)
        self.assertEqual(
            result["result"]["generated_policy_sha256"],
            created["result"]["policy_sha256"],
        )

    def test_tampering_cannot_pass_an_execution_job(self):
        created = self.create()
        (self.pilot.directory / created["id"] / "creation/policy.dw").write_text(
            "permit (principal, action, resource);"
        )
        result = self.wait(
            self.pilot.submit(
                "test",
                {
                    "bundle_id": created["id"],
                    "suite": "approval",
                    "scripted_only": True,
                    "guidance": True,
                },
            )
        )
        self.assertEqual(result["state"], "failed")
        self.assertIn("changed", result["error"])

    def test_job_paths_are_opaque_ids(self):
        with self.assertRaises(ValueError):
            self.pilot.read("../../README.md")

    def test_malformed_sentence_is_rejected_before_it_reaches_history(self):
        for value in (None, 7, [], {}, ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.pilot.submit("create", {"request": {"sentence": value}})
        self.assertEqual(self.pilot.history(), [])

    def test_download_contains_saved_run_not_unrelated_jobs(self):
        first, second = self.create(), self.create()
        archive = self.pilot.download(first["id"])
        with zipfile.ZipFile(archive) as stream:
            self.assertIn("creation/policy.dw", stream.namelist())
            self.assertTrue(all(second["id"] not in name for name in stream.namelist()))

    def test_package_excludes_experiment_answers_models_and_run_history(self):
        destination = self.root / "pilot.zip"
        result = build(destination)
        self.assertTrue(result["files"] > 20)
        with zipfile.ZipFile(destination) as archive:
            names = archive.namelist()
            self.assertIn("guardrails-pilot/static/pilot.html", names)
            self.assertTrue(
                all(
                    "evaluation-only" not in name
                    and "/eval/" not in name
                    and "/policy-runs/" not in name
                    and "/.venv/" not in name
                    for name in names
                )
            )
            manifest = json.loads(
                archive.read("guardrails-pilot/PACKAGE_MANIFEST.json")
            )
            for name, expected in manifest.items():
                self.assertEqual(
                    hashlib.sha256(
                        archive.read("guardrails-pilot/" + name)
                    ).hexdigest(),
                    expected,
                )


if __name__ == "__main__":
    unittest.main()
