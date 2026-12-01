"""Ensure paired experiments cannot score one arm before the other is sealed."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eval import approval_comparison, typed_proposals


class ApprovalComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.packet = self.root / "packet"
        self.packet.mkdir()
        (self.packet / "public.json").write_text("[]")
        for arm in ("baseline", "focused"):
            location = self.packet / arm
            location.mkdir()
            (location / "public.json").write_text(json.dumps([{"id": "fixture"}]))
            (location / "evaluation-only.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "fixture",
                            "expected_status": "needs_clarification",
                            "reference": None,
                            "cases": [],
                        }
                    ]
                )
            )
            (location / "protocol.json").write_text("{}")
            (location / "manifest.json").write_text(
                json.dumps(typed_proposals.hashes(location))
            )
        (self.packet / "manifest.json").write_text(
            json.dumps(typed_proposals.hashes(self.packet))
        )

    def test_both_arms_seal_before_either_scorer_runs(self):
        events = []

        def generate(packet, out, *, score_outputs):
            self.assertFalse(score_outputs)
            events.append(("generate", packet.name))
            out.mkdir()
            (out / "sealed-outputs.json").write_text("{}")

        def score(packet, out):
            self.assertEqual(
                events[:2], [("generate", "baseline"), ("generate", "focused")]
            )
            self.assertTrue((out.parent / "baseline/sealed-outputs.json").exists())
            self.assertTrue((out.parent / "focused/sealed-outputs.json").exists())
            events.append(("score", out.name))
            (out / "scorecards.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "fixture",
                            "expected_status": "ready",
                            "status": "needs_confirmation",
                            "correct_proposal": True,
                        }
                    ]
                )
            )
            return {"correct_proposals": 1}

        def replay(*args, **kwargs):
            self.assertEqual(
                events, [("generate", "baseline"), ("generate", "focused")]
            )
            events.append(("replay", "generic_replay"))
            location = self.root / "results/generic_replay"
            location.mkdir()
            (location / "sealed-outputs.json").write_text("{}")

        with (
            patch.object(approval_comparison.subprocess, "run", side_effect=replay),
            patch.object(typed_proposals, "run", side_effect=generate),
            patch.object(typed_proposals, "run_score", side_effect=score),
        ):
            result = approval_comparison.run(self.packet, self.root / "results")
        self.assertEqual(
            events,
            [
                ("generate", "baseline"),
                ("generate", "focused"),
                ("replay", "generic_replay"),
                ("score", "baseline"),
                ("score", "focused"),
                ("score", "generic_replay"),
            ],
        )
        self.assertEqual(result["released_policies"], 0)

    def test_packet_tampering_fails_before_generation(self):
        (self.packet / "public.json").write_text('[{"changed":true}]')
        with (
            patch.object(
                typed_proposals, "run", side_effect=AssertionError("must not start")
            ),
            self.assertRaisesRegex(ValueError, "packet changed"),
        ):
            approval_comparison.run(self.packet, self.root / "results")

    def test_different_arm_inputs_fail_even_with_valid_outer_hashes(self):
        (self.packet / "focused/public.json").write_text('[{"id":"different"}]')
        (self.packet / "manifest.json").write_text(
            json.dumps(typed_proposals.hashes(self.packet))
        )
        with (
            patch.object(
                typed_proposals, "run", side_effect=AssertionError("must not start")
            ),
            self.assertRaisesRegex(ValueError, "identical public inputs"),
        ):
            approval_comparison.run(self.packet, self.root / "results")

    def test_changed_answer_file_is_rejected_by_scorer(self):
        packet = self.packet / "focused"
        (packet / "evaluation-only.json").write_text("[]")
        with self.assertRaisesRegex(ValueError, "packet changed before scoring"):
            typed_proposals.score(packet, self.root / "not-needed")

    def test_unsealed_submission_is_rejected_by_scorer(self):
        out = self.root / "output"
        (out / "fixture/output").mkdir(parents=True)
        (out / "fixture/output/submission.json").write_text(
            '{"status":"needs_clarification"}'
        )
        (out / "sealed-outputs.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "missing from the output seal"):
            typed_proposals.score(self.packet / "focused", out)

    def test_changed_sealed_submission_is_rejected_by_scorer(self):
        out = self.root / "output"
        (out / "fixture/output").mkdir(parents=True)
        submission = out / "fixture/output/submission.json"
        submission.write_text('{"status":"needs_clarification"}')
        (out / "sealed-outputs.json").write_text(
            json.dumps(
                {
                    str(submission.relative_to(out)): hashlib.sha256(
                        submission.read_bytes()
                    ).hexdigest()
                }
            )
        )
        submission.write_text('{"status":"needs_confirmation"}')
        with self.assertRaisesRegex(ValueError, "Sealed output changed"):
            typed_proposals.score(self.packet / "focused", out)


if __name__ == "__main__":
    unittest.main()
