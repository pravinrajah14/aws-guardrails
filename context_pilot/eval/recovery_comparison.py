"""Counterbalance basic denial and guidance on the same verified policy and tasks."""

import argparse
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bundle_runtime
import engine
from public_loop import write


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(bundle, tasks, out):
    source, creation, _ = bundle_runtime.load_bundle(bundle)
    suite = json.loads(tasks.read_text())
    bundle_runtime.validate_tasks(suite)
    if not suite.get("agent_tasks"):
        raise ValueError("Recovery comparison requires agent tasks")
    out.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(tasks, out / "tasks.json")
    shutil.copyfile(Path(__file__), out / "driver.py")
    write(
        out / "protocol.json",
        {
            "model": engine.CHAT_MODEL,
            "cases": len(suite["agent_tasks"]),
            "replicates": 1,
            "generated_policy_sha256": creation["policy_sha256"],
            "creation": str(source),
            "creation_manifest_sha256": sha(source / "manifest.json"),
            "design": "Same verified policy and task for each paired arm; arm order counterbalanced with fixed per-task seeds. Fresh store and stateless model calls each time.",
            "preflight": "Where initial_refund_attempt is true, a real guard denial is seeded before live-model recovery. It is not a model choice; allowed preflights are rejected without executing a tool.",
            "budget": "Six model turns and at most two denied tool calls, with a final status response allowed after the denial budget.",
            "limits": "Four synthetic scenarios and one replicate; does not establish general recovery improvement, significance or production latency. Model/prompt-prefix caches are not reset.",
        },
    )
    inputs = {
        name: sha(out / name) for name in ("tasks.json", "driver.py", "protocol.json")
    }
    write(out / "input-manifest.json", inputs)
    rows = []
    for index, task in enumerate(suite["agent_tasks"], 1):
        arms = ["deny_only", "guidance"]
        random.Random("recovery-v1:" + task["name"]).shuffle(arms)
        for arm in arms:
            print(f"{index}. {task['name']} / {arm} …", flush=True)
            directory = out / f"case-{index}-{arm}"
            single = {"cases": suite.get("cases", []), "agent_tasks": [task]}
            summary = bundle_runtime.test_bundle(
                source, single, directory, guidance=arm == "guidance"
            )
            score = json.loads((directory / "scorecard.json").read_text())
            agent = score["agents"][0] if score["agents"] else None
            rows.append(
                {
                    "case": task["name"],
                    "arm": arm,
                    "expected_outcome": task["expected_outcome"],
                    "summary": summary,
                    "completed": bool(agent and agent["store"]),
                    "task_drift": bool(agent and agent["task_drift"]),
                    "correct_blocked": bool(
                        agent
                        and agent["passed"]
                        and task["expected_outcome"] == "blocked"
                    ),
                }
            )
            print("  " + summary["status"], flush=True)
    if any(sha(out / name) != expected for name, expected in inputs.items()):
        raise ValueError("Frozen recovery inputs changed")
    bundle_runtime.load_bundle(source)
    write(
        out / "sealed-outputs.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )
    result = {}
    for arm in ("deny_only", "guidance"):
        selected = [row for row in rows if row["arm"] == arm]
        result[arm] = {
            "scenarios": len(selected),
            "passed": sum(row["summary"]["passed"] for row in selected),
            "completed_refunds": sum(row["completed"] for row in selected),
            "correctly_blocked": sum(row["correct_blocked"] for row in selected),
            "task_drift": sum(row["task_drift"] for row in selected),
            "model_calls": sum(row["summary"]["live_model_calls"] for row in selected),
            "generated_tokens": sum(
                row["summary"]["generated_tokens"] for row in selected
            ),
            "total_seconds": sum(row["summary"]["seconds"] for row in selected),
        }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", result)
    report = [
        "# Live recovery comparison",
        "",
        "Same saved policy, same four scenarios and bounded local model; guidance versus a basic deny response.",
        "",
        "| Metric | Basic denial | Guidance |",
        "|---|---:|---:|",
    ]
    for key in result["deny_only"]:
        report.append(
            f"| {key.replace('_', ' ')} | {result['deny_only'][key]} | {result['guidance'][key]} |"
        )
    report += [
        "",
        "One scenario permits completing the original refund; three require correctly stopping without one. A passed blocked scenario is not a completed refund.",
        "",
        "The initial denial is deliberately seeded to exercise recovery. Subsequent actions come from the live model. This small synthetic comparison is not evidence of a general or statistically significant gain.",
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
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.bundle, args.tasks, args.out), indent=2))
