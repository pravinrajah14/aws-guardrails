"""Interpretation consent, grounded fields, immutable release and runtime authority."""

import copy
import hashlib
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import bundle_runtime
import engine
import pilot_server
import public_loop
import typed_intent
from public_requirements import assemble

ROOT = Path(__file__).resolve().parent


def extraction(request, form):
    return {
        "status": "proposed",
        "form": copy.deepcopy(form),
        "citations": [
            {
                "field": key,
                "kind": "sentence",
                "quote": request["sentence"],
                "source_id": "",
            }
            for key in form
            if key not in ("rule_type", "action")
        ],
        "unknown_fields": [],
        "issues": [],
    }


class TypedIntentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.request = json.loads(
            (ROOT / "public_loop_examples/amount-literal.request.json").read_text()
        )
        self.form = assemble(self.request, engine.read_schema())["form"]
        self.request["sentence"] = (
            "Please reject a refund whenever its amount goes above 1375 units."
        )
        self.extracted = extraction(self.request, self.form)

    def proposal(self, name="proposal"):
        directory = self.root / name
        proposal = typed_intent.propose(self.request, directory, self.extracted)
        self.assertEqual(proposal["review"]["status"], "needs_confirmation", proposal)
        return directory, proposal

    def test_new_wording_stops_at_review_and_cannot_be_executed(self):
        directory, proposal = self.proposal()
        self.assertFalse((directory / "policy.dw").exists())
        self.assertTrue((directory / "candidate.dw").exists())
        self.assertEqual(
            typed_intent.validate_proposal(self.request, proposal)["form"], self.form
        )
        with self.assertRaises((ValueError, FileNotFoundError)):
            bundle_runtime.load_bundle(directory)

    def test_confirmation_releases_a_distinct_loadable_bundle(self):
        directory, proposal = self.proposal()
        output = self.root / "released"
        result = typed_intent.confirm(directory, output, proposal["proposal_sha256"])
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual(result["authority_mode"], "author_confirmed_interpretation")
        self.assertEqual(
            result["steps"][0]["verification_status"],
            "confirmed_interpretation_checked",
        )
        self.assertIn("does not prove", result["assurance"])
        bundle_runtime.load_bundle(output)
        self.assertFalse((directory / "policy.dw").exists())
        suite = json.loads((ROOT / "examples/refund-amount.json").read_text())
        suite["agent_tasks"] = []
        tested = bundle_runtime.test_bundle(
            output, suite, self.root / "tested", scripted_only=True
        )
        self.assertEqual(tested["status"], "component_checks_passed", tested)

    def test_confirmed_bundle_retains_every_mandatory_source_check(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        directory = self.root / "approval-proposal"
        proposal = typed_intent.propose(request, directory, extraction(request, form))
        self.assertEqual(proposal["review"]["status"], "needs_confirmation", proposal)
        output = self.root / "approved-with-checks"
        self.assertEqual(
            typed_intent.confirm(directory, output, proposal["proposal_sha256"])[
                "status"
            ],
            "verified",
        )
        self.assertEqual(len(json.loads((output / "checks.json").read_text())), 2)
        (output / "checks.json").write_text("[]")
        manifest = json.loads((output / "manifest.json").read_text())
        manifest["checks.json"] = hashlib.sha256(b"[]").hexdigest()
        (output / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Retained checks differ"):
            bundle_runtime.load_bundle(output)

    def test_request_source_schema_implementation_and_summary_changes_reject(self):
        _, proposal = self.proposal()
        for field in (
            "request_sha256",
            "sources_sha256",
            "schema_version",
            "implementation",
        ):
            tampered = copy.deepcopy(proposal)
            tampered[field] = {} if field == "implementation" else "changed"
            tampered["proposal_sha256"] = typed_intent.digest(
                {k: v for k, v in tampered.items() if k != "proposal_sha256"}
            )
            with self.subTest(field=field), self.assertRaises(ValueError):
                typed_intent.validate_proposal(self.request, tampered)
        changed = copy.deepcopy(proposal)
        changed["review"]["summary"] = "Allow everything"
        changed["proposal_sha256"] = typed_intent.digest(
            {k: v for k, v in changed.items() if k != "proposal_sha256"}
        )
        with self.assertRaises(ValueError):
            typed_intent.validate_proposal(self.request, changed)

    def test_receipt_fields_are_rechecked_even_after_rehashing_manifest(self):
        for field, value in (
            ("accepted", 1),
            ("form_sha256", "wrong"),
            ("summary_sha256", "wrong"),
            ("confirmed_at", "2026-01-01"),
        ):
            directory, proposal = self.proposal("proposal-" + field)
            output = self.root / ("release-" + field)
            self.assertEqual(
                typed_intent.confirm(directory, output, proposal["proposal_sha256"])[
                    "status"
                ],
                "verified",
            )
            receipt_path = output / "confirmation.json"
            receipt = json.loads(receipt_path.read_text())
            receipt[field] = value
            receipt_path.write_text(json.dumps(receipt))
            manifest_path = output / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["confirmation.json"] = hashlib.sha256(
                receipt_path.read_bytes()
            ).hexdigest()
            manifest_path.write_text(json.dumps(manifest))
            with self.subTest(field=field), self.assertRaises(ValueError):
                bundle_runtime.load_bundle(output)

    def test_wrong_fingerprint_and_duplicate_confirmation_do_not_release(self):
        directory, proposal = self.proposal()
        with self.assertRaises(ValueError):
            typed_intent.confirm(directory, self.root / "wrong", "wrong")
        self.assertFalse((directory / "confirmation-claim.json").exists())

        def confirm(index):
            try:
                return typed_intent.confirm(
                    directory,
                    self.root / f"parallel-{index}",
                    proposal["proposal_sha256"],
                )["status"]
            except FileExistsError:
                return "already_claimed"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(
                list(pool.map(confirm, (1, 2))), ["verified", "already_claimed"]
            )

    def test_missing_and_invented_values_stay_unresolved(self):
        absent = copy.deepcopy(self.extracted)
        absent["citations"] = []
        self.assertEqual(
            typed_intent.review(
                {**self.request, "sentence": "Please reject overly large refunds."},
                absent,
                engine.read_schema(),
            )["status"],
            "needs_clarification",
        )
        absent["citations"] = self.extracted["citations"]
        absent["form"]["condition"]["value"] = 999
        self.assertIn(
            "condition",
            typed_intent.review(self.request, absent, engine.read_schema())[
                "unknown_fields"
            ],
        )

    def test_model_cannot_confirm_or_hide_unrepresented_fields(self):
        for change in ({"accepted": True}, {"unknown_fields": "condition"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                typed_intent.review(
                    self.request, {**self.extracted, **change}, engine.read_schema()
                )
        changed = copy.deepcopy(self.extracted)
        changed["form"]["exception"] = "unless VIP"
        self.assertEqual(
            typed_intent.review(self.request, changed, engine.read_schema())["status"],
            "needs_review",
        )

    def test_contradictory_and_malformed_mandatory_context_stays_blocked(self):
        base = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(base, engine.read_schema())["form"]
        base["sources"][0].update(kind="requirement", cues={})
        base["sentence"] = (
            "Refund only after a manager approved this order, with the exact same approved amount, within 2 hours."
        )
        form["window"] = "2h"
        checked = typed_intent.review(
            base, extraction(base, form), engine.read_schema()
        )
        self.assertNotEqual(checked["status"], "needs_confirmation")
        base["sources"][0]["approved_by"] = ""
        self.assertNotEqual(
            typed_intent.review(base, extraction(base, form), engine.read_schema())[
                "status"
            ],
            "needs_confirmation",
        )

    def test_unrelated_quotes_cannot_supply_missing_business_decisions(self):
        request = {**self.request, "sentence": "Please restrict refunds."}
        form = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 3,
            "count_what": "attempts",
            "per": "customer",
            "window": "1h",
        }
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("count_what", result["unknown_fields"])
        self.assertFalse(
            typed_intent.quote_support("evidence_outcome", "outcome", "refunds")
        )
        self.assertFalse(
            typed_intent.quote_support("applies_when", {"value": 50}, "refunds")
        )

    def test_conflicting_matching_cues_block_even_with_sentence_citation(self):
        base = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        template = base["sources"][0]
        request = {
            **self.request,
            "sentence": "Allow at most three refund attempts per customer within one hour, recently and promptly.",
            "sources": [],
        }
        for index, cue in enumerate(("recently", "promptly"), 1):
            source = copy.deepcopy(template)
            source.update(
                id="cue-" + cue,
                source_id="cue-" + cue,
                kind="convention",
                applies_to={"rule_type": "limit", "action": "IssueRefund"},
                values={"window": str(index) + "h"},
                cues={"window": cue},
                checks=[],
            )
            request["sources"].append(source)
        form = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": 3,
            "count_what": "attempts",
            "per": "customer",
            "window": "1h",
        }
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_clarification", result)
        self.assertIn("window", result["unknown_fields"])

    def test_existing_output_does_not_consume_confirmation(self):
        directory, proposal = self.proposal()
        output = self.root / "already-there"
        output.mkdir()
        with self.assertRaises(FileExistsError):
            typed_intent.confirm(directory, output, proposal["proposal_sha256"])
        self.assertFalse((directory / "confirmation-claim.json").exists())
        self.assertEqual(
            typed_intent.confirm(
                directory, self.root / "new-output", proposal["proposal_sha256"]
            )["status"],
            "verified",
        )

    def test_context_can_resolve_model_unknown_even_with_matching_sentence_span(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sentence"] = (
            "Require a successful manager approval for this same order within one hour, with the exact approved amount matching the refund amount."
        )
        request["sources"][0]["cues"] = {}
        extracted = extraction(request, form)
        extracted["unknown_fields"] = [
            "window",
            "evidence_role",
            "evidence_outcome",
            "evidence_bindings",
        ]
        result = typed_intent.review(request, extracted, engine.read_schema())
        self.assertEqual(result["status"], "needs_confirmation", result)
        self.assertEqual(
            set(result["context_resolutions"]), set(extracted["unknown_fields"])
        )
        for field in extracted["unknown_fields"]:
            self.assertTrue(
                any(
                    p["kind"] == "approved_source"
                    and p["id"] == request["sources"][0]["id"]
                    for p in result["provenance"][field]
                )
            )
        self.assertEqual(extracted["form"], form)

    def test_literal_quotes_alone_do_not_clear_model_uncertainty(self):
        uncertain = copy.deepcopy(self.extracted)
        uncertain["unknown_fields"] = ["condition"]
        result = typed_intent.review(self.request, uncertain, engine.read_schema())
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("condition", result["unknown_fields"])

    def test_conflicting_context_cannot_clear_a_quoted_unknown(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sentence"] = (
            "Require a successful manager approval for this same order within two hours, with the exact approved amount matching the refund amount."
        )
        request["sources"][0]["cues"] = {}
        form["window"] = "2h"
        extracted = extraction(request, form)
        extracted["unknown_fields"] = ["window"]
        result = typed_intent.review(request, extracted, engine.read_schema())
        self.assertEqual(result["status"], "needs_clarification", result)
        self.assertIn("window", result["unknown_fields"])

    def test_context_resolution_does_not_erase_an_independent_model_issue(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        for status in ("proposed", "needs_clarification"):
            extracted = extraction(request, form)
            extracted.update(
                status=status,
                unknown_fields=["window"],
                issues=[
                    "A second independent approval is required but cannot be represented."
                ],
            )
            result = typed_intent.review(request, extracted, engine.read_schema())
            self.assertEqual(result["status"], "needs_clarification", result)
            self.assertEqual(result["unknown_fields"], [])
            self.assertIn("second independent approval", result["issues"][0])

    def test_silently_replacing_a_stated_role_is_blocked(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        request["sources"][0]["cues"] = {}
        request["sentence"] = (
            "Refund after a support employee approved this same order within one hour, with its actual approved amount equal to the refund amount."
        )
        result = typed_intent.review(
            request, extraction(request, form), engine.read_schema()
        )
        self.assertEqual(result["status"], "needs_clarification", result)
        self.assertIn("evidence_role", result["unknown_fields"])

    def test_multiple_approvals_cannot_be_silently_reduced_to_one(self):
        request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        form = assemble(request, engine.read_schema())["form"]
        for text in (
            "Refund after manager approval and another independent approval.",
            "Refund after two successful manager approvals.",
            "Refund after a manager must approve and a director must approve.",
            "Refund after manager approval and a second independent sign-off.",
        ):
            proposed = {**request, "sentence": text}
            result = typed_intent.review(
                proposed, extraction(proposed, form), engine.read_schema()
            )
            self.assertEqual(result["status"], "unsupported", (text, result))

    def test_approval_window_number_does_not_look_like_approval_multiplicity(self):
        facts = typed_intent.approval_constraints(
            "Refund after a successful manager approval of this same order within two hours, with the actual approved amount equal to the refund amount."
        )
        self.assertEqual(facts["issues"], [])
        self.assertEqual(facts["roles"], ["manager"])

    def test_focused_router_is_a_drafting_hint_not_authority(self):
        self.assertTrue(
            typed_intent.approval_prompt("Require manager approval before a refund.")
        )
        self.assertFalse(typed_intent.approval_prompt("Block refunds over $500."))
        self.assertFalse(typed_intent.approval_prompt("Deploy only after approval."))
        self.assertFalse(
            typed_intent.approval_prompt(
                "No approval is required; block refunds over $500."
            )
        )
        schema = typed_intent.response_schema(("prerequisite",))
        forms = [variant["properties"]["form"] for variant in schema["oneOf"]]
        self.assertEqual(len(forms), 2)
        self.assertEqual(forms[0]["properties"]["rule_type"]["enum"], ["prerequisite"])
        self.assertEqual(forms[1]["properties"], {})

    def test_fractional_quantities_are_not_silently_rounded(self):
        request = {**self.request, "sentence": "Block refunds above 1375.25 units."}
        self.assertEqual(
            typed_intent.review(request, self.extracted, engine.read_schema())[
                "status"
            ],
            "unsupported",
        )

    def test_only_grammar_miss_enters_proposal_fallback(self):
        _directory, proposal = self.proposal()
        with patch.object(typed_intent, "propose", return_value=proposal) as proposer:
            result = public_loop.run(self.request, self.root / "fallback")
            self.assertEqual(result["status"], "needs_confirmation")
            self.assertFalse((self.root / "fallback/policy.dw").exists())
            self.assertEqual(proposer.call_count, 1)
        bad = {**self.request, "reference_form": self.form}
        with patch.object(
            typed_intent, "propose", side_effect=AssertionError("must not run")
        ):
            result = public_loop.run(bad, self.root / "invalid")
        self.assertEqual(result["status"], "needs_review")

    def test_ui_requires_explicit_saved_proposal_consent(self):
        pilot = pilot_server.Pilot(self.root / "jobs")
        self.addCleanup(pilot.executor.shutdown, wait=True)
        real_propose = typed_intent.propose

        def proposed(request, out):
            return real_propose(request, out, self.extracted)

        def wait(job):
            for _ in range(400):
                result = pilot.read(job["id"])
                if result["state"] not in ("queued", "running"):
                    return result
                time.sleep(0.02)
            self.fail("job did not finish")

        with patch.object(typed_intent, "propose", side_effect=proposed):
            created = wait(pilot.submit("create", {"request": self.request}))
        self.assertEqual(created["result"]["status"], "needs_confirmation", created)
        consent = {
            "proposal_id": created["id"],
            "proposal_sha256": created["result"]["proposal"]["proposal_sha256"],
            "accepted": True,
        }
        for body in (
            {**consent, "accepted": False},
            {**consent, "accepted": 1},
            {**consent, "form": self.form},
            {**consent, "proposal_sha256": "wrong"},
        ):
            with self.assertRaises(ValueError):
                pilot.submit("confirm", body)
        confirmed = wait(pilot.submit("confirm", consent))
        self.assertEqual(confirmed["result"]["status"], "verified", confirmed)
        with self.assertRaises(ValueError):
            pilot.submit("confirm", consent)
        self.assertTrue(
            pilot.detail(confirmed["id"])["details"]["confirmation.json"]["accepted"]
        )


if __name__ == "__main__":
    unittest.main()
