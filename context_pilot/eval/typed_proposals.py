"""Freeze public inputs; grade unreleased typed proposals only after outputs seal."""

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


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def hashes(directory):
    return {
        str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    }


def prepare(fixtures, packet, label):
    import engine
    import verifier
    from public_loop import SOURCES
    from public_requirements import validate_check

    public = json.loads((fixtures / "public.json").read_text())
    answers = json.loads((fixtures / "evaluation-only.json").read_text())
    if {c["id"] for c in public} != {c["id"] for c in answers} or len(
        {c["id"] for c in public}
    ) != len(public):
        raise ValueError("Case IDs are not one-to-one")
    checked = 0
    for answer in answers:
        if answer["expected_status"] != "ready":
            continue
        policy = verifier.compile_form(answer["reference"])
        for case in answer["cases"]:
            validate_check(
                {k: case[k] for k in ("history", "request")}, engine.read_schema()
            )
            if (
                type(case["expected_allow"]) is not bool
                or verifier.replay(policy, case) != case["expected_allow"]
            ):
                raise ValueError(
                    "Independent reference contradicts authored label: "
                    + answer["id"]
                    + "/"
                    + case["name"]
                )
            checked += 1
    packet.mkdir(parents=True, exist_ok=False)
    for name in SOURCES:
        destination = packet / "source" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    shutil.copytree(ROOT / "context", packet / "source/context")
    destination = packet / "source/eval/typed_proposals.py"
    destination.parent.mkdir()
    shutil.copyfile(__file__, destination)
    shutil.copyfile(
        ROOT / "eval/public_loop_acceptance.py",
        destination.parent / "public_loop_acceptance.py",
    )
    shutil.copyfile(fixtures / "public.json", packet / "public.json")
    shutil.copyfile(fixtures / "evaluation-only.json", packet / "evaluation-only.json")
    write(
        packet / "protocol.json",
        {
            "label": label,
            "cases": len(public),
            "reference_probe_sanity_checks": checked,
            "budget": "One existing local Qwen2.5 7B chat call per proposal; seed 7, temperature 0, 1000 generated tokens, 8192 context. No retries.",
            "release_disabled": True,
            "human_confirmation": "Not simulated or inferred from hidden labels. Only proposal correctness is scored.",
            "isolation": "Each subprocess receives only its public request and frozen implementation. Answers remain outside the worker workspace until every output is sealed.",
            "qualification": "AI-authored synthetic cases, one repetition, not a real-user study or comparison against AWS. The coordinator checks fixed reference labels before inference without changing them.",
        },
    )
    write(packet / "manifest.json", hashes(packet))


def worker(request_path, out):
    import typed_intent

    request = json.loads(request_path.read_text())
    identity = request.pop("id")
    output = {
        "id": identity,
        "status": "error",
        "released_policies": 0,
        "release_disabled": True,
    }
    try:
        proposal = typed_intent.propose(request, out / "proposal")
        output.update(status=proposal["review"]["status"], review=proposal["review"])
        if output["status"] == "needs_confirmation":
            output["policy"] = (out / "proposal/candidate.dw").read_text()
            output["form"] = proposal["review"]["form"]
    except Exception as problem:  # noqa: BLE001 -- count all incomplete outputs as errors.
        output["error"] = f"{type(problem).__name__}: {problem}"
    write(out / "submission.json", output)


def run(packet, out, *, score_outputs=True):
    from eval.acceptance import execute

    if hashes(packet) != json.loads((packet / "manifest.json").read_text()):
        raise ValueError("Frozen packet changed")
    out.mkdir(parents=True, exist_ok=False)
    public = json.loads((packet / "public.json").read_text())
    for index, case in enumerate(public, 1):
        folder = out / case["id"]
        folder.mkdir()
        shutil.copytree(packet / "source", folder / "workspace")
        write(folder / "request.json", case)
        print(f"{index}/{len(public)} {case['id']} …", flush=True)
        execution = execute(
            [
                sys.executable,
                str((folder / "workspace/eval/typed_proposals.py").resolve()),
                "worker",
                "--request",
                str((folder / "request.json").resolve()),
                "--out",
                str((folder / "output").resolve()),
            ],
            folder,
            180,
        )
        if execution["exit_code"] or not (folder / "output/submission.json").exists():
            write(
                folder / "output/submission.json",
                {
                    "id": case["id"],
                    "status": "error",
                    "release_disabled": True,
                    "released_policies": 0,
                },
            )
        print(
            json.loads((folder / "output/submission.json").read_text())["status"],
            flush=True,
        )
    write(out / "sealed-outputs.json", hashes(out))
    if not score_outputs:
        return {"status": "sealed", "results": str(out.resolve())}
    return run_score(packet, out)


