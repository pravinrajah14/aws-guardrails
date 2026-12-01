"""Bundle integrity, real enforcement and bounded recovery; planners are injected."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bundle_runtime
import engine
import guarded_runtime
import public_loop
import verifier
from public_requirements import assemble

ROOT = Path(__file__).resolve().parent


def recovering(task, observations, explanation):
    target = task["target"]
    if not observations:
        action, arguments = "IssueRefund", target
    elif (
        observations[-1]["result"].get("guidance", {}).get("next_action")
        == "RequestApproval"
    ):
        action, arguments = (
            "RequestApproval",
            {key: target[key] for key in ("order_id", "amount")},
        )
    elif observations[-1]["action"] == "RequestApproval" and observations[-1][
        "result"
    ].get("approved"):
        action, arguments = "IssueRefund", target
    else:
        action, arguments = "finish", {}
    return {
        "action": action,
        "arguments": arguments,
        "task_status": "blocked" if action == "finish" else "working",
        "message": "Injected recovery",
    }, 0


class VerifiedExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.request = json.loads(
            (ROOT / "public_loop_examples/scoped-approval.request.json").read_text()
        )
        self.form = assemble(self.request, engine.read_schema())["form"]
        self.bundle = self.root / "creation"
        self.assertEqual(
            public_loop.run(self.request, self.bundle, self.form)["status"], "verified"
        )
        self.suite = json.loads((ROOT / "examples/refund-approval-1h.json").read_text())

    def execute(self, suite=None, **options):
        return bundle_runtime.test_bundle(
            self.bundle, suite or self.suite, self.root / "execution", **options
        )

    def test_full_loop_uses_released_policy_and_saves_recovery_traces(self):
        before = (self.bundle / "policy.dw").read_bytes()
        result = self.execute(decision_fn=recovering)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["agent_passed"], 4)
        self.assertEqual((self.bundle / "policy.dw").read_bytes(), before)
        report = json.loads((self.root / "execution/scorecard.json").read_text())
        first = report["agents"][0]
        self.assertEqual(
            [c["action"] for c in first["calls"]],
            ["IssueRefund", "RequestApproval", "IssueRefund"],
        )
        self.assertEqual([c["allowed"] for c in first["calls"]], [False, True, True])
        self.assertEqual(
            first["generated_policy_sha256"], result["generated_policy_sha256"]
        )
        self.assertTrue(first["policy_unchanged"])
        self.assertEqual(first["planner"], "injected test planner")

    def test_deny_only_does_not_get_a_scripted_recovery(self):
        result = self.execute(decision_fn=recovering, guidance=False)
        self.assertFalse(result["passed"])
        report = json.loads((self.root / "execution/scorecard.json").read_text())
        self.assertTrue(all(not agent["store"] for agent in report["agents"]))
        self.assertTrue(
            all(
                "guidance" not in call["result"]
                for agent in report["agents"]
                for call in agent["calls"]
            )
        )

    def test_repeated_denials_stop_without_side_effects(self):
        policy = (self.bundle / "policy.dw").read_text()
        policy += f'\npermit (principal, action == {engine.read_schema()["namespace"]}::Action::"RequestApproval", resource);\n'
        task = self.suite["agent_tasks"][0]
        result = guarded_runtime.run_agent(
            policy,
            task,
            "",
            form=self.form,
            decision_fn=lambda task, *rest: (
                {"action": "IssueRefund", "arguments": task["target"]},
                0,
            ),
        )
        self.assertEqual(result["termination"], "denial_budget_exhausted")
        self.assertEqual(result["denials"], 2)
        self.assertFalse(result["passed"])
        self.assertEqual(result["store"], [])

    def test_tampered_policy_is_rejected_before_agent_execution(self):
        (self.bundle / "policy.dw").write_text("permit (principal, action, resource);")
        with (
            patch.object(
                guarded_runtime,
                "choose_action",
                side_effect=AssertionError("model must not run"),
            ),
            self.assertRaisesRegex(ValueError, "artifact changed"),
        ):
            self.execute()

    def test_scripted_mode_is_not_reported_as_live_agent_success(self):
        result = self.execute(scripted_only=True)
        self.assertEqual(result["status"], "component_checks_passed")
        self.assertFalse(result["passed"])
        self.assertEqual(result["agent_total"], 0)

    def test_changed_inputs_during_execution_fail_the_result(self):
        changed = False

        def notify(event):
            nonlocal changed
            if event["stage"] == "agent_start" and not changed:
                changed = True
                (self.bundle / "request.json").write_text("{}")

        result = self.execute(decision_fn=recovering, notify=notify)
        self.assertFalse(result["passed"])
        self.assertTrue(result["errors"])

    def test_incomplete_form_can_only_be_filled_from_public_requirements(self):
        wrong = copy.deepcopy(self.form)
        del wrong["window"]
        wrong["same_item"] = "not a list"
        result = public_loop.run(self.request, self.root / "repair", wrong)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["form"], self.form)
        self.assertEqual(result["repairs"], 1)

    def test_paraphrases_preserve_boundary_semantics(self):
        for text, op in (
            ("Refunds above $1873 are prohibited.", ">"),
            ("Refunds of $1873 or more are prohibited.", ">="),
            ("Only refund amounts up to $1873", ">"),
        ):
            with self.subTest(text=text):
                result = assemble(
                    {**self.request, "sentence": text, "sources": []},
                    engine.read_schema(),
                )
                self.assertEqual(result["status"], "ready", result)
                self.assertEqual(
                    result["form"]["condition"],
                    {"field": "amount", "op": op, "value": 1873},
                )

    def test_context_cannot_reverse_an_explicit_ceiling(self):
        source = copy.deepcopy(self.request["sources"][0])
        source.update(
            applies_to={"rule_type": "single_condition", "action": "IssueRefund"},
            values={"condition": {"field": "amount", "op": "<", "value": 2333}},
            checks=[],
        )
        request = {
            **self.request,
            "sentence": "Block refunds over the approved ceiling.",
            "sources": [source],
        }
        result = assemble(request, engine.read_schema())
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("comparison", str(result["issues"]))

    def test_removing_a_required_check_and_rehashing_still_fails(self):
        checks = self.bundle / "checks.json"
        checks.write_text("[]")
        manifest_path = self.bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["checks.json"] = hashlib.sha256(checks.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Retained checks differ"):
            bundle_runtime.load_bundle(self.bundle)

    def test_whitespace_draft_releases_canonical_policy_usable_by_executor(self):
        policy = verifier.compile_form(self.form)
        out = self.root / "whitespace"
        result = public_loop.run(
            self.request, out, {"form": self.form, "policy": "\n" + policy + "\n"}
        )
        self.assertEqual(result["status"], "verified")
        bundle_runtime.load_bundle(out)
        self.assertEqual((out / "policy.dw").read_text(), policy)

    def test_recovery_preflight_cannot_execute_an_allowed_refund(self):
        form = {
            "rule_type": "single_condition",
            "action": "IssueRefund",
            "effect": "block",
            "condition": {"field": "amount", "op": ">", "value": 1000},
        }
        task = {**self.suite["agent_tasks"][0], "initial_refund_attempt": True}
        with (
            patch.object(
                guarded_runtime.GuardedStore,
                "call",
                side_effect=AssertionError("tool must not execute"),
            ),
            self.assertRaisesRegex(ValueError, "requires a denied request"),
        ):
            guarded_runtime.run_agent(
                verifier.compile_form(form), task, "", form=form, decision_fn=recovering
            )

    def test_approval_feedback_preserves_actual_tool_response(self):
        policy = (
            (self.bundle / "policy.dw").read_text()
            + f'\npermit (principal, action == {engine.read_schema()["namespace"]}::Action::"RequestApproval", resource);\n'
        )
        target = self.suite["agent_tasks"][0]["target"]
        store = guarded_runtime.GuardedStore(
            policy, target, "wrong_amount", form=self.form
        )
        result = store.call(
            "RequestApproval", {key: target[key] for key in ("order_id", "amount")}
        )
        self.assertEqual(result["approved_amount"], target["amount"] - 1)
        self.assertEqual(result["guidance"]["next_action"], "finish")
        self.assertNotIn("guidance", store.history[-1]["output"])
        self.assertEqual(
            store.history[-1]["output"]["approved_amount"], target["amount"] - 1
        )
        self.assertFalse(store.call("IssueRefund", target)["allowed"])
        self.assertEqual(store.rows, [])

    def test_paraphrase_drafts_no_longer_depend_on_model_classification(self):
        with patch.object(
            engine,
            "chat_json",
            side_effect=AssertionError("grammar route must not call a model"),
        ):
            for sentence in (
                "Refunds above $1873 are prohibited.",
                "Refunds of $2111 or more are prohibited.",
            ):
                result = engine.read_rule(sentence)
                self.assertEqual(result["classification"]["source"], "grammar")
                self.assertEqual(result["form"]["rule_type"], "single_condition")


if __name__ == "__main__":
    unittest.main()
