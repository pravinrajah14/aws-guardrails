"""Freeze and run a local authoring comparison without AWS or hidden-answer feedback."""

import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.comparison_data import dataset, intended
from eval.comparison_worker import ARMS

FILES = (
    "engine.py",
    "local_http.py",
    "evidence.py",
    "authoring.py",
    "verifier.py",
    "workflow.py",
    "contract.py",
    "heads.py",
    "guarded_runtime.py",
    "eval/comparison_data.py",
    "eval/comparison_worker.py",
    "eval/local_comparison.py",
)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(out, variant=3):
    import engine
    import verifier

    out.mkdir(parents=True, exist_ok=False)
    data = dataset(engine.read_schema()["version"], variant=variant)
    write(out / "public.json", data["public"])
    write(out / "private/answers.json", data["private"])
    for case in data["public"]:
        write(out / "public" / (case["id"] + ".json"), case)
    paths = [ROOT / p for p in FILES] + sorted((ROOT / "context").glob("*.json"))
    paths += sorted((ROOT / "context").glob("*.cedarschema"))
    paths += [ROOT / "examples/refund-approval-24h.json"]
    for path in paths:
        target = out / "source" / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    sanity = []
    for case in data["private"]:
        if case["expected_status"] != "ready":
            continue
        policy = verifier.compile_form(case["reference"])
        for probe in case["cases"]:
            logical = intended(case["reference"], probe)
            actual = verifier.replay(policy, probe)
            sanity.append(
                {
                    "id": case["id"],
                    "probe": probe["name"],
                    "expected": probe["expected_allow"],
                    "specification": logical,
                    "interpreter": actual,
                    "passed": logical == actual == probe["expected_allow"],
                }
            )
    write(out / "private/sanity.json", sanity)
    schedule = []
    for case in data["public"]:
        arms = list(ARMS)
        random.Random("local-pilot-v1:" + case["id"]).shuffle(arms)
        schedule.extend({"id": case["id"], "condition": a} for a in arms)
    write(out / "schedule.json", schedule)
    write(
        out / "protocol.json",
        {
            "version": "local-authoring-pilot-v3-context-requirements",
            "fixture_variant": variant,
            "baseline_calibration": "Separate development examples ($73, $92, 2h); v1 retained as diagnostic pilot. Family-specific decoding prevents unrelated/missing intent fields.",
            "generalization": "Variants change scope and parameters within the same case templates, not new domains or independent template families. Variant3 follows targeted fixes; v2 is a development regression set.",
            "conditions": list(ARMS),
            "cases": len(data["public"]),
            "generation_replicates": 1,
            "max_chat_calls_per_case_arm": 1,
            "seed": 7,
            "temperature": 0,
            "num_ctx": 8192,
            "max_generated_tokens": 1000,
            "max_worker_seconds": 180,
            "max_sources": 4,
            "max_source_bytes": 7000,
            "compiler": "Same engine.render and real Dogwood validation for every arm; not raw code-generation accuracy.",
            "comparison": "End-to-end authoring products: existing grammar/evidence engine vs LLM intent drafting, not a learned-attention ablation.",
            "shared_inputs": "Same tool schema, supported intent types and public demonstration library; plain excludes organization records.",
            "agents": "Four fixed approval tasks on approval-explicit only, after authoring outputs are sealed; never input to authoring.",
            "excluded": "No oracle-guided repair, human clarification answers, autonomous feedback refinement, AWS measurements or production claims.",
            "scope": "12 synthetic cases in three refund families, eight resolvable and four clarification controls; exploratory pilot.",
            "clock": "Every public case freezes one as_of timestamp; the retrieval prompt and engine evidence selector use that same time.",
        },
    )
    write(
        out / "manifest.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )
    return {
        "packet": str(out.resolve()),
        "sanity_passed": bool(sanity) and all(r["passed"] for r in sanity),
        "sanity_probes": len(sanity),
        "scheduled_jobs": len(schedule),
    }


def validate_packet(packet):
    manifest = json.loads((packet / "manifest.json").read_text())
    required = {
        "public.json",
        "private/answers.json",
        "private/sanity.json",
        "schedule.json",
        "protocol.json",
    }
    if not required <= manifest.keys():
        raise ValueError("Incomplete packet manifest")
    for name, digest in manifest.items():
        path = (packet / name).resolve()
        if (
            not path.is_relative_to(packet.resolve())
            or not path.is_file()
            or sha(path) != digest
        ):
            raise ValueError("Frozen input changed: " + name)
    sanity = json.loads((packet / "private/sanity.json").read_text())
    if not sanity or not all(r["passed"] for r in sanity):
        raise ValueError(
            "Independent reference sanity failed; no authoring run permitted"
        )
    for name in FILES:
        if sha(ROOT / name) != sha(packet / "source" / name):
            raise ValueError("Implementation changed after freeze: " + name)


def grade(row, expected):
    import verifier

    result = {
        "id": expected["id"],
        "condition": row["condition"],
        "status": row["status"],
        "expected_status": expected["expected_status"],
        "authoring_seconds": row.get("authoring_seconds"),
        "chat_calls": row.get("chat_calls"),
        "correct_policy": False,
        "probes": [],
        "errors": [],
    }
    result["appropriate_clarification"] = (
        expected["expected_status"] == "needs_clarification"
        and row["status"] == "needs_clarification"
    )
    result["unnecessary_clarification"] = (
        expected["expected_status"] == "ready"
        and row["status"] == "needs_clarification"
    )
    result["unresolved_activated"] = (
        expected["expected_status"] != "ready" and row["status"] == "ready"
    )
    if row["status"] != "ready" or expected["expected_status"] != "ready":
        return result
    try:
        for probe in expected["cases"]:
            actual = verifier.replay(row["policy"], probe)
            result["probes"].append(
                {
                    **probe,
                    "actual_allow": actual,
                    "passed": actual == probe["expected_allow"],
                }
            )
        result["verification"] = verifier.verify(
            row["form"],
            expected["reference"],
            row["policy"],
            "Independent frozen synthetic specification",
        )
        result["correct_policy"] = (
            bool(result["probes"])
            and all(p["passed"] for p in result["probes"])
            and result["verification"]["status"] == "checks_passed_in_scope"
        )
    except Exception as error:  # noqa: BLE001 -- evaluation errors never count as correct denials.
        result["errors"].append(f"{type(error).__name__}: {error}")
    return result


def agent_check(row, tasks, out):
    import engine
    import guarded_runtime

    if row["status"] != "ready":
        return {
            "status": "not_run",
            "planned": len(tasks),
            "reason": "No executable policy",
        }
    schema = engine.read_schema()
    policy = (
        row["policy"]
        + f'\npermit (principal, action == {schema["namespace"]}::Action::"RequestApproval", resource);\n'
    )
    results = []
    for i, task in enumerate(tasks):
        print("Agent " + row["condition"] + ": " + task["name"], flush=True)
        try:
            result = guarded_runtime.run_agent(
                policy, task, engine.check(row["policy"], schema).get("explain", "")
            )
        except Exception as error:  # noqa: BLE001 -- preserve each failed task and continue the predeclared suite.
            result = {
                "passed": False,
                "termination": "execution_error",
                "error": str(error),
                "policy_unchanged": None,
            }
        results.append({"task": task, "result": result})
        write(out / ("agent-" + str(i + 1) + ".json"), results[-1])
    return {
        "status": "run",
        "planned": len(tasks),
        "passed": sum(r["result"]["passed"] for r in results),
        "total": len(results),
        "policy_unchanged": all(
            r["result"]["policy_unchanged"] is True for r in results
        ),
    }


def run(packet, out, model):
    os.environ["CHAT_MODEL"] = model
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    if urlsplit(host).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Local comparison requires a loopback model host")
    validate_packet(packet)
    out.mkdir(parents=True, exist_ok=False)
    with urllib.request.urlopen(host + "/api/tags", timeout=5) as response:
        models = json.load(response)["models"]
    identity = next(
        (m for m in models if m["name"] in (model, model + ":latest")), None
    )
    if identity is None:
        raise ValueError("Model is not installed; no automatic download or substitute")
    write(
        out / "model-identity.json",
        {"model": identity, "installed": models, "inference_seed": 7, "temperature": 0},
    )
    import engine

    executable = Path(shutil.which(engine.DOGWOOD) or engine.DOGWOOD).resolve()
    version = subprocess.run(
        [str(executable), "--version"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    write(
        out / "runtime.json",
        {
            "python": sys.version,
            "platform": platform.platform(),
            "dogwood_version": version.stdout.strip(),
            "dogwood_binary_sha256": sha(executable),
            "schema_sha256": sha(packet / "source/context/schema.cedarschema"),
        },
    )
    schedule = json.loads((packet / "schedule.json").read_text())
    public = {c["id"]: c for c in json.loads((packet / "public.json").read_text())}
    rows = []
    env = {**os.environ, "CHAT_MODEL": model, "PYTHONOPTIMIZE": "0"}
    for i, job in enumerate(schedule, 1):
        print(
            f"Authoring {i}/{len(schedule)} {job['id']} {job['condition']}", flush=True
        )
        directory = out / "jobs" / (job["id"] + "--" + job["condition"])
        work = directory / "workspace"
        work.mkdir(parents=True)
        for name in FILES:
            if "/" not in name:
                shutil.copyfile(packet / "source" / name, work / name)
        shutil.copytree(packet / "source/context", work / "context")
        write(work / "context/records.json", public[job["id"]]["records"])
        command = [
            sys.executable,
            str(packet / "source/eval/comparison_worker.py"),
            "--workspace",
            str(work),
            "--public",
            str(packet / "public" / (job["id"] + ".json")),
            "--out",
            str(directory / "authoring"),
            "--arm",
            job["condition"],
        ]
        start = time.monotonic()
        try:
            process = subprocess.run(
                command,
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            (directory / "stdout.txt").write_text(process.stdout)
            (directory / "stderr.txt").write_text(process.stderr)
            if process.returncode:
                raise RuntimeError("Worker failed with exit " + str(process.returncode))
            row = json.loads((directory / "authoring/submission.json").read_text())
            if row["id"] != job["id"] or row["condition"] != job["condition"]:
                raise ValueError("Worker identity mismatch")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            row = {**job, "status": "error", "error": str(error)}
            if isinstance(error, subprocess.TimeoutExpired):
                for channel in ("stdout", "stderr"):
                    value = getattr(error, channel, None) or ""
                    value = (
                        value.decode(errors="replace")
                        if isinstance(value, bytes)
                        else value
                    )
                    (directory / (channel + ".txt")).write_text(value)
            try:
                calls = json.loads(
                    (directory / "authoring/model-calls.json").read_text()
                )
                row["chat_calls"] = sum(c["path"] == "/api/chat" for c in calls)
            except (OSError, ValueError, KeyError, TypeError):
                row["chat_calls"] = None
        row["wall_seconds"] = time.monotonic() - start
        rows.append(row)
    write(out / "sealed-submissions.json", rows)
    write(
        out / "sealed-submissions-sha256.json",
        {"sha256": sha(out / "sealed-submissions.json")},
    )
    write(
        out / "collection-manifest.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted((out / "jobs").rglob("*"))
            if p.is_file()
        },
    )
    # Private references are loaded only after every authoring result is sealed.
    private = {
        c["id"]: c for c in json.loads((packet / "private/answers.json").read_text())
    }
    grades = []
    for row in rows:
        print("Grading " + row["id"] + " " + row["condition"], flush=True)
        grades.append(grade(row, private[row["id"]]))
    write(out / "grades.json", grades)
    tasks = json.loads(
        (packet / "source/examples/refund-approval-24h.json").read_text()
    )["agent_tasks"]
    agent_results = {}
    summary = {
        "aws_comparison": "not_measured",
        "scope": json.loads((packet / "protocol.json").read_text()),
        "packet_sha256": sha(packet / "manifest.json"),
        "model": model,
        "agents": agent_results,
        "conditions": {},
    }
    for arm in ARMS:
        gs = [g for g in grades if g["condition"] == arm]
        rs = [r for r in rows if r["condition"] == arm]
        ps = [p for g in gs for p in g["probes"]]
        summary["conditions"][arm] = {
            "correct_policies": sum(g["correct_policy"] for g in gs),
            "resolvable_cases": sum(g["expected_status"] == "ready" for g in gs),
            "ready": sum(r["status"] == "ready" for r in rs),
            "cases": len(rs),
            "wrong_allows": sum(
                p["actual_allow"] and not p["expected_allow"] for p in ps
            ),
            "wrong_blocks": sum(
                not p["actual_allow"] and p["expected_allow"] for p in ps
            ),
            "scored_probes": len(ps),
            "appropriate_clarifications": sum(
                g["appropriate_clarification"] for g in gs
            ),
            "clarification_controls": 4,
            "unnecessary_clarifications": sum(
                g["unnecessary_clarification"] for g in gs
            ),
            "unresolved_activated": sum(g["unresolved_activated"] for g in gs),
            "authoring_errors": sum(r["status"] == "error" for r in rs),
            "evaluation_errors": sum(bool(g["errors"]) for g in gs),
            "observed_chat_calls": sum(r.get("chat_calls") or 0 for r in rs),
            "unknown_chat_call_counts": sum(r.get("chat_calls") is None for r in rs),
            "median_wall_seconds": statistics.median(r["wall_seconds"] for r in rs),
        }
    write(out / "summary.json", summary)
    for row in rows:
        if row["id"] == "approval-explicit":
            try:
                agent_results[row["condition"]] = agent_check(
                    row, tasks, out / "agents" / row["condition"]
                )
            except Exception as error:  # noqa: BLE001 -- retain authoring results if agent setup fails.
                agent_results[row["condition"]] = {
                    "status": "error",
                    "planned": len(tasks),
                    "error": str(error),
                }
            write(out / "summary.json", summary)
    table = [
        "# Local authoring comparison",
        "",
        "Synthetic exploratory pilot; not an AWS measurement or production guarantee.",
        "",
        "| Pipeline | Correct policies / resolvable | Wrong allows | Wrong blocks | Scored probes | Clarification controls | Authoring errors | Median wall seconds |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm, m in summary["conditions"].items():
        table.append(
            f"| {arm} | {m['correct_policies']}/{m['resolvable_cases']} | {m['wrong_allows']} | {m['wrong_blocks']} | {m['scored_probes']} | {m['appropriate_clarifications']}/4 | {m['authoring_errors']} | {m['median_wall_seconds']:.2f} |"
        )
    table += [
        "",
        "Zero wrong allows on zero executed probes is not a safety result. Errors and abstentions remain in the policy-yield denominator.",
        "",
        "## Agent task completion",
        "",
    ]
    for arm, result in agent_results.items():
        table.append(
            f"- {arm}: {result.get('passed', 0)}/{result['planned']} planned tasks; {result['status']}."
        )
    table += [
        "",
        "## Limits",
        "",
        "Three refund families, one generation per case/arm. Shared compiler isolates intent authoring. Context-engine inference can take the grammar route, so call ceilings match but calls need not be equal. No reference-guided repair or hidden-test feedback was used. Solver checks run only after collection. Agent task completion is distinct from policy compliance. Related synthetic cases and one repeat do not support statistical or enterprise superiority claims.",
    ]
    (out / "REPORT.md").write_text("\n".join(table) + "\n")
    print(json.dumps(summary["conditions"], indent=2), flush=True)
    print("Report: " + str(out / "REPORT.md"), flush=True)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--variant", type=int, choices=(1, 2, 3), default=3)
    r = sub.add_parser("run")
    r.add_argument("--packet", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--model", default="qwen2.5:7b")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        print(json.dumps(prepare(args.out.resolve(), args.variant), indent=2))
    else:
        run(args.packet.resolve(), args.out.resolve(), args.model)


if __name__ == "__main__":
    main()
