"""Acceptance tests for the deterministic public authoring and repair API."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import engine
import public_loop
import public_requirements

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE / "public_loop_examples"
SCHEMA = engine.read_schema()


def example(name):
    return json.loads((EXAMPLES / name).read_text())


def candidate(form, policy=None):
    if policy is None:
        policy, reason = engine.render(form, SCHEMA)
        if not policy:
            raise AssertionError(reason)
    return {"form": copy.deepcopy(form), "policy": policy}


class PublicRequirementsTests(unittest.TestCase):
    def test_literal_amount_is_assembled_without_parser_or_classifier(self):
        item = example("amount-literal.json")
        with mock.patch.object(
            engine, "parse", side_effect=AssertionError("parser called")
        ):
            result = public_requirements.assemble(item["request"], SCHEMA)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["form"], item["form"])
        self.assertIn("condition", result["provenance"])
        self.assertTrue(result["provenance"]["condition"])
        self.assertEqual(result["checks"], [])
        self.assertEqual(result["issues"], [])

    def test_explicit_count_limit_is_assembled_from_the_public_grammar(self):
        request = {
            "sentence": "At most 3 refund attempts per customer within the last 2 hours.",
            "scope": {
                "organization": "synthetic-public-demo",
                "environment": "production",
            },
            "as_of": "2026-11-29T12:00:00Z",
            "sources": [],
        }
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(
            result["form"],
            {
                "rule_type": "limit",
                "action": "IssueRefund",
                "applies_when": None,
                "max_count": 3,
                "window": "2h",
                "count_what": "attempts",
                "per": "customer",
            },
        )

    def test_scoped_approval_is_completed_only_from_approved_evidence(self):
        item = example("scoped-approval.json")
        result = public_requirements.assemble(item["request"], SCHEMA)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["form"], item["form"])
        for field in (
            "evidence_outcome",
            "evidence_role",
            "same_item",
            "window",
            "evidence_min",
            "evidence_bindings",
            "unrestricted",
        ):
            self.assertTrue(result["provenance"].get(field), field)

    def test_conflict_foreign_expired_and_draft_evidence_cannot_settle_approval(self):
        item = example("scoped-approval.json")
        request = item["request"]
        base = request["sources"][0]
        variants = [
            copy.deepcopy(base),
            {
                **copy.deepcopy(base),
                "id": "foreign",
                "source_id": "foreign",
                "organization": "other-org",
                "values": {**base["values"], "window": "2h"},
            },
            {
                **copy.deepcopy(base),
                "id": "expired",
                "source_id": "expired",
                "effective_until": "2026-11-28T00:00:00Z",
            },
            {
                **copy.deepcopy(base),
                "id": "draft",
                "source_id": "draft",
                "review_status": "draft",
            },
        ]
        variants[0] = {
            **variants[0],
            "id": "approved-short-window",
            "source_id": "approved-short-window",
            "values": {**base["values"], "window": "1h"},
        }
        # A conflicting local approved record makes the source decision ambiguous.
        conflict = {
            **copy.deepcopy(base),
            "id": "conflicting-approved",
            "source_id": "conflicting-approved",
            "values": {**base["values"], "window": "2h"},
        }
        request["sources"] = [variants[0], conflict, *variants[1:]]
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "needs_clarification")
        self.assertTrue(result["issues"] or result["checks"])

    def test_missing_approval_requirements_remain_open(self):
        item = example("scoped-approval.json")
        request = copy.deepcopy(item["request"])
        request["sources"] = []
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIsNone(result["form"])
        self.assertTrue(result["issues"])

    def test_pronoun_cannot_be_broadened_to_another_order(self):
        request = example("scoped-approval.json")["request"]
        request["sources"][0]["values"]["same_item"] = []
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "needs_clarification")
        request["sources"][0]["kind"] = "convention"
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["form"]["same_item"], ["order_id"])

    def test_inconsistent_approved_source_version_cannot_disappear(self):
        request = example("amount-literal.json")["request"]
        base = example("scoped-approval.json")["request"]["sources"][0]
        base.update(
            applies_to={"action": "IssueRefund"}, values={"effect": "block"}, checks=[]
        )
        other = {
            **copy.deepcopy(base),
            "id": "different-copy",
            "values": {"effect": "allow_only"},
        }
        request["sources"] = [base, other]
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("inconsistent", result["issues"][0])

    def test_approved_check_requires_a_terminal_request(self):
        request = example("scoped-approval.json")["request"]
        request["sources"][0]["checks"][0]["case"]["request"]["kind"] = "response"
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "unsupported")
        self.assertIn("explicit refund request", result["issues"][0])

    def test_approved_check_rejects_unmatched_responses(self):
        request = example("scoped-approval.json")["request"]
        request["sources"][0]["checks"][0]["case"]["history"].pop(0)
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "unsupported")
        self.assertIn("preceding request", result["issues"][0])

    def test_expected_form_cannot_be_passed_as_a_public_input(self):
        item = example("amount-literal.json")
        request = {**item["request"], "reference_form": item["form"]}
        result = public_requirements.assemble(request, SCHEMA)
        self.assertEqual(result["status"], "unsupported")
        self.assertIn("Only sentence", result["issues"][0])


class PublicLoopTests(unittest.TestCase):
    def run_loop(self, request, form, *, policy=None, max_repairs=2):
        with tempfile.TemporaryDirectory() as directory:
            return public_loop.run(
                request, Path(directory) / "run", candidate(form, policy), max_repairs
            )

    def test_wrong_amount_cap_is_repaired_from_public_literal(self):
        item = example("amount-literal.json")
        wrong = copy.deepcopy(item["form"])
        wrong["condition"]["value"] = 900
        result = self.run_loop(item["request"], wrong)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["form"], item["form"])
        self.assertGreaterEqual(result.get("repairs", 0), 1)

    def test_wrong_cap_with_zero_repair_budget_cannot_pass(self):
        item = example("amount-literal.json")
        wrong = copy.deepcopy(item["form"])
        wrong["condition"]["value"] = 900
        result = self.run_loop(item["request"], wrong, max_repairs=0)
        self.assertEqual(result["status"], "repair_budget_exhausted")

    def test_unknown_candidate_fields_stop_review(self):
        item = example("amount-literal.json")
        unsupported = copy.deepcopy(item["form"])
        unsupported["unrecognized_override"] = True
        baseline_policy, reason = engine.render(item["form"], SCHEMA)
        self.assertTrue(baseline_policy, reason)
        result = self.run_loop(item["request"], unsupported, policy=baseline_policy)
        self.assertEqual(result["status"], "needs_review")

    def test_embedded_approved_checks_are_rerun_and_failure_blocks_verification(self):
        item = example("scoped-approval.json")
        request = copy.deepcopy(item["request"])
        # Preserve eligible evidence but make a planted, approved check false.
        request["sources"][0]["checks"][0]["expected_allow"] = False
        result = self.run_loop(request, item["form"])
        self.assertEqual(result["status"], "needs_clarification")

    def test_missing_requirements_leave_the_loop_open(self):
        item = example("scoped-approval.json")
        request = copy.deepcopy(item["request"])
        request["sources"] = []
        result = self.run_loop(request, item["form"])
        self.assertEqual(result["status"], "needs_clarification")

    def test_candidate_can_be_form_only(self):
        item = example("amount-literal.json")
        with tempfile.TemporaryDirectory() as directory:
            result = public_loop.run(
                item["request"], Path(directory) / "run", item["form"]
            )
        self.assertEqual(result["status"], "verified")

    def test_history_bound_cannot_hide_a_different_public_count(self):
        request = {
            **example("amount-literal.json")["request"],
            "sentence": "At most 7 refund attempts per customer within the last 2 hours.",
        }
        wrong = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 100,
            "window": "2h",
            "count_what": "attempts",
            "per": "customer",
        }
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "run"
            result = public_loop.run(request, out, candidate(wrong), max_repairs=0)
            check = json.loads((out / "attempt-0/verification.json").read_text())
            self.assertEqual(check["bounded_status"], "checks_passed_in_scope")
            self.assertEqual(check["status"], "requirements_mismatch")
            self.assertEqual(result["status"], "repair_budget_exhausted")
            self.assertFalse((out / "policy.dw").exists())
        result = self.run_loop(request, wrong)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["form"]["max_count"], 7)

    def test_failed_manifest_never_releases_a_policy(self):
        item = example("amount-literal.json")
        original = public_loop.write
        failed = False

        def fail_once(path, value):
            nonlocal failed
            if path.name == "manifest.json" and not failed:
                failed = True
                raise OSError("simulated storage failure")
            return original(path, value)

        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "run"
            with mock.patch.object(public_loop, "write", side_effect=fail_once):
                result = public_loop.run(item["request"], out, item["form"])
            self.assertEqual(result["status"], "needs_review")
            self.assertNotIn("form", result)
            self.assertNotIn("policy_sha256", result)
            self.assertFalse((out / "policy.dw").exists())
            self.assertFalse((out / ".policy.pending").exists())

    def test_successful_bundle_manifest_matches_every_artifact(self):
        item = example("amount-literal.json")
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "run"
            result = public_loop.run(item["request"], out, item["form"])
            self.assertEqual(result["status"], "verified")
            manifest = json.loads((out / "manifest.json").read_text())
            self.assertNotIn(".policy.pending", manifest)
            self.assertIn("policy.dw", manifest)
            for name, digest in manifest.items():
                self.assertEqual(
                    hashlib.sha256((out / name).read_bytes()).hexdigest(), digest, name
                )


if __name__ == "__main__":
    unittest.main()
