"""Summarize completed evidence without changing policies, labels or prior results."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def load(path):
    return json.loads(path.read_text())


def summarize(acceptance, recovery, installation, ui, out):
    study = load(acceptance / "summary.json")
    rows = load(acceptance / "scorecards.json")
    runtime = load(recovery / "summary.json")
    setup, interface = load(installation / "summary.json"), load(ui / "summary.json")
    engine = study["arms"]["full_engine"]
    classifications = {}
    for row in rows:
        if (
            row["arm"] != "full_engine"
            or row["expected_status"] != "ready"
            or row["correct_release"]
        ):
            continue
        folder = (
            acceptance
            / "jobs"
            / f"{row['repetition']}-{row['id']}--full_engine/output/bundle"
        )
        requirement_file = folder / "requirements.json"
        if row["execution_error"]:
            cause = "Execution/model failure"
        elif (
            requirement_file.exists()
            and load(requirement_file).get("status") == "unsupported"
        ):
            cause = "Requirement assembler rejected the wording or semantics"
        elif (
            requirement_file.exists()
            and load(requirement_file).get("status") == "needs_clarification"
        ):
            cause = "Requirements remained unresolved"
        elif row["released"]:
            cause = "Released policy disagreed with independent specification"
        else:
            cause = "Drafting or verification remained unresolved"
        classifications.setdefault(row["id"], set()).add(cause)
    causes = Counter(cause for values in classifications.values() for cause in values)
    runtime_failures = []
    for path in sorted(recovery.glob("case-*-guidance/scorecard.json")):
        for agent in load(path)["agents"]:
            if not agent["passed"]:
                runtime_failures.append(
                    {
                        "name": agent["name"],
                        "reasons": agent["failure_reasons"],
                        "refund_records": len(agent["store"]),
                        "policy_unchanged": agent["policy_unchanged"],
                    }
                )
    constrained_demo = (
        setup["passed"]
        and interface["passed"]
        and runtime["guidance"]["passed"] == runtime["guidance"]["scenarios"]
    )
    summary = {
        "free_form_acceptance_gate_passed": engine["pilot_gate_passed"],
        "constrained_demo_checks_passed": constrained_demo,
        "scope": "constrained local demonstration"
        if not engine["pilot_gate_passed"]
        else "synthetic acceptance qualified; real users still untested",
        "authoring": study["arms"],
        "runtime": runtime,
        "remaining_recovery_failures": runtime_failures,
        "failure_categories_unique_rules": dict(causes),
        "clean_install_passed": setup["passed"],
        "ui_http_and_visual_checks_passed": interface["passed"],
        "limits": [
            "Blind AI-authored synthetic cases, not human or customer validation.",
            "Repeated runs are not new independent rules; zero errors on zero released policies is not safety evidence.",
            "No policy logic or expected labels were changed in response to the blind results.",
            "Runtime introduces new targets within four already developed approval modes; scripted component checks are development fixtures.",
        ],
    }
    out.mkdir(parents=True, exist_ok=False)
    report = [
        "# Pilot readiness",
        "",
        "## Decision",
        "",
        "General natural-language acceptance gate: **"
        + ("MET" if engine["pilot_gate_passed"] else "NOT MET")
        + "**.",
        "",
        "Constrained demonstration checks: **"
        + ("PASS" if constrained_demo else "NOT ALL PASSED")
        + "**. This is separate from qualifying free-form authoring.",
        "",
        "## Independent authoring",
        "",
        "36 distinct rules: 24 resolvable, six ambiguous and six unsupported. Each method ran three times with the same declared model configuration. All submissions were sealed before grading.",
        "",
        "| Measure | Retrieval + validation | Full engine |",
        "|---|---:|---:|",
    ]
    for key in (
        "ready_cases_correct_every_repeat",
        "unique_ready_cases",
        "incorrect_releases",
        "withheld",
        "controls_appropriately_triaged_every_repeat",
        "unique_control_cases",
        "execution_errors",
        "executed_probes",
    ):
        report.append(
            f"| {key.replace('_', ' ')} | {study['arms']['retrieval_validate'][key]} | {engine[key]} |"
        )
    report += ["", "### Policy decision errors", ""]
    for arm in ("retrieval_validate", "full_engine"):
        probes = [probe for row in rows if row["arm"] == arm for probe in row["probes"]]
        blocked = sum(not probe["expected_allow"] for probe in probes)
        allowed = sum(probe["expected_allow"] for probe in probes)
        report.append(
            f"- {arm}: "
            + (
                f"{study['arms'][arm]['false_allows']}/{blocked} expected blocks incorrectly allowed; {study['arms'][arm]['false_blocks']}/{allowed} expected allows incorrectly blocked."
                if probes
                else "No resolvable policy was released, so policy-decision error rates were not measured."
            )
        )
    report += ["", "### Where the full engine stopped", ""]
    report += [
        f"- {cause}: {count} unique resolvable rules."
        for cause, count in causes.items()
    ]
    if causes.get("Requirement assembler rejected the wording or semantics"):
        report += [
            "",
            "These cases stopped before drafting. Changing the generator model alone cannot bypass this rejection path. The next implementation decision is a broader independent requirements representation or an explicit interpretation-confirmation step. This acceptance set should then become a regression set; use new untouched cases for another acceptance claim.",
        ]
    report += [
        "",
        "## Live recovery",
        "",
        "Twelve new target/scenario combinations, paired on the same verified policy. The initial denial is seeded; later actions are selected by the real local model.",
        "",
        "| Measure | Basic denial | Guidance |",
        "|---|---:|---:|",
    ]
    for key in (
        "scenarios",
        "passed",
        "completed_refunds",
        "correctly_blocked",
        "task_drift",
        "model_calls",
    ):
        report.append(
            f"| {key.replace('_', ' ')} | {runtime['deny_only'][key]} | {runtime['guidance'][key]} |"
        )
    report += [
        "",
        "A passed blocked scenario is not a completed refund. Guidance never changes the saved policy or original task target.",
        "",
        "Remaining guidance failures: " + json.dumps(runtime_failures),
        "",
        "## Latency and memory",
        "",
    ]
    for arm, metrics in study["arms"].items():
        lat = metrics["latency_correct_release_seconds"]
        rss = metrics["ollama_peak_rss_kib"]
        report.append(
            f"- {arm}: correct-release latency n={lat['n']}, p50={lat['p50']}, p95={lat['p95']} seconds; observed Ollama summed-RSS maximum "
            + (
                f"{rss['max'] / 1024:.1f} MiB."
                if rss["max"] is not None
                else "unavailable."
            )
        )
    report += [
        "",
        "RSS is sampled and can miss transient peaks or double-count shared pages. Ollama remains resident between arms: its RSS is not a per-method incremental allocation. Model/prompt caches remain warm. This is not an 8 GB laptop qualification or production latency guarantee.",
        "",
        "## Packaging and interface",
        "",
        f"- Fresh extracted, offline Python installation: {setup['passed']}; uses the existing host Dogwood binary.",
        f"- Local HTTP checks and isolated browser screenshots: {interface['passed']}.",
        "- The UI uses the exact released bundle and shows evidence, repairs, actual guard decisions and traces.",
        "- Fixed-check-only execution never claims a live-agent pass.",
        "",
        "## Limits",
        "",
    ]
    report += ["- " + item for item in summary["limits"]]
    (out / "REPORT.md").write_text("\n".join(report) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    inputs = [
        acceptance / "summary.json",
        acceptance / "scorecards.json",
        recovery / "summary.json",
        installation / "summary.json",
        ui / "summary.json",
    ]
    (out / "input-manifest.json").write_text(
        json.dumps(
            {
                str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in inputs
            },
            indent=2,
        )
        + "\n"
    )
    return {
        "report": str((out / "REPORT.md").resolve()),
        "scope": summary["scope"],
        "free_form_gate": engine["pilot_gate_passed"],
        "constrained_demo": constrained_demo,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("acceptance", "recovery", "installation", "ui", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            summarize(
                args.acceptance, args.recovery, args.installation, args.ui, args.out
            ),
            indent=2,
        )
    )