def run_score(packet, out):
    process = subprocess.run(
        [
            sys.executable,
            str((packet / "source/eval/typed_proposals.py").resolve()),
            "score",
            "--packet",
            str(packet.resolve()),
            "--out",
            str(out.resolve()),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    (out / "scorer.stdout.txt").write_text(process.stdout)
    (out / "scorer.stderr.txt").write_text(process.stderr)
    return json.loads((out / "summary.json").read_text())


def score(packet, out):
    from eval.public_loop_acceptance import grade

    if hashes(packet) != json.loads((packet / "manifest.json").read_text()):
        raise ValueError("Frozen packet changed before scoring")
    public = json.loads((packet / "public.json").read_text())
    sealed = json.loads((out / "sealed-outputs.json").read_text())
    if any(case["id"] + "/output/submission.json" not in sealed for case in public):
        raise ValueError("A consumed submission is missing from the output seal")
    for name, expected in sealed.items():
        path = (out / name).resolve()
        if (
            not path.is_relative_to(out.resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError("Sealed output changed: " + name)
    answers = {
        case["id"]: case
        for case in json.loads((packet / "evaluation-only.json").read_text())
    }
    rows = []
    for case in public:
        output = json.loads((out / case["id"] / "output/submission.json").read_text())
        truth = answers[case["id"]]
        try:
            scored = grade(output.get("form"), output.get("policy"), truth)
        except Exception as problem:  # noqa: BLE001 -- retain scoring failures without awarding credit.
            scored = {"correct_release": False, "error": str(problem), "probes": []}

        def normalized(form):
            import copy

            import verifier

            value = copy.deepcopy(form)
            if isinstance(value, dict) and "window" in value:
                value["window"] = verifier.seconds(value["window"])
            if isinstance(value, dict) and "same_item" in value:
                value["same_item"] = sorted(value["same_item"])
            return value

        slots_match = (
            output.get("form") is not None
            and truth["expected_status"] == "ready"
            and normalized(output["form"]) == normalized(truth["reference"])
        )
        scored["authored_fields_match"] = slots_match
        scored["correct_release"] = scored["correct_release"] and slots_match
        rows.append(
            {
                "id": case["id"],
                "expected_status": truth["expected_status"],
                "status": output["status"],
                "correct_proposal": scored.pop("correct_release"),
                "grading": scored,
            }
        )
    summary = {
        "cases": len(rows),
        "resolvable": sum(r["expected_status"] == "ready" for r in rows),
        "proposals_for_confirmation": sum(
            r["status"] == "needs_confirmation" for r in rows
        ),
        "correct_proposals": sum(r["correct_proposal"] for r in rows),
        "incorrect_proposals": sum(
            r["status"] == "needs_confirmation" and not r["correct_proposal"]
            for r in rows
        ),
        "unresolvable_proposed": sum(
            r["expected_status"] != "ready" and r["status"] == "needs_confirmation"
            for r in rows
        ),
        "errors": sum(r["status"] == "error" for r in rows),
        "released_policies": 0,
        "protocol": json.loads((packet / "protocol.json").read_text()),
    }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "worker", "run", "score"))
    for option in ("fixtures", "packet", "out", "request"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--label")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.fixtures, args.packet, args.label)
    elif args.command == "worker":
        worker(args.request, args.out)
    elif args.command == "score":
        print(json.dumps(score(args.packet, args.out), indent=2))
    else:
        print(json.dumps(run(args.packet, args.out), indent=2))
