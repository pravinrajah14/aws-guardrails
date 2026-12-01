"""Paired frozen approval extraction comparison; both arms seal before scoring."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval import typed_proposals


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def prepare(fixtures, baseline, out):
    manifest = json.loads((baseline / "manifest.json").read_text())
    for name, expected in manifest.items():
        if hashlib.sha256((baseline / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Baseline changed before preparation: " + name)
    out.mkdir(parents=True, exist_ok=False)
    frozen_fixtures = out / "fixtures"
    frozen_fixtures.mkdir()
    for name in ("public.json", "evaluation-only.json"):
        shutil.copyfile(fixtures / name, frozen_fixtures / name)
    provenance_path = fixtures / "provenance.json"
    provenance = (
        json.loads(provenance_path.read_text()) if provenance_path.exists() else {}
    )
    dataset = provenance.get(
        "authorship",
        "Predeclared main-agent-authored synthetic set frozen before implementation changes. Not independent case authorship or a human study.",
    )
    fixture_hashes = typed_proposals.hashes(frozen_fixtures)
    for arm in ("baseline", "focused"):
        packet = out / arm
        typed_proposals.prepare(
            frozen_fixtures,
            packet,
            arm + " extraction comparison; " + dataset,
        )
        if arm == "baseline":
            for name in manifest:
                destination = packet / "source" / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(baseline / name, destination)
        protocol = json.loads((packet / "protocol.json").read_text())
        protocol.update(
            comparison_arm=arm,
            scoring="Both generation arms seal before either frozen scorer loads evaluation answers. Authored fields plus probes and bounded checks; no human approval simulated.",
            dataset=dataset,
        )
        shutil.copyfile(
            ROOT / "eval/approval_replay.py", packet / "source/eval/approval_replay.py"
        )
        write(packet / "protocol.json", protocol)
        write(packet / "manifest.json", typed_proposals.hashes(packet))
    if typed_proposals.hashes(frozen_fixtures) != fixture_hashes or any(
        (out / "baseline" / name).read_bytes() != (out / "focused" / name).read_bytes()
        for name in ("public.json", "evaluation-only.json")
    ):
        raise ValueError("Paired inputs or labels changed during preparation")
    shutil.copyfile(__file__, out / "approval_comparison.py")
    write(out / "manifest.json", typed_proposals.hashes(out))


def run(packet, out):
    if typed_proposals.hashes(packet) != json.loads(
        (packet / "manifest.json").read_text()
    ):
        raise ValueError("Paired packet changed")
    if any(
        (packet / "baseline" / name).read_bytes()
        != (packet / "focused" / name).read_bytes()
        for name in ("public.json", "evaluation-only.json")
    ):
        raise ValueError("Paired arms require identical public inputs and labels")
    out.mkdir(parents=True, exist_ok=False)
    for arm in ("baseline", "focused"):
        print(arm.upper(), flush=True)
        typed_proposals.run(packet / arm, out / arm, score_outputs=False)
    subprocess.run(
        [
            sys.executable,
            str((packet / "focused/source/eval/approval_replay.py").resolve()),
            "--baseline",
            str((out / "baseline").resolve()),
            "--public",
            str((packet / "focused/public.json").resolve()),
            "--out",
            str((out / "generic_replay").resolve()),
        ],
        check=True,
        timeout=90,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    summaries = {
        arm: typed_proposals.run_score(packet / arm, out / arm)
        for arm in ("baseline", "focused")
    }
    summaries["generic_replay"] = typed_proposals.run_score(
        packet / "focused", out / "generic_replay"
    )
    summaries["generic_replay"]["generation"] = (
        "Zero-call replay of sealed baseline extractions through the frozen new review gate; no re-drafting."
    )
    rows = {
        arm: {
            r["id"]: r for r in json.loads((out / arm / "scorecards.json").read_text())
        }
        for arm in summaries
    }
    comparison = []
    if rows["baseline"].keys() != rows["focused"].keys() or any(
        old["expected_status"] != rows["focused"][identity]["expected_status"]
        for identity, old in rows["baseline"].items()
    ):
        raise ValueError("Scored arms contain different cases or labels")
    for identity, old in rows["baseline"].items():
        new = rows["focused"][identity]
        comparison.append(
            {
                "id": identity,
                "expected_status": old["expected_status"],
                "baseline_status": old["status"],
                "focused_status": new["status"],
                "baseline_correct": old["correct_proposal"],
                "focused_correct": new["correct_proposal"],
                "generic_replay_correct": rows["generic_replay"][identity][
                    "correct_proposal"
                ],
            }
        )
    usage = {}
    for arm in summaries:
        calls = []
        for path in sorted((out / arm).glob("*/output/proposal/model-calls.json")):
            calls.extend(
                r for r in json.loads(path.read_text()) if r["path"] == "/api/chat"
            )
        usage[arm] = {
            "chat_calls": len(calls),
            "generated_tokens": sum(
                c.get("response", {}).get("eval_count", 0) for c in calls
            ),
            "model_seconds": sum(c.get("seconds", 0) for c in calls),
        }
    result = {
        "arms": summaries,
        "new_correct": sum(
            not r["baseline_correct"] and r["focused_correct"] for r in comparison
        ),
        "lost_correct": sum(
            r["baseline_correct"] and not r["focused_correct"] for r in comparison
        ),
        "usage": usage,
        "prompt_net_gain": sum(
            r["focused_correct"] - r["generic_replay_correct"] for r in comparison
        ),
        "gate_net_gain": sum(
            r["generic_replay_correct"] - r["baseline_correct"] for r in comparison
        ),
        "release_disabled": True,
        "released_policies": 0,
        "dataset": json.loads((packet / "focused/protocol.json").read_text()).get(
            "dataset"
        ),
        "limits": "One repetition; AI-authored predeclared synthetic cases; see dataset for authorship and prior exposure. No real-user or AWS superiority claim. Same installed Qwen2.5 7B, same one-call/1000-token/8192-context budget and fixed seed per arm. Warm-cache timings are descriptive, not a latency benchmark.",
    }
    write(out / "comparison.json", comparison)
    write(out / "summary.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    for option in ("fixtures", "baseline", "packet", "out"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.fixtures, args.baseline, args.out)
    else:
        print(json.dumps(run(args.packet, args.out), indent=2))
