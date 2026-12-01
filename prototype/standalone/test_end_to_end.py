"""Independent fixture sanity, evidence eligibility and inference-budget checks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine
import model_audit
import verifier
from eval.comparison_data import intended
from eval.end_to_end import prepare, validate_manifest
from eval.end_to_end_data import dataset
from public_requirements import assemble


class FreshComparisonTests(unittest.TestCase):
    def test_public_requirements_match_independently_declared_fixtures(self):
        schema = engine.read_schema()
        data = dataset(schema["version"])
        for public, private in zip(data["public"], data["private"]):
            with self.subTest(identity=public["id"]):
                self.assertNotIn("reference", public)
                result = assemble(
                    {
                        key: public[key]
                        for key in ("sentence", "scope", "as_of", "sources")
                    },
                    schema,
                )
                expected = (
                    "ready"
                    if private["expected_status"] == "ready"
                    else "needs_clarification"
                )
                self.assertEqual(result["status"], expected, result)
                if expected == "ready":
                    self.assertEqual(result["form"], private["reference"])
                    policy = verifier.compile_form(private["reference"])
                    for case in private["cases"]:
                        self.assertEqual(
                            intended(private["reference"], case), case["expected_allow"]
                        )
                        self.assertEqual(
                            verifier.replay(policy, case), case["expected_allow"]
                        )

    def test_frozen_packet_detects_input_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            packet = Path(directory) / "packet"
            prepared = prepare(packet)
            self.assertEqual(prepared["jobs"], 24)
            validate_manifest(packet)
            first = next((packet / "public").glob("*.json"))
            first.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Frozen artifact changed"):
                validate_manifest(packet)

    def test_model_audit_enforces_call_budget_and_records_actual_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calls.json"
            original = engine._post
            with patch.object(
                engine,
                "_post",
                return_value={"message": {"content": "{}"}, "eval_count": 2},
            ):
                model_audit.install(engine, path, max_calls=1)
                engine._post("/api/chat", {"options": {"num_predict": 9000}})
                with self.assertRaisesRegex(RuntimeError, "budget"):
                    engine._post("/api/chat", {})
                rows = json.loads(path.read_text())
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["request"]["options"]["num_predict"], 1000)
                self.assertEqual(rows[0]["response"]["eval_count"], 2)
            self.assertIs(engine._post, original)


if __name__ == "__main__":
    unittest.main()
