"""Run standalone component checks and optional genuine local-model smoke tests."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def phase(name, command, out, timeout=900, *, with_model=False):
    print(name + " …", flush=True)
    start = time.monotonic()
    environment = {**os.environ, "PYTHONOPTIMIZE": "0"}
    if not with_model:
        environment["OLLAMA_HOST"] = "http://localhost:11434"
    try:
        result = subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=environment,
        )
        code, stdout, stderr = result.returncode, result.stdout, result.stderr
    except (subprocess.TimeoutExpired, OSError) as error:
        stdout = getattr(error, "stdout", None) or ""
        stderr = getattr(error, "stderr", None) or ""
        stdout = (
            stdout.decode(errors="replace") if isinstance(stdout, bytes) else stdout
        )
        stderr = (
            stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
        )
        code, stderr = 1, stderr + "\n" + str(error)
    (out / (name + ".stdout.txt")).write_text(stdout)
    (out / (name + ".stderr.txt")).write_text(stderr)
    row = {
        "name": name,
        "passed": code == 0,
        "exit_code": code,
        "seconds": round(time.monotonic() - start, 3),
    }
    print(name + ": " + ("PASS" if row["passed"] else "FAIL"), flush=True)
    return row, stdout


def evidence_checks(metrics, with_model):
    problems = []
    for total, passed in (
        ("evidence_cases", "new_evidence_checks_passed"),
        ("behavioral_probes", "behavioral_probes_passed"),
    ):
        if (
            type(metrics.get(total)) is not int
            or metrics[total] <= 0
            or metrics.get(passed) != metrics[total]
        ):
            problems.append("Incomplete or failing " + total)
    if not metrics.get("latency", {}).get("solver_question", {}).get("n", 0):
        problems.append("No solver questions exercised")
    if with_model:
        models = metrics.get("model_smoke_tests", [])
        if not models or any(
            r.get("model_called") is not True
            or r.get("status") != "draft_ready"
            or r.get("form_matches") is not True
            or type(r.get("probes")) is not int
            or r["probes"] <= 0
            or r.get("probes_passed") != r["probes"]
            for r in models
        ):
            problems.append(
                "Real model authoring with nonempty passing probes required"
            )
    return {"passed": not problems, "problems": problems}


def source_changes(hashes):
    changed = []
    for name, digest in hashes.items():
        try:
            current = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        except OSError:
            current = None
        if current != digest:
            changed.append(name)
    return changed


def live_pipeline(out):
    import authoring
    import engine
    import guarded_runtime
    import verifier

    directory = out / "live-pipeline"
    directory.mkdir()
    suite = json.loads((ROOT / "examples/refund-approval-24h.json").read_text())
    service = authoring.AuthoringService(directory / "authoring")
    draft = service.start("Only refund if a manager approved it recently.")
    write(directory / "draft.json", draft)
    if draft["status"] != "draft_ready":
        raise ValueError("Default authoring did not produce an executable policy")
    policy = draft["policy"]
    (directory / "policy.dw").write_text(policy)
    scripted = []
    for case in suite["cases"]:
        actual = verifier.replay(
            policy, {"history": case["history"], "request": case["request"]}
        )
        scripted.append(
            {**case, "actual_allow": actual, "passed": actual == case["expected_allow"]}
        )
    write(directory / "scripted.json", scripted)
    verification = verifier.verify(
        draft["form"], suite["reference_form"], policy, suite["authority"]
    )
    write(directory / "verification.json", verification)
    schema = engine.read_schema()
    enforced = (
        policy
        + f'\npermit (principal, action == {schema["namespace"]}::Action::"RequestApproval", resource);\n'
    )
    (directory / "enforced.dw").write_text(enforced)
    explanation = engine.check(policy, schema).get("explain", "")
    agents = []
    for index, task in enumerate(suite["agent_tasks"]):
        print("Live local agent: " + task["name"], flush=True)
        result = guarded_runtime.run_agent(enforced, task, explanation)
        agents.append({"task": task, "result": result})
        write(directory / f"agent-{index + 1}.json", agents[-1])
        print("Agent result: " + ("PASS" if result["passed"] else "FAIL"), flush=True)
    result = {
        "passed": bool(scripted)
        and all(c["passed"] for c in scripted)
        and verification["status"] == "checks_passed_in_scope"
        and len(agents) == len(suite["agent_tasks"]) > 0
        and all(a["result"]["passed"] for a in agents),
        "scripted_passed": sum(c["passed"] for c in scripted),
        "scripted_total": len(scripted),
        "agent_passed": sum(a["result"]["passed"] for a in agents),
        "agent_total": len(agents),
        "verification_status": verification["status"],
        "model": engine.CHAT_MODEL,
        "policy_sha256": hashlib.sha256(policy.encode()).hexdigest(),
        "agent_implementation": "genuine local model; no injected planner or fallback",
    }
    write(directory / "summary.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-model", action="store_true")
    args = parser.parse_args(argv)
    host = urlsplit(os.environ.get("OLLAMA_HOST", "http://localhost:11434"))
    if args.with_model and (
        host.scheme not in ("http", "https")
        or host.hostname
        not in (
            "localhost",
            "127.0.0.1",
            "::1",
        )
    ):
        parser.error("standalone validation requires a loopback Ollama host")
    stamp = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-"
        + uuid.uuid4().hex[:8]
    )
    out = ROOT / "eval/standalone" / stamp
    out.mkdir(parents=True)
    paths = [
        ROOT / name
        for name in (
            "engine.py",
            "evidence.py",
            "authoring.py",
            "verifier.py",
            "workflow.py",
            "contract.py",
            "heads.py",
            "guarded_runtime.py",
            "policy_cli.py",
            "public_loop.py",
            "public_requirements.py",
            "bundle_runtime.py",
            "model_audit.py",
            "local_http.py",
            "pilot_server.py",
            "pilot_checks.py",
            "pilot",
            "setup-pilot",
            "eval/acceptance.py",
            "tools/package_pilot.py",
            "tools/verify_pilot_install.py",
            "tools/verify_pilot_http.py",
            "static/pilot.html",
            "static/pilot.js",
            "static/pilot.css",
            "verify-policy",
            "eval/public_loop_acceptance.py",
            "eval/end_to_end.py",
            "eval/end_to_end_worker.py",
            "eval/end_to_end_data.py",
            "eval/recovery_comparison.py",
            "eval/comparison_worker.py",
            "eval/comparison_data.py",
            "eval/standalone_validation.py",
            "eval/validate_authoring.py",
            "eval/2026-10-29-evidence/legacy_heads.py",
            "static/app.js",
            "static/workflow.js",
        )
    ]
    paths += sorted((ROOT / "context").glob("*.json"))
    paths += sorted((ROOT / "context").glob("*.cedarschema"))
    paths += sorted((ROOT / "examples").glob("*.json"))
    paths += sorted((ROOT / "public_loop_examples").glob("*.json"))
    paths += sorted(ROOT.glob("test_*.py"))
    hashes = {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in paths
    }
    for path in paths:
        target = out / "source" / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    print("Artifacts: " + str(out), flush=True)
    summary = {
        "aws_required": False,
        "aws_called": False,
        "cloud_credentials_required": False,
        "model_checks_requested": args.with_model,
        "phases": [],
        "live_pipeline": {"status": "not_run"},
        "aws_comparison": "not_measured",
        "controlled_plain_vs_retrieval_benchmark": "not_run",
        "limits": [
            "Synthetic fixtures and finite solver bounds, not general correctness or enterprise readiness.",
            "Evidence ablation compares historical settlement with current eligibility checks, not AWS.",
            "Injected-agent unit tests are separate from genuine local-model smoke tests.",
        ],
    }
    tests = [
        sys.executable,
        "-m",
        "unittest",
        "test_console",
        "test_evidence",
        "test_authoring",
        "test_contract",
        "test_workflow",
        "test_standalone_validation",
        "test_local_comparison",
        "test_context_requirements",
        "test_public_loop",
        "test_bundle_runtime",
        "test_end_to_end",
        "test_pilot",
        "test_acceptance_harness",
        "test_typed_intent",
        "test_literal_slots",
        "test_approval_comparison",
        "-v",
    ]
    for name, command in [
        ("regressions", tests),
        ("ui-authoring", ["node", "--check", "static/app.js"]),
        ("ui-verification", ["node", "--check", "static/workflow.js"]),
        ("ui-pilot", ["node", "--check", "static/pilot.js"]),
    ]:
        result, _ = phase(name, command, out)
        summary["phases"].append(result)
    command = [sys.executable, "eval/validate_authoring.py"] + (
        ["--with-model"] if args.with_model else []
    )
    result, stdout = phase(
        "evidence-solver-model", command, out, with_model=args.with_model
    )
    summary["phases"].append(result)
    summary["evidence_validation"] = {
        "passed": False,
        "problems": ["Evidence report missing"],
    }
    try:
        saved = [line[7:] for line in stdout.splitlines() if line.startswith("Saved: ")]
        if saved:
            path = Path(saved[-1]).resolve()
            if not path.is_relative_to(ROOT / "eval/2026-10-29-evidence"):
                raise ValueError(
                    "Evidence report is outside the evaluator output directory"
                )
            summary["evidence_report"] = str(path)
            summary["evidence_metrics"] = json.loads(
                (path / "summary.json").read_text()
            )
            summary["evidence_validation"] = evidence_checks(
                summary["evidence_metrics"], args.with_model
            )
    except (OSError, ValueError, TypeError, AttributeError) as error:
        summary["evidence_validation"] = {"passed": False, "problems": [str(error)]}
    if args.with_model:
        try:
            summary["live_pipeline"] = live_pipeline(out)
        except Exception as error:  # noqa: BLE001 -- preserve any terminal failure in the report.
            summary["live_pipeline"] = {
                "passed": False,
                "error": f"{type(error).__name__}: {error}",
            }
    summary["source_changed_during_run"] = source_changes(hashes)
    summary["passed_requested_checks"] = (
        not summary["source_changed_during_run"]
        and summary["evidence_validation"]["passed"]
        and all(p["passed"] for p in summary["phases"])
        and (not args.with_model or summary["live_pipeline"].get("passed") is True)
    )
    summary["full_local_smoke_passed"] = (
        args.with_model and summary["passed_requested_checks"]
    )
    summary["source_sha256"] = hashes
    write(out / "summary.json", summary)
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if summary["passed_requested_checks"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
