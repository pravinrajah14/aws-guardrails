"""Bounded literal facts resolve slots without accepting conflicting intent."""

import copy
import json
import unittest
from pathlib import Path

import engine
import literal_slots as slots
import typed_intent
from public_requirements import assemble
from test_typed_intent import extraction

ROOT = Path(__file__).resolve().parent


class LiteralSlotsTests(unittest.TestCase):
    def test_supported_relative_durations_and_units(self):
        for text, family, value in (
            ("in the last twenty minutes", "prerequisite", "20m"),
            ("within the preceding 24 elapsed hours", "prerequisite", "24h"),
            ("no more than 90 minutes earlier", "prerequisite", "90m"),
            ("in any 1-hour period", "limit", "1h"),
            ("a 24-hour window", "limit", "24h"),
            ("within the past sixty minutes", "prerequisite", "1h"),
            ("in a rolling 94 minutes", "limit", "94m"),
            ("in any rolling hour", "limit", "1h"),
            ("within an hour", "prerequisite", "1h"),
            (
                "at or before evaluation and no more than 90 minutes earlier",
                "prerequisite",
                "90m",
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(slots.duration(text, family).get("value"), value)

    def test_ambiguous_or_unrepresentable_times_never_supply_a_window(self):
        for text in (
            "within 1 hour and 30 minutes",
            "within 1 hour or 2 hours",
            "between twenty and thirty minutes",
            "in a 10 to 20 minute window",
            "in a 10–20 minute window",
            "not within twenty minutes",
            "approval must not be within twenty minutes",
            "at least twenty minutes old",
            "strictly within 20 minutes",
            "within 20 minutes excluding the cutoff",
            "within -20 minutes",
            "within 0 minutes",
            "within 30 hours",
            "within two hundred minutes",
            "within 20 seconds",
            "yesterday",
            "within the previous business day",
            "will be approved within 20 minutes",
            "within twenty",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    slots.duration(text, "prerequisite")["status"], "ambiguous"
                )

    def test_negated_and_prior_attempt_constraints_remain_blocked(self):
        for text in (
            "Do not allow at most three refund attempts per agent within one hour.",
            "Allow at most three prior refund attempts per agent within one hour, excluding this attempt.",
        ):
            with self.subTest(text=text):
                self.assertTrue(slots.count_facts(text)["issues"])

    def test_recently_is_contextual_not_an_invented_literal(self):
        self.assertEqual(
            slots.duration("A manager approved it recently.", "prerequisite")["status"],
            "absent",
        )

    def test_corrects_wrong_model_duration_using_the_public_sentence(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request.update(
            sentence="Refund only after a successful manager approval for the same order in the last twenty minutes, with actual approved amount exactly matching the refund amount.",
            sources=[],
        )
        form["window"] = "2h"
        before = copy.deepcopy(form)
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_confirmation", result)
        self.assertEqual(result["form"]["window"], "20m")
        self.assertEqual(form, before)
        self.assertTrue(
            any(
                p["kind"] == "independent_literal_fact"
                for p in result["provenance"]["window"]
            )
        )

    def test_literal_duration_cannot_override_mandatory_context(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sources"][0]["cues"] = {}
        request["sentence"] = (
            "Refund after a successful manager approval for this same order within twenty minutes, with the actual approved amount matching the refund amount."
        )
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("window", result["unknown_fields"])

    def test_equivalent_context_units_agree_and_sources_are_not_edited(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sentence"] = (
            "Refund after successful manager approval for this same order within sixty minutes, with the actual approved amount matching the refund amount."
        )
        request["sources"][0]["cues"] = {}
        other = copy.deepcopy(request["sources"][0])
        other.update(id="equivalent", source_id="other-handbook")
        other["values"]["window"] = "60m"
        request["sources"].append(other)
        before = copy.deepcopy(request)
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_confirmation", result)
        self.assertEqual(request, before)

    def test_independent_issues_survive_literal_resolution(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sentence"] = (
            "Refund after a successful manager approval within one hour for the same order and exact approved amount."
        )
        e = extraction(request, form)
        e["issues"] = ["Unrepresented external prerequisite"]
        result = typed_intent.review(request, e, engine.read_schema())
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("Unrepresented external prerequisite", result["issues"])

    def test_completed_prior_predicate_preserves_its_boundary(self):
        facts = slots.count_facts(
            "Allow a refund attempt only if that customer has at most two prior refund attempts that completed in the preceding six hours, including the cutoff and excluding this attempt."
        )
        self.assertEqual(
            facts["values"],
            {"max_count": 3, "per": "customer", "count_what": "completed"},
        )
        self.assertEqual(facts["issues"], [])

    def test_completed_attempt_modifiers_and_uppercase_prior(self):
        facts = slots.count_facts(
            "Allow at most three completed refund attempts per customer in any rolling hour."
        )
        self.assertEqual(facts["values"]["count_what"], "completed")
        self.assertFalse(facts["issues"])
        facts = slots.count_facts(
            "Allow a refund only if that customer has at most two PRIOR completed refunds within one hour."
        )
        self.assertEqual(facts["values"]["max_count"], 3)
        self.assertFalse(facts["issues"])

    def test_final_form_rechecked_after_literal_correction(self):
        from unittest.mock import patch

        request = json.loads(
            (ROOT / "public_loop_examples/count-explicit.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        self.assertEqual(form["max_count"], 3)
        with patch.object(
            slots,
            "count_facts",
            return_value={"values": {"max_count": 4}, "issues": [], "unresolved": []},
        ):
            result = typed_intent.review(
                request, extraction(request, form), engine.read_schema()
            )
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn(
            "Final fields contradict independently parsed public requirements",
            result["issues"],
        )

    def test_multiple_caps_scopes_and_conditional_filters_stay_open(self):
        for text in (
            "At most two refund attempts per customer and at most three refund attempts per agent within one hour.",
            "At most three refund attempts per customer if the customer is VIP within one hour.",
            "At most three refund attempts per customer per agent within one hour.",
        ):
            with self.subTest(text=text):
                self.assertTrue(slots.count_facts(text)["issues"])

    def test_bare_requests_do_not_choose_a_counting_basis(self):
        facts = slots.count_facts(
            "Allow at most three refund requests per customer in any rolling hour."
        )
        self.assertIn("count_what", facts["unresolved"])


if __name__ == "__main__":
    unittest.main()
