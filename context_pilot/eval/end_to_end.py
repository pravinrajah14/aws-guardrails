"""Freeze, execute and grade a fresh standalone product comparison."""

import argparse
import hashlib
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.comparison_data import intended
from eval.end_to_end_data import dataset
from eval.public_loop_acceptance import grade
from public_loop import SOURCES, write

ARMS = ("retrieval_validate", "full_engine")
EVAL_FILES = (
    "eval/comparison_worker.py",
    "eval/end_to_end_worker.py",
    "eval/end_to_end.py",
)
GRADING_FILES = (
    "eval/public_loop_acceptance.py",
    "eval/comparison_data.py",
    "eval/end_to_end_data.py",
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def environment():
    import z3

    import engine

    return {
        "python": sys.version,
        "z3": z3.get_version_string(),
        "dogwood_version": engine.dogwood("--version")[1].strip(),
        "dogwood_sha256": sha(Path(engine.DOGWOOD)),
    }


def validate_manifest(path, name="manifest.json"):
    for relative, expected in json.loads((path / name).read_text()).items():
        artifact = (path / relative).resolve()
        if (
            not artifact.is_relative_to(path.resolve())
            or not artifact.is_file()
            or sha(artifact) != expected
        ):
            raise ValueError("Frozen artifact changed: " + relative)


def prepare(packet):
    import engine
    import verifier

    packet.mkdir(parents=True, exist_ok=False)
    data = dataset(engine.read_schema()["version"])
    sanity = []
    for reference in data["private"]:
        if reference["expected_status"] != "ready":
            continue
        policy = verifier.compile_form(reference["reference"])
        for case in reference["cases"]:
            sane = (
                intended(reference["reference"], case)
                == verifier.replay(policy, case)
                == case["expected_allow"]
            )
            sanity.append({"id": reference["id"], "case": case["name"], "passed": sane})
    if not sanity or not all(row["passed"] for row in sanity):
        raise ValueError(
            "Independent fixture sanity failed; generation is not permitted"
        )
    for case in data["public"]:
        write(packet / "public" / (case["id"] + ".json"), case)
    write(packet / "evaluation-only.json", data["private"])
    write(packet / "sanity.json", sanity)
    write(packet / "environment.json", environment())
    paths = [ROOT / name for name in SOURCES + EVAL_FILES + GRADING_FILES]
    paths += [p for p in (ROOT / "context").iterdir() if p.is_file()]
    for source in paths:
        target = packet / "source" / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(ROOT / "eval/end_to_end_data.py", packet / "data-generator.py")
    schedule = []
    for case in data["public"]:
        arms = list(ARMS)
        random.Random("fresh-e2e-v1:" + case["id"]).shuffle(arms)
        schedule.extend({"id": case["id"], "arm": arm} for arm in arms)
    write(packet / "schedule.json", schedule)
    write(
        packet / "protocol.json",
        {
            "version": "fresh-standalone-v1",
            "development_followup": "These same development cases exposed two paraphrase classification gaps in v2; subsequent runs check those fixes without changing expected answers. They are not new holdout evidence.",
            "cases": len(data["public"]),
            "replicates": 1,
            "arms": list(ARMS),
            "model": "qwen2.5:7b",
            "temperature": 0,
            "seed": 7,
            "max_chat_calls_per_case_arm": 3,
            "max_tokens_per_chat": 1000,
            "context_tokens": 8192,
            "max_sources": 4,
            "source_bytes": 7000,
            "max_worker_seconds": 540,
            "baseline": "Same lexical retrieval, syntax examples, constrained structured drafting, shared compiler and real Dogwood validation; up to two retries on compiler/schema errors only.",
            "treatment": "Same available inputs and retrieval; existing authoring service, independent public requirements, up to two evidence-backed repairs, bounded solver and interpreter checks.",
            "fairness": "Same model and upper call budget, not identical call counts: the full product can use grammar and abstain before inference. This compares products, not an attention ablation.",
            "truth": "Synthetic specifications and independently encoded behavioral probes are sealed before generation and loaded for grading only after all submissions are sealed.",
            "coverage": "Eight resolvable cases and four ambiguity controls in three refund families. New values and two paraphrases, but related development templates; not an independent holdout or user study.",
            "excluded": "No model fine-tuning, gold-answer repair, AWS calls or AWS superiority claim. Runtime recovery is tested separately on a pinned verified bundle.",
            "metrics": [
                "correct releases",
                "incorrect releases",
                "unresolved releases",
                "abstentions",
                "false allows",
                "false blocks",
                "latency",
                "model calls",
                "tokens",
            ],
        },
    )
    write(
        packet / "manifest.json",
        {
            str(p.relative_to(packet)): sha(p)
            for p in sorted(packet.rglob("*"))
            if p.is_file()
        },
    )
    return {
        "packet": str(packet.resolve()),
        "jobs": len(schedule),
        "sanity_probes": len(sanity),
    }


def run(packet, out):
    validate_manifest(packet)
    if environment() != json.loads((packet / "environment.json").read_text()):
        raise ValueError("Frozen Python, solver or Dogwood environment changed")
    protocol = json.loads((packet / "protocol.json").read_text())
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    if urlsplit(host).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Only an existing loopback model server is allowed")
    with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=5) as response:
        models = json.load(response)["models"]
    model = next((row for row in models if row["name"] == protocol["model"]), None)
    if model is None:
        raise ValueError(
            "The predeclared model is not installed; no downloads or substitutions"
        )
    out.mkdir(parents=True, exist_ok=False)
    write(
        out / "runtime.json",
        {
            "model": model,
            "python": sys.version,
            "packet_sha256": sha(packet / "manifest.json"),
        },
    )
    for job in json.loads((packet / "schedule.json").read_text()):
        location = out / "jobs" / (job["id"] + "--" + job["arm"])
        location.mkdir(parents=True)
        workspace = location / "workspace"
        shutil.copytree(packet / "source", workspace)
        command = [
            sys.executable,
            str((workspace / "eval/end_to_end_worker.py").resolve()),
            "--request",
            str((packet / "public" / (job["id"] + ".json")).resolve()),
            "--arm",
            job["arm"],
            "--out",
            str((location / "output").resolve()),
        ]
        print(job["id"] + " / " + job["arm"] + " …", flush=True)
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=protocol["max_worker_seconds"],
                check=False,
                env={
                    **os.environ,
                    "CHAT_MODEL": protocol["model"],
                    "PYTHONOPTIMIZE": "0",
                },
            )
            (location / "stdout.txt").write_text(process.stdout)
            (location / "stderr.txt").write_text(process.stderr)
            if process.returncode:
                raise RuntimeError("Worker exited " + str(process.returncode))
        except (subprocess.TimeoutExpired, OSError, RuntimeError) as problem:
            write(
                location / "output/submission.json",
                {**job, "status": "error", "error": str(problem)},
            )
        submission = json.loads((location / "output/submission.json").read_text())
        print("  " + submission["status"], flush=True)
    validate_manifest(packet)
    write(
        out / "sealed-outputs.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )
    return score(packet, out)


def score(packet, out):
    validate_manifest(packet)
    validate_manifest(out, "sealed-outputs.json")
    if environment() != json.loads((packet / "environment.json").read_text()):
        raise ValueError("Frozen grading runtime changed")
    for name in SOURCES + EVAL_FILES + GRADING_FILES:
        if sha(ROOT / name) != sha(packet / "source" / name):
            raise ValueError("Frozen grading implementation changed: " + name)
    references = {
        row["id"]: row
        for row in json.loads((packet / "evaluation-only.json").read_text())
    }
    rows = []
    for path in sorted((out / "jobs").glob("*/output/submission.json")):
        submission = json.loads(path.read_text())
        reference = references[submission["id"]]
        ready = submission["status"] == "ready"
        try:
            scored = grade(
                submission.get("form"),
                submission.get("policy") if ready else None,
                reference,
            )
        except Exception as problem:  # noqa: BLE001 -- a grading error is never credited as a correct denial.
            scored = {
                "correct_release": False,
                "probes": [],
                "grading_error": str(problem),
            }
        rows.append(
            {
                **{
                    key: submission.get(key)
                    for key in (
                        "id",
                        "arm",
                        "status",
                        "seconds",
                        "chat_calls",
                        "prompt_tokens",
                        "generated_tokens",
                    )
                },
                "resolvable": reference["expected_status"] == "ready",
                "released": ready,
                "unresolved_released": ready
                and reference["expected_status"] != "ready",
                **scored,
            }
        )
    expected_jobs = len(references) * len(ARMS)
    if len(rows) != expected_jobs:
        raise ValueError("Incomplete comparison; missing submissions")
    summary = {
        "arms": {},
        "limitations": json.loads((packet / "protocol.json").read_text()),
    }
    for arm in ARMS:
        selected = [row for row in rows if row["arm"] == arm]
        probes = [p for row in selected for p in row["probes"]]
        latencies = sorted(
            row["seconds"] for row in selected if row.get("seconds") is not None
        )
        summary["arms"][arm] = {
            "cases": len(selected),
            "resolvable": sum(row["resolvable"] for row in selected),
            "correct_releases": sum(row["correct_release"] for row in selected),
            "incorrect_releases": sum(
                row["released"] and not row["correct_release"] for row in selected
            ),
            "unresolved_releases": sum(row["unresolved_released"] for row in selected),
            "withheld": sum(not row["released"] for row in selected),
            "errors": sum(
                row["status"] == "error" or bool(row.get("grading_error"))
                for row in selected
            ),
            "executed_probes": len(probes),
            "false_allows": sum(
                p["actual_allow"] and not p["expected_allow"] for p in probes
            ),
            "false_blocks": sum(
                not p["actual_allow"] and p["expected_allow"] for p in probes
            ),
            "chat_calls": sum(row.get("chat_calls") or 0 for row in selected),
            "generated_tokens": sum(
                row.get("generated_tokens") or 0 for row in selected
            ),
            "prompt_tokens": sum(row.get("prompt_tokens") or 0 for row in selected),
            "latency_p50_seconds": statistics.median(latencies) if latencies else None,
            "latency_max_seconds": max(latencies) if latencies else None,
        }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", summary)
    report = [
        "# Fresh standalone authoring comparison",
        "",
        "Twelve synthetic cases: eight resolvable and four ambiguity controls; one generation replicate per arm.",
        "",
        "| Metric | Retrieval + validation/retry | Full engine |",
        "|---|---:|---:|",
    ]
    baseline, treatment = summary["arms"].values()
    for key in baseline:
        report.append(
            f"| {key.replace('_', ' ')} | {baseline[key]} | {treatment[key]} |"
        )
    report += [
        "",
        "Probe denominators differ. Withheld policies are never credited as successful denials.",
        "",
        summary["limitations"]["fairness"],
        "",
        summary["limitations"]["coverage"],
        "",
        summary["limitations"]["development_followup"],
        "",
        summary["limitations"]["excluded"],
        "",
        "## Every case",
        "",
        "| Case | Retrieval baseline | Full engine |",
        "|---|---|---|",
    ]
    for identity in references:
        cells = []
        for arm in ARMS:
            row = next(
                row for row in rows if row["id"] == identity and row["arm"] == arm
            )
            cells.append(
                row["status"]
                + (
                    "; correct"
                    if row["correct_release"]
                    else "; incorrect release"
                    if row["released"]
                    else "; withheld"
                )
            )
        report.append(f"| {identity} | {cells[0]} | {cells[1]} |")
    (out / "REPORT.md").write_text("\n".join(report) + "\n")
    return summary["arms"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "score"))
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.command != "prepare" and args.out is None:
        parser.error("--out is required for run/score")
    value = (
        prepare(args.packet)
        if args.command == "prepare"
        else run(args.packet, args.out)
        if args.command == "run"
        else score(args.packet, args.out)
    )
    print(json.dumps(value, indent=2))
