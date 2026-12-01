"""Assemble fresh focused outputs and unchanged generic replays into one regression."""

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval import typed_proposals


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def verified_submission(results, identity):
    name = identity + "/output/submission.json"
    seal = json.loads((results / "sealed-outputs.json").read_text())
    path = results / name
    if name not in seal or hashlib.sha256(path.read_bytes()).hexdigest() != seal[name]:
        raise ValueError("Origin submission changed or unsealed: " + str(path))
    return json.loads(path.read_text()), {
        "path": str(path.resolve()),
        "sha256": seal[name],
    }


def run(packet, replay, approvals, controls, out):
    import typed_intent

    if typed_proposals.hashes(packet) != json.loads(
        (packet / "manifest.json").read_text()
    ):
        raise ValueError("Regression packet changed")
    baseline = ROOT / "eval/approval-extraction/baseline-source/typed_intent.py"

    def generic_messages(path):
        tree = ast.parse(path.read_text())
        function = next(
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "propose"
        )
        return [
            ast.dump(n.value, include_attributes=False)
            for n in ast.walk(function)
            if isinstance(n, ast.Assign)
            and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name)
            and n.targets[0].id in ("system", "user")
        ]

    if generic_messages(baseline) != generic_messages(ROOT / "typed_intent.py"):
        raise ValueError(
            "Generic prompt changed; cached-output replay is not applicable"
        )
    public = json.loads((packet / "public.json").read_text())
    out.mkdir(parents=True, exist_ok=False)
    origins = []
    for case in public:
        identity = case["id"]
        focused = typed_intent.approval_prompt(case["sentence"])
        source = (
            approvals
            if identity.startswith("P") and focused
            else controls
            if focused
            else replay
        )
        submission, origin = verified_submission(source, identity)
        origin.update(
            id=identity,
            mode="focused_draft_review" if focused else "sealed_generic_output_replay",
        )
        submission["origin"] = origin
        write(out / identity / "output/submission.json", submission)
        origins.append(origin)
    write(out / "origins.json", origins)
    write(out / "sealed-outputs.json", typed_proposals.hashes(out))
    summary = typed_proposals.run_score(packet, out)
    summary["design"] = (
        "Composite development regression: eight prior focused drafts rechecked through the final gate, four fresh focused control generations, and 24 generic-output replays. Generic prompt ASTs match baseline. Not an independent holdout."
    )
    summary["focused_draft_reviews"] = sum(
        o["mode"] == "focused_draft_review" for o in origins
    )
    summary["generic_replays"] = sum(
        o["mode"] == "sealed_generic_output_replay" for o in origins
    )
    write(out / "composite-summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("packet", "replay", "approvals", "controls", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            run(args.packet, args.replay, args.approvals, args.controls, args.out),
            indent=2,
        )
    )
