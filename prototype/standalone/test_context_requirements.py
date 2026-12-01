"""Context-backed requirements retain scope, authority, type and conflict checks."""

import copy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import authoring
import engine
from eval.comparison_data import record


class ContextRequirementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(engine.CTX, self.root / "context")
        self.patch = patch.object(engine, "CTX", str(self.root / "context"))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scope = {"organization": "requirements-test", "environment": "production"}
        self.schema = engine.read_schema()["version"]
        self.service = authoring.AuthoringService(self.root / "runs")

    def start(self, sentence, family, records=()):
        engine.save("records.json", list(records))
        classification = {
            "rule_type": family,
            "action": "IssueRefund",
            "related_action": "RequestApproval" if family == "prerequisite" else "none",
            "reason": "Fixed classification for component test",
        }
        with patch.object(
            engine,
            "classify",
            return_value=(classification, 0, {"route": "component_test"}),
        ):
            return self.service.start(sentence, self.scope)

    def condition(self, **changes):
        value = {"field": "amount", "op": ">", "value": 1573}
        value.update(changes)
        return {
            "rule_type": "single_condition",
            "action": "IssueRefund",
            "condition": value,
            "effect": "block",
        }

    def source(self, form, **changes):
        return record("approved-test", form, self.scope, self.schema, **changes)

    def test_unconditional_approval_needs_no_outside_scope_convention(self):
        result = self.start(
            "Only refund if a manager approved it within the last 6 hours. Require successful approval for the same order and bind the actual approved amount to the refund amount.",
            "prerequisite",
        )
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual(
            result["intent"]["provenance"]["unrestricted"]["source"], "not_applicable"
        )
        form = result["form"]
        self.assertEqual(
            engine.render(form, engine.read_schema())[0],
            engine.render({**form, "unrestricted": "blocked"}, engine.read_schema())[0],
        )

    def test_conditional_approval_still_needs_outside_scope_decision(self):
        result = self.start(
            "Refunds of $713 or more require successful manager approval for the same order within 6 hours; bind the actual approved amount to the refund amount.",
            "prerequisite",
        )
        self.assertIn("unrestricted", result["open"])
        self.assertIsNone(result["policy"])

    def test_referenced_ceiling_has_context_provenance_and_does_not_mutate_source(self):
        source = self.source(self.condition())
        before = copy.deepcopy(source)
        result = self.start(
            "Block refunds over the approved ceiling.", "single_condition", [source]
        )
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual(result["form"]["condition"], self.condition()["condition"])
        self.assertEqual(
            result["intent"]["provenance"]["condition"]["evidence_ids"], [source["id"]]
        )
        self.assertEqual(source, before)
        self.assertEqual(engine.load("records.json"), [source])

    def test_explicit_literal_takes_precedence_over_convention(self):
        result = self.start(
            "Block refunds over $919.",
            "single_condition",
            [self.source(self.condition())],
        )
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual(result["form"]["condition"]["value"], 919)

    def test_context_reference_without_a_stated_effect_cannot_default_to_block(self):
        source = self.source({**self.condition(), "effect": "allow_only"})
        result = self.start(
            "Apply the approved policy to refunds.", "single_condition", [source]
        )
        self.assertIn("effect", result["open"])
        self.assertIsNone(result["policy"])

    def test_count_population_must_exist_in_the_tool_schema(self):
        import contract

        form = {
            "rule_type": "limit",
            "action": "without_customer",
            "max_count": 4,
            "window": "6h",
            "per": "customer",
            "count_what": "attempts",
        }
        schema = {
            "tools": {"without_customer": {"input": {"amount": "Long"}, "output": {}}}
        }
        self.assertTrue(contract.input_issues("Limit tool calls", {}, form, schema))

    def test_mandatory_threshold_is_not_overridden_by_a_literal(self):
        result = self.start(
            "Block refunds over $919.",
            "single_condition",
            [self.source(self.condition(), kind="requirement")],
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertIsNone(result["policy"])

    def test_reference_does_not_drop_an_explicit_comparison(self):
        result = self.start(
            "Block refunds of at least the approved ceiling.",
            "single_condition",
            [self.source(self.condition())],
        )
        self.assertIn("condition", result["open"])
        self.assertIsNone(result["policy"])

    def test_count_is_filled_only_from_referenced_eligible_context(self):
        form = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 4,
            "window": "6h",
            "count_what": "attempts",
            "per": "customer",
        }
        result = self.start(
            "Limit refund attempts using the approved count, scope and time window.",
            "limit",
            [self.source(form)],
        )
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual(result["form"], form)
        missing = self.start("Limit refund attempts.", "limit", [self.source(form)])
        self.assertIn("max_count", missing["open"])

    def test_missing_conflicting_and_ineligible_thresholds_stay_open(self):
        source = self.source(self.condition())
        other = self.source(self.condition(value=1777), id="other", source_id="other")
        scenarios = [
            [],
            [source, other],
            [{**source, "organization": "other-org"}],
            [{**source, "effective_until": "2020-01-01T00:00:00Z"}],
            [{**source, "review_status": "pending"}],
            [{**source, "kind": "example"}],
        ]
        for records in scenarios:
            with self.subTest(records=records):
                result = self.start(
                    "Block refunds over the approved ceiling.",
                    "single_condition",
                    records,
                )
                self.assertIn("condition", result["open"])
                self.assertIsNone(result["policy"])

    def test_malformed_thresholds_and_counts_do_not_draft(self):
        for value in (True, -3, 2**63, "1573"):
            result = self.start(
                "Block refunds over the approved ceiling.",
                "single_condition",
                [self.source(self.condition(value=value))],
            )
            self.assertIsNone(result["policy"])
        count = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": True,
            "window": "6h",
            "count_what": "attempts",
            "per": "customer",
        }
        self.assertIsNone(
            self.start(
                "Limit refund attempts using the approved count.",
                "limit",
                [self.source(count)],
            )["policy"]
        )

    def test_mixed_or_negated_referenced_conditions_require_review(self):
        for sentence in (
            "Block refunds over the approved ceiling and under $2000.",
            "Block refunds not over the approved ceiling.",
            "Block refunds over the approved ceiling and below the published threshold.",
        ):
            result = self.start(
                sentence, "single_condition", [self.source(self.condition())]
            )
            self.assertEqual(result["status"], "needs_review")
            self.assertIsNone(result["policy"])

    def test_negated_more_than_cannot_reverse_a_referenced_condition(self):
        result = self.start(
            "Block refunds not more than the approved ceiling.",
            "single_condition",
            [self.source(self.condition())],
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertIsNone(result["policy"])

    def test_referenced_approval_applicability_cannot_be_dropped(self):
        result = self.start(
            "Refunds over the approved ceiling require successful manager approval for the same order within 6 hours; bind the actual approved amount to the refund amount.",
            "prerequisite",
            [self.source(self.condition())],
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertIsNone(result["policy"])

    def test_malformed_context_operator_leaves_the_decision_open(self):
        result = self.start(
            "Block refunds over the approved ceiling.",
            "single_condition",
            [self.source(self.condition(op=[]))],
        )
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIsNone(result["policy"])

    def test_referenced_count_cannot_ignore_comparators_or_literal_limits(self):
        form = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 4,
            "window": "6h",
            "count_what": "attempts",
            "per": "customer",
        }
        for sentence in (
            "Limit refund attempts to fewer than the approved count.",
            "Limit refund attempts to at least the approved count.",
            "Limit refund attempts to at most four and no more than the approved count.",
            "Do not limit refund attempts using the approved count.",
        ):
            result = self.start(sentence, "limit", [self.source(form)])
            self.assertIsNone(result["policy"], sentence)
        result = self.start(
            "Limit refund attempts to no more than the approved count.",
            "limit",
            [self.source(form)],
        )
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual(result["form"]["max_count"], 4)

    def test_count_context_cannot_drop_a_scope_or_unknown_count_semantics(self):
        base = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 4,
            "window": "6h",
            "count_what": "attempts",
            "per": "customer",
        }
        for change in (
            {"applies_when": {"field": "amount", "op": ">=", "value": 500}},
            {"per": "department"},
            {"count_what": "errors"},
        ):
            with self.subTest(change=change):
                result = self.start(
                    "Limit refund attempts using the approved count, scope and time window.",
                    "limit",
                    [self.source({**base, **change})],
                )
                self.assertIn("max_count", result["open"])
                self.assertIsNone(result["policy"])


if __name__ == "__main__":
    unittest.main()
