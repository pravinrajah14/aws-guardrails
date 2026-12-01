"""Diagnose existing authoring without the release gate; never publish a policy."""

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def prepare(packet, frozen, fixtures):
    from eval.acceptance import validate

    validate(frozen)
    packet.mkdir(parents=True, exist_ok=False)
    shutil.copytree(frozen / "source", packet / "source")
    shutil.copyfile(Path(__file__), packet / "source/eval/shadow_drafts.py")
    shutil.copyfile(fixtures / "public.json", packet / "public.json")
    shutil.copyfile(fixtures / "evaluation-only.json", packet / "evaluation-only.json")
    write(
        packet / "protocol.json",
        {
            "purpose": "Diagnostic regression on previously exposed cases; not a new holdout claim.",
            "authoring": "Unmodified frozen AuthoringService with public sources and clock; independent release grammar is not consulted.",
            "release_disabled": True,
            "replicates": 1,
            "model": "qwen2.5:7b",
            "chat_budget": 3,
            "truth": "Evaluation answers loaded only after every shadow output is sealed. No oracle repair or human confirmation.",
        },
    )


def worker(request_path, out):
    import authoring
    import engine
    import evidence
    import model_audit
    import verifier

    request = json.loads(request_path.read_text())
    if set(request) != {"id", "sentence", "scope", "as_of", "sources"}:
        raise ValueError("Shadow worker accepts public inputs only")
    out.mkdir(parents=True, exist_ok=False)
    write(ROOT / "context/records.json", request["sources"])
    when = datetime.fromisoformat(request["as_of"].replace("Z", "+00:00"))
    original = evidence.select
    evidence.select = lambda records, scope, schema_version, now=None: original(
        records, scope, schema_version, now=when
    )
    calls = model_audit.install(engine, out / "model-calls.json")
    result = {"id": request["id"], "status": "error", "release_disabled": True}
    try:
        draft = authoring.AuthoringService(out / "audit").start(
            request["sentence"], request["scope"]
        )
        write(out / "draft.json", draft)
        result.update(
            status=draft["status"],
            form=draft.get("form"),
            issues=draft.get("issues", []),
            policy=None,
        )
        if draft.get("policy"):
            verifier.validate_form(draft["form"])
            result["policy"] = draft["policy"]
            (out / "draft.dw").write_text(draft["policy"])
    except Exception as problem:  # noqa: BLE001 -- retain failed diagnostic attempts without a fallback policy.
        result.update(status="error", error=str(problem))
    result["chat_calls"] = sum(row["path"] == "/api/chat" for row in calls)
    write(out / "submission.json", result)


def run(packet, out):
    import hashlib

    from eval.acceptance import execute

    out.mkdir(parents=True, exist_ok=False)
    cases = json.loads((packet / "public.json").read_text())
    for index, case in enumerate(cases, 1):
        location = out / case["id"]
        location.mkdir()
        shutil.copytree(packet / "source", location / "workspace")
        write(location / "request.json", case)
        command = [
            sys.executable,
            str((location / "workspace/eval/shadow_drafts.py").resolve()),
            "worker",
            "--request",
            str((location / "request.json").resolve()),
            "--out",
            str((location / "output").resolve()),
        ]
        print(f"{index}/{len(cases)} {case['id']} shadow draft …", flush=True)
        execution = execute(command, location, 180)
        if execution["exit_code"] or not (location / "output/submission.json").exists():
            write(
                location / "output/submission.json",
                {"id": case["id"], "status": "error", "release_disabled": True},
            )
        print(
            json.loads((location / "output/submission.json").read_text())["status"],
            flush=True,
        )
    write(
        out / "sealed-outputs.json",
        {
            str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(out.rglob("*"))
            if path.is_file()
        },
    )
    references = {
        case["id"]: case
        for case in json.loads((packet / "evaluation-only.json").read_text())
    }
    from eval.public_loop_acceptance import grade

    rows = []
    for case in cases:
        submission = json.loads(
            (out / case["id"] / "output/submission.json").read_text()
        )
        truth = references[case["id"]]
        try:
            scored = grade(submission.get("form"), submission.get("policy"), truth)
        except Exception as problem:  # noqa: BLE001 -- invalid/incomplete drafts cannot be credited.
            scored = {"correct_release": False, "probes": [], "error": str(problem)}
        rows.append(
            {
                "id": case["id"],
                "expected_status": truth["expected_status"],
                "status": submission["status"],
                "has_candidate": bool(submission.get("policy")),
                "correct_shadow_draft": scored["correct_release"],
                "grading": scored,
            }
        )
    summary = {
        "cases": len(rows),
        "resolvable": sum(row["expected_status"] == "ready" for row in rows),
        "candidates": sum(row["has_candidate"] for row in rows),
        "correct_shadow_drafts": sum(row["correct_shadow_draft"] for row in rows),
        "released_policies": 0,
        "release_disabled": True,
        "limits": "Previously exposed diagnostic regression cases; one repeat, not an independent acceptance gain.",
    }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "worker"))
    parser.add_argument("--packet", type=Path)
    parser.add_argument("--frozen", type=Path)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.packet, args.frozen, args.fixtures)
    elif args.command == "worker":
        worker(args.request, args.out)
    else:
        print(json.dumps(run(args.packet, args.out), indent=2))
