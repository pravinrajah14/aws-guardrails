"""Independent oracle, frozen-packet integrity and failure-preserving scoring."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine
import evidence
import guarded_runtime
import verifier
from eval import comparison_data as data
from eval import comparison_worker as worker
from eval import local_comparison as comparison


class LocalComparisonTests(unittest.TestCase):
    def test_fresh_variant_preserves_independent_decision_checks(self):
        original = data.dataset(engine.read_schema()["version"])
        fresh = data.dataset(engine.read_schema()["version"], variant=2)
        self.assertNotEqual(original["public"], fresh["public"])
        self.assertEqual(
            sum(c["expected_status"] == "ready" for c in fresh["private"]), 8
        )
        for expected in fresh["private"]:
            for case in expected["cases"]:
                self.assertEqual(
                    data.intended(expected["reference"], case), case["expected_allow"]
                )

    def test_decoder_requires_only_fields_of_the_selected_intent_family(self):
        ready, unresolved = worker.response_schema()["oneOf"]
        self.assertEqual(ready["properties"]["status"]["enum"], ["ready"])
        forms = ready["properties"]["form"]["oneOf"]
        for form in forms:
            self.assertEqual(set(form["required"]), set(form["properties"]))
            self.assertFalse(form["additionalProperties"])
        single = next(
            f
            for f in forms
            if f["properties"]["rule_type"]["enum"] == ["single_condition"]
        )
        self.assertNotIn("evidence_role", single["properties"])
        self.assertEqual(unresolved["properties"]["form"]["properties"], {})

    def test_call_attempt_is_persisted_before_model_io(self):
        case = data.dataset(engine.read_schema()["version"])["public"][3]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public = root / "public.json"
            public.write_text(json.dumps(case))
            out = root / "out"

            def response(*args, **kwargs):
                captured = json.loads((out / "model-calls.json").read_text())
                self.assertEqual(captured[0]["path"], "/api/chat")
                self.assertNotIn("response", captured[0])
                return {
                    "message": {
                        "content": json.dumps(
                            {
                                "status": "needs_clarification",
                                "form": {},
                                "reason": "No applicable source",
                            }
                        )
                    },
                    "prompt_eval_count": 100,
                }

            with (
                patch.object(engine, "_post", side_effect=response),
                patch.object(evidence, "select", wraps=evidence.select),
            ):
                worker.main(
                    [
                        "--workspace",
                        str(root),
                        "--public",
                        str(public),
                        "--out",
                        str(out),
                        "--arm",
                        "plain",
                    ]
                )
            captured = json.loads((out / "model-calls.json").read_text())
            self.assertIn("response", captured[0])
            self.assertEqual(
                json.loads((out / "submission.json").read_text())["chat_calls"], 1
            )

    def test_agent_exceptions_preserve_every_planned_task(self):
        tasks = json.loads(
            (comparison.ROOT / "examples/refund-approval-24h.json").read_text()
        )["agent_tasks"]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(engine, "check", return_value={"explain": "test"}),
            patch.object(
                guarded_runtime,
                "run_agent",
                side_effect=RuntimeError("model unavailable"),
            ) as agent,
        ):
            result = comparison.agent_check(
                {"status": "ready", "condition": "plain", "policy": "test"},
                tasks,
                Path(directory),
            )
            self.assertEqual(agent.call_count, 4)
            self.assertEqual(result["passed"], 0)
            self.assertEqual(result["total"], 4)
            self.assertEqual(len(list(Path(directory).glob("agent-*.json"))), 4)

    def test_expired_source_has_a_real_past_validity_interval(self):
        from datetime import datetime

        case = data.dataset(engine.read_schema()["version"])["public"][1]
        expired = next(r for r in case["records"] if r["id"] == "approval-expired")
        self.assertLess(expired["effective_from"], expired["effective_until"])
        selection = evidence.select(
            case["records"],
            case["scope"],
            engine.read_schema()["version"],
            now=datetime.fromisoformat(case["as_of"].replace("Z", "+00:00")),
        )
        excluded = next(r for r in selection["excluded"] if r["id"] == expired["id"])
        self.assertEqual(excluded["reasons"], ["expired"])

    def test_fixed_labels_agree_with_independent_specification(self):
        packet = data.dataset(engine.read_schema()["version"])
        self.assertEqual(len(packet["public"]), 12)
        self.assertEqual(
            sum(r["expected_status"] == "ready" for r in packet["private"]), 8
        )
        for expected in packet["private"]:
            for case in expected["cases"]:
                self.assertEqual(
                    data.intended(expected["reference"], case), case["expected_allow"]
                )
        self.assertTrue(all(len(c["records"]) <= 4 for c in packet["public"]))

    def test_packet_hashes_protect_hidden_answers_before_any_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "packet"
            result = comparison.prepare(path)
            self.assertTrue(result["sanity_passed"])
            comparison.validate_packet(path)
            answers = path / "private/answers.json"
            answers.write_text("[]")
            with self.assertRaisesRegex(ValueError, "Frozen input changed"):
                comparison.validate_packet(path)

    def test_model_prompts_exclude_expected_behavior_and_keep_source_metadata(self):
        packet = data.dataset(engine.read_schema()["version"])
        case = packet["public"][1]
        selected = worker.retrieve(case)
        self.assertEqual(len(selected), 3)
        _, before = worker.prompt(
            case, engine.read_schema(), engine.load("library.json")[:4], selected
        )
        packet["private"][1]["reference"]["window"] = "19h"
        _, after = worker.prompt(
            case,
            engine.read_schema(),
            engine.load("library.json")[:4],
            worker.retrieve(case),
        )
        self.assertEqual(before, after)
        self.assertNotIn("expected_allow", before)
        self.assertIn("benchmark-red", before)
        self.assertIn("2020-01-01", before)

    def test_execution_errors_never_count_as_correct_blocks(self):
        expected = data.dataset(engine.read_schema()["version"])["private"][0]
        row = {
            "condition": "plain",
            "status": "ready",
            "form": expected["reference"],
            "policy": "broken",
        }
        with patch.object(
            verifier, "replay", side_effect=RuntimeError("interpreter unavailable")
        ):
            grade = comparison.grade(row, expected)
        self.assertFalse(grade["correct_policy"])
        self.assertTrue(grade["errors"])
        self.assertEqual(grade["probes"], [])

    def test_abstention_remains_in_resolvable_policy_denominator(self):
        expected = data.dataset(engine.read_schema()["version"])["private"][0]
        result = comparison.grade(
            {"condition": "plain", "status": "needs_clarification"}, expected
        )
        self.assertTrue(result["unnecessary_clarification"])
        self.assertFalse(result["correct_policy"])

    def test_conflicting_source_is_a_separate_authoritative_record(self):
        packet = data.dataset(engine.read_schema()["version"])
        records = packet["public"][2]["records"]
        self.assertEqual([r["values"]["window"] for r in records], ["7h", "9h"])
        self.assertEqual(len({r["source_id"] for r in records}), 2)
        original = copy.deepcopy(records)
        worker.retrieve(packet["public"][2])
        self.assertEqual(records, original)


if __name__ == "__main__":
    unittest.main()
