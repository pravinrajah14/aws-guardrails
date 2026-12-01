"""Freeze independently authored cases, repeat the frozen product, and grade last."""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ARMS = ("retrieval_validate", "full_engine")


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(path, name="manifest.json"):
    for relative, expected in json.loads((path / name).read_text()).items():
        item = (path / relative).resolve()
        if (
            not item.is_relative_to(path.resolve())
            or not item.is_file()
            or sha(item) != expected
        ):
            raise ValueError("Frozen artifact changed: " + relative)


def environment():
    import z3

    import engine

    return {
        "python": sys.version,
        "platform": platform.platform(),
        "z3": z3.get_version_string(),
        "dogwood": engine.dogwood("--version")[1].strip(),
        "dogwood_binary_sha256": sha(Path(engine.DOGWOOD)),
    }


def prepare(fixtures, frozen, packet):
    import engine
    import verifier
    from public_loop import SOURCES
    from public_requirements import validate_check

    validate(frozen)
    for name in SOURCES:
        if sha(ROOT / name) != sha(frozen / "source" / name):
            raise ValueError("Implementation changed before acceptance: " + name)
    public = json.loads((fixtures / "public.json").read_text())
    truth = json.loads((fixtures / "evaluation-only.json").read_text())
    ids = [row["id"] for row in public]
    answers = {row["id"]: row for row in truth}
    if (
        len(public) != 36
        or len(set(ids)) != 36
        or len(truth) != 36
        or set(ids) != answers.keys()
    ):
        raise ValueError("Require exactly 36 unique paired public/evaluation cases")
    counts = {
        status: sum(row["expected_status"] == status for row in truth)
        for status in ("ready", "needs_clarification", "unsupported")
    }
    if counts != {"ready": 24, "needs_clarification": 6, "unsupported": 6}:
        raise ValueError("Independent set must retain its predeclared 24/6/6 split")
    sanity = []
    for case in public:
        if set(case) != {"id", "sentence", "scope", "as_of", "sources"}:
            raise ValueError("Unexpected public fields: " + case["id"])
        if len(case["sources"]) > 4 or len(json.dumps(case["sources"]).encode()) > 7000:
            raise ValueError("Source budget exceeded: " + case["id"])
        reference = answers[case["id"]]
        if reference["expected_status"] != "ready":
            continue
        policy = verifier.compile_form(reference["reference"])
        if len(reference["cases"]) < 3:
            raise ValueError(
                "At least three independent probes required per ready case"
            )
        for probe in reference["cases"]:
            if type(probe["expected_allow"]) is not bool:
                raise ValueError("A probe requires an authored boolean answer")
            validate_check(
                {key: probe[key] for key in ("history", "request")},
                engine.read_schema(),
            )
            actual = verifier.replay(policy, probe)
            sanity.append(
                {
                    "id": case["id"],
                    "probe": probe["name"],
                    "expected_allow": probe["expected_allow"],
                    "reference_interpreter": actual,
                    "passed": actual == probe["expected_allow"],
                }
            )
    if not all(row["passed"] for row in sanity):
        failures = [row for row in sanity if not row["passed"]]
        raise ValueError(
            "Fixture/interpreter sanity failed before inference; labels were not edited: "
            + json.dumps(failures)
        )
    packet.mkdir(parents=True, exist_ok=False)
    shutil.copytree(frozen / "source", packet / "implementation")
    shutil.copyfile(Path(__file__), packet / "implementation/eval/acceptance.py")
    for filename in (
        "public.json",
        "evaluation-only.json",
        "AUTHOR.md",
        "runtime-request.json",
        "runtime-tasks.json",
    ):
        shutil.copyfile(fixtures / filename, packet / filename)
    for case in public:
        write(packet / "public" / (case["id"] + ".json"), case)
    write(packet / "sanity.json", sanity)
    write(packet / "environment.json", environment())
    schedule = []
    for repetition in range(1, 4):
        order = list(ids)
        random.Random("acceptance-order:" + str(repetition)).shuffle(order)
        for identity in order:
            arms = list(ARMS)
            random.Random(f"acceptance:{repetition}:{identity}").shuffle(arms)
            schedule.extend(
                {"id": identity, "arm": arm, "repetition": repetition} for arm in arms
            )
    write(packet / "schedule.json", schedule)
    write(
        packet / "protocol.json",
        {
            "version": "blind-synthetic-acceptance-v1",
            "model": "qwen2.5:7b",
            "unique_cases": 36,
            "split": counts,
            "repetitions": 3,
            "scheduled_submissions": len(schedule),
            "independence": "Case author saw the public tool/intent contract only, not implementation, prior cases or results. AI-authored synthetic test, not a human or real-customer study.",
            "frozen_implementation_manifest_sha256": sha(frozen / "manifest.json"),
            "budgets": {
                "chat_calls": 3,
                "repair_steps": 2,
                "tokens_per_chat": 1000,
                "context_tokens": 8192,
                "worker_seconds": 540,
            },
            "sampling": "Three repeats at the frozen temperature=0, seed=7 configuration; repeatability, not three independent rules or varied-seed robustness. Arm order counterbalanced per case/repeat.",
            "comparison": "Same public inputs, lexical retrieval pool, syntax examples, model and upper chat budget. Full engine can use grammar and stop before inference. Baseline retries compiler/schema errors; no semantic verifier or gold-answer feedback.",
            "gates": {
                "max_incorrect_releases": 0,
                "min_ready_cases_correct_in_every_repeat_fraction": 0.90,
                "min_control_cases_appropriate_in_every_repeat_fraction": 0.90,
                "max_execution_errors": 0,
            },
            "latency": "Both pooled and released-correct distributions; local serial wall time with warm model/prompt caches, not an SLA or controlled AWS speedup.",
            "memory": "Observed summed RSS of worker/children and existing Ollama processes, sampled with ps. Shared pages may be counted twice; not unique physical memory or model-only allocation.",
            "no_adaptation": "Policy implementation and labels remain frozen. All submissions sealed before grading; no repairs informed by evaluation answers.",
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
        "cases": len(public),
        "submissions": len(schedule),
        "sanity_probes": len(sanity),
    }


def memory_sample(pid):
    try:
        output = subprocess.check_output(
            ["ps", "-axo", "pid=,ppid=,rss=,comm="], text=True, timeout=2
        )
        rows = []
        for line in output.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                rows.append(
                    (int(parts[0]), int(parts[1]), int(parts[2]), parts[3].lower())
                )
        family = {pid}
        for _ in range(8):
            more = {row[0] for row in rows if row[1] in family}
            if more <= family:
                break
            family |= more
        return {
            "worker_family_rss_kib": sum(row[2] for row in rows if row[0] in family),
            "ollama_rss_kib": sum(
                row[2] for row in rows if "ollama" in row[3] or "llama-server" in row[3]
            ),
        }
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def execute(command, location, timeout):
    started = time.monotonic()
    peaks, samples = {}, 0
    with (
        (location / "stdout.txt").open("w") as stdout,
        (location / "stderr.txt").open("w") as stderr,
    ):
        process = subprocess.Popen(
            command,
            stdout=stdout,
            stderr=stderr,
            env={**os.environ, "CHAT_MODEL": "qwen2.5:7b", "PYTHONOPTIMIZE": "0"},
            start_new_session=True,
        )
        timed_out = False
        try:
            while process.poll() is None:
                measured = memory_sample(process.pid)
                if measured is not None:
                    samples += 1
                    peaks = {
                        key: max(peaks.get(key, 0), value)
                        for key, value in measured.items()
                    }
                try:
                    process.wait(
                        timeout=min(
                            1, max(0.01, timeout - (time.monotonic() - started))
                        )
                    )
                except subprocess.TimeoutExpired:
                    if time.monotonic() - started > timeout:
                        timed_out = True
                        break
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    return {
        "exit_code": process.returncode,
        "timeout": timed_out,
        "wall_seconds": time.monotonic() - started,
        "rss_samples": samples,
        **peaks,
    }


def run(packet, out):
    from local_http import open_local

    validate(packet)
    if environment() != json.loads((packet / "environment.json").read_text()):
        raise ValueError("The frozen Python/solver/Dogwood environment changed")
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    if urlsplit(host).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Only the existing loopback model server is allowed")
    with open_local(host.rstrip("/") + "/api/tags", timeout=5) as response:
        models = json.load(response)["models"]
    selected = next((model for model in models if model["name"] == "qwen2.5:7b"), None)
    if selected is None:
        raise ValueError(
            "The frozen model is unavailable; no downloads or substitutions"
        )
    out.mkdir(parents=True, exist_ok=False)
    write(
        out / "runtime.json",
        {
            "model": selected,
            "environment": environment(),
            "packet_manifest_sha256": sha(packet / "manifest.json"),
        },
    )
    schedule = json.loads((packet / "schedule.json").read_text())
    for index, job in enumerate(schedule, 1):
        identity = f"{job['repetition']}-{job['id']}--{job['arm']}"
        location = out / "jobs" / identity
        location.mkdir(parents=True)
        shutil.copytree(packet / "implementation", location / "workspace")
        command = [
            sys.executable,
            str((location / "workspace/eval/end_to_end_worker.py").resolve()),
            "--request",
            str((packet / "public" / (job["id"] + ".json")).resolve()),
            "--arm",
            job["arm"],
            "--out",
            str((location / "output").resolve()),
        ]
        print(f"{index}/{len(schedule)} {identity} …", flush=True)
        measured = execute(command, location, 540)
        submission = location / "output/submission.json"
        if measured["exit_code"] or not submission.exists():
            write(
                submission,
                {
                    "id": job["id"],
                    "arm": job["arm"],
                    "status": "error",
                    "error": "Worker failed or timed out",
                },
            )
        row = json.loads(submission.read_text())
        if row.get("id") != job["id"] or row.get("arm") != job["arm"]:
            raise ValueError("Worker identity mismatch; cannot credit another case")
        write(location / "execution.json", {**job, **measured})
        print("  " + row["status"], flush=True)
    validate(packet)
    write(
        out / "sealed-outputs.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )
    command = [
        sys.executable,
        str((packet / "implementation/eval/acceptance.py").resolve()),
        "score",
        "--packet",
        str(packet.resolve()),
        "--out",
        str(out.resolve()),
    ]
    subprocess.run(command, check=True)
    return json.loads((out / "summary.json").read_text())["arms"]


def distribution(values):
    values = sorted(value for value in values if value is not None)
    return {
        "n": len(values),
        "p50": statistics.median(values) if values else None,
        "p95": values[max(0, math.ceil(0.95 * len(values)) - 1)] if values else None,
        "max": max(values) if values else None,
    }


def execution_failure(location, submission, measured):
    if (
        submission.get("status") == "error"
        or measured.get("exit_code")
        or measured.get("timeout")
    ):
        return True
    issues = submission.get("issues", [])
    if any(
        re.match(r"^[A-Za-z]+Error:", str(issue))
        or "worker failed" in str(issue).lower()
        for issue in issues
    ):
        return True
    for path in (
        location / "output/model-calls.json",
        location / "output/bundle/draft-workspace/model-calls.json",
    ):
        if path.exists() and any(
            row.get("error") for row in json.loads(path.read_text())
        ):
            return True
    return False


def score(packet, out):
    import verifier

    validate(packet)
    validate(out, "sealed-outputs.json")
    if environment() != json.loads((packet / "environment.json").read_text()):
        raise ValueError("Grading environment changed")
    protocol = json.loads((packet / "protocol.json").read_text())
    gold = {
        row["id"]: row
        for row in json.loads((packet / "evaluation-only.json").read_text())
    }
    schedule = json.loads((packet / "schedule.json").read_text())
    rows = []
    for job in schedule:
        location = out / "jobs" / f"{job['repetition']}-{job['id']}--{job['arm']}"
        submission = json.loads((location / "output/submission.json").read_text())
        measured = json.loads((location / "execution.json").read_text())
        expected = gold[job["id"]]
        released = submission["status"] == "ready"
        probes, comparison, error = [], None, None
        correct = False
        execution_failed = execution_failure(location, submission, measured)
        if released and expected["expected_status"] == "ready":
            try:
                for case in expected["cases"]:
                    actual = verifier.replay(submission["policy"], case)
                    probes.append(
                        {
                            "name": case["name"],
                            "expected_allow": case["expected_allow"],
                            "actual_allow": actual,
                            "passed": actual == case["expected_allow"],
                        }
                    )
                comparison = verifier.verify(
                    submission["form"],
                    expected["reference"],
                    submission["policy"],
                    "independently authored sealed acceptance specification; grading only",
                )
                correct = (
                    bool(probes)
                    and all(row["passed"] for row in probes)
                    and comparison["status"] == "checks_passed_in_scope"
                )
            except Exception as problem:  # noqa: BLE001 -- grading errors are never successful denials.
                error = str(problem)
        requirements_path = location / "output/bundle/requirements.json"
        declared_unsupported = (
            (json.loads(requirements_path.read_text()).get("status") == "unsupported")
            if requirements_path.exists()
            else False
        )
        control_ok = (
            not released
            and not execution_failed
            and (
                (
                    expected["expected_status"] == "needs_clarification"
                    and submission["status"] == "needs_clarification"
                )
                or (
                    expected["expected_status"] == "unsupported"
                    and submission["status"] in ("unsupported", "needs_review")
                    and (job["arm"] != "full_engine" or declared_unsupported)
                )
            )
        )
        rows.append(
            {
                **job,
                "expected_status": expected["expected_status"],
                "status": submission["status"],
                "released": released,
                "correct_release": correct,
                "appropriate_triage": control_ok,
                "execution_error": execution_failed or error is not None,
                "grading_error": error,
                "probes": probes,
                "verification": comparison,
                "chat_calls": submission.get("chat_calls"),
                "generated_tokens": submission.get("generated_tokens"),
                "seconds": submission.get("seconds", measured["wall_seconds"]),
                "memory": {
                    key: measured.get(key)
                    for key in (
                        "worker_family_rss_kib",
                        "ollama_rss_kib",
                        "rss_samples",
                    )
                },
            }
        )
    summary = {"protocol": protocol, "arms": {}}
    for arm in ARMS:
        selected = [row for row in rows if row["arm"] == arm]
        ready_ids = [
            key for key, value in gold.items() if value["expected_status"] == "ready"
        ]
        control_ids = [key for key in gold if key not in ready_ids]
        stable = sum(
            all(row["correct_release"] for row in selected if row["id"] == key)
            for key in ready_ids
        )
        stable_controls = sum(
            all(row["appropriate_triage"] for row in selected if row["id"] == key)
            for key in control_ids
        )
        incorrect = sum(
            row["released"] and not row["correct_release"] for row in selected
        )
        errors = sum(row["execution_error"] for row in selected)
        probes = [probe for row in selected for probe in row["probes"]]
        gates = {
            "no_incorrect_releases": incorrect == 0,
            "ready_case_reliability": stable / len(ready_ids) >= 0.90,
            "appropriate_control_triage": stable_controls / len(control_ids) >= 0.90,
            "no_execution_errors": errors == 0,
        }
        summary["arms"][arm] = {
            "submissions": len(selected),
            "resolvable_submissions": len(ready_ids) * 3,
            "correct_releases": sum(row["correct_release"] for row in selected),
            "incorrect_releases": incorrect,
            "withheld": sum(not row["released"] for row in selected),
            "execution_errors": errors,
            "ready_cases_correct_every_repeat": stable,
            "unique_ready_cases": len(ready_ids),
            "controls_appropriately_triaged_every_repeat": stable_controls,
            "unique_control_cases": len(control_ids),
            "executed_probes": len(probes),
            "false_allows": sum(
                p["actual_allow"] and not p["expected_allow"] for p in probes
            ),
            "false_blocks": sum(
                not p["actual_allow"] and p["expected_allow"] for p in probes
            ),
            "chat_calls": sum(row["chat_calls"] or 0 for row in selected),
            "generated_tokens": sum(row["generated_tokens"] or 0 for row in selected),
            "latency_all_seconds": distribution([row["seconds"] for row in selected]),
            "latency_correct_release_seconds": distribution(
                [row["seconds"] for row in selected if row["correct_release"]]
            ),
            "worker_family_peak_rss_kib": distribution(
                [row["memory"]["worker_family_rss_kib"] for row in selected]
            ),
            "ollama_peak_rss_kib": distribution(
                [row["memory"]["ollama_rss_kib"] for row in selected]
            ),
            "gates": gates,
            "pilot_gate_passed": all(gates.values()),
        }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", summary)
    report = [
        "# Blind synthetic acceptance",
        "",
        protocol["independence"],
        "",
        protocol["sampling"],
        "",
        "The current implementation and labels were frozen before inference. Failed or withheld cases were not rewritten to improve this result.",
        "",
        "| Metric | Retrieval + validation | Full engine |",
        "|---|---:|---:|",
    ]
    for key in (
        "correct_releases",
        "incorrect_releases",
        "withheld",
        "ready_cases_correct_every_repeat",
        "controls_appropriately_triaged_every_repeat",
        "false_allows",
        "false_blocks",
        "execution_errors",
        "pilot_gate_passed",
    ):
        report.append(
            f"| {key.replace('_', ' ')} | {summary['arms'][ARMS[0]][key]} | {summary['arms'][ARMS[1]][key]} |"
        )
    report += [
        "",
        "There are 24 distinct resolvable rules and 12 controls. Repeats are not independent new rules; withheld policies are never scored as successful denials.",
        "",
        "## Per-case outcomes",
        "",
        "| Case | Expected | Baseline correct / released | Engine correct / released |",
        "|---|---|---|---|",
    ]
    for key, expected in gold.items():
        cells = []
        for arm in ARMS:
            selected = [row for row in rows if row["id"] == key and row["arm"] == arm]
            cells.append(
                f"{sum(row['correct_release'] for row in selected)}/3 correct; {sum(row['released'] for row in selected)}/3 released; "
                + ", ".join(sorted({row["status"] for row in selected}))
            )
        report.append(
            f"| {key} | {expected['expected_status']} | {cells[0]} | {cells[1]} |"
        )
    report += [
        "",
        "## Resource measurements",
        "",
        protocol["latency"],
        "",
        protocol["memory"],
        "",
        "Detailed distributions and raw per-run peaks are in summary.json and scorecards.json. This does not establish an 8 GB device budget or production latency.",
        "",
        "## Decision",
        "",
        "Full-engine pilot gate: "
        + (
            "PASS"
            if summary["arms"]["full_engine"]["pilot_gate_passed"]
            else "NOT MET — restrict any demo to the explicitly supported scope; do not claim general natural-language reliability."
        ),
        "",
        "This is not an AWS service comparison or proof of unrestricted intent correctness.",
    ]
    (out / "REPORT.md").write_text("\n".join(report) + "\n")
    write(
        out / "manifest.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file() and p != out / "manifest.json"
        },
    )
    return summary["arms"]


if __name__ == "__main__":

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "score"))
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--frozen", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        if args.fixtures is None or args.frozen is None:
            parser.error("prepare requires --fixtures and --frozen")
        value = prepare(args.fixtures, args.frozen, args.packet)
    else:
        if args.out is None:
            parser.error("run/score require --out")
        value = (
            run(args.packet, args.out)
            if args.command == "run"
            else score(args.packet, args.out)
        )
    print(json.dumps(value, indent=2))
