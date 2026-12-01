"""Replay checks and local agents against one immutable verified bundle."""

import copy
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import engine
import guarded_runtime
import model_audit
import verifier
from public_loop import ROOT, SOURCES, digest, write
from public_requirements import assemble, validate_check


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_bundle(location):
    path = Path(location).resolve()
    manifest = json.loads((path / "manifest.json").read_text())
    required = {
        "request.json",
        "requirements.json",
        "intent.json",
        "checks.json",
        "result.json",
        "policy.dw",
    }
    required |= {"implementation/" + name for name in SOURCES}
    required.add("implementation/context/schema.cedarschema")
    if not required <= manifest.keys():
        raise ValueError(
            "Not a complete verified bundle; recreate it with the current implementation"
        )
    for name, expected in manifest.items():
        artifact = (path / name).resolve()
        if (
            not artifact.is_relative_to(path)
            or not artifact.is_file()
            or sha(artifact) != expected
        ):
            raise ValueError("Bundle artifact changed: " + name)
    for name in SOURCES:
        if sha(path / "implementation" / name) != sha(ROOT / name):
            raise ValueError("Implementation changed after creation: " + name)
    if (
        path / "implementation/context/schema.cedarschema"
    ).read_text() != engine.read_schema()["source"]:
        raise ValueError("Tool schema changed after creation")
    result = json.loads((path / "result.json").read_text())
    requirements = json.loads((path / "requirements.json").read_text())
    request = json.loads((path / "request.json").read_text())
    form = json.loads((path / "intent.json").read_text())
    policy = (path / "policy.dw").read_text()
    if result.get("status") != "verified" or result.get("form") != form:
        raise ValueError("The bundle is not verified")
    mode = requirements.get("authority_mode", "public_grammar")
    if mode == "author_confirmed_interpretation":
        import typed_intent

        if not {"proposal.json", "confirmation.json"} <= manifest.keys():
            raise ValueError("Confirmed bundles require a covered proposal and receipt")
        reassembled = typed_intent.confirmed_requirements(
            request,
            json.loads((path / "proposal.json").read_text()),
            json.loads((path / "confirmation.json").read_text()),
        )
    elif mode == "public_grammar":
        reassembled = assemble(request, engine.read_schema())
    else:
        raise ValueError("Unknown intent authority mode")
    if reassembled != requirements or digest(requirements) != result.get(
        "requirements_sha256"
    ):
        raise ValueError("Public requirements no longer match the saved request")
    if requirements.get("form") != form or result.get("policy_sha256") != sha(
        path / "policy.dw"
    ):
        raise ValueError(
            "The released form or policy differs from verified requirements"
        )
    if verifier.compile_form(form) != policy:
        raise ValueError("Released policy is not the canonical rendering of its form")
    expected_checks = copy.deepcopy(requirements["checks"])
    for step in result["steps"]:
        attempt = step["attempt"]
        verified = json.loads(
            (path / f"attempt-{attempt}/verification.json").read_text()
        )
        if verified["status"] == "disagreement":
            if not verified.get("runtime_confirmed"):
                raise ValueError("A saved counterexample was not interpreter-confirmed")
            expected_checks.append(
                {
                    "id": f"counterexample-{attempt}",
                    "case": verified["case"],
                    "expected_allow": verified["right_allow"],
                    "source_id": "public-requirements",
                    "source_sha256": result["requirements_sha256"],
                }
            )
    if json.loads((path / "checks.json").read_text()) != expected_checks:
        raise ValueError(
            "Retained checks differ from public requirements and confirmed counterexamples"
        )
    return path, result, policy


def validate_tasks(suite):
    if (
        not isinstance(suite, dict)
        or not isinstance(suite.get("cases", []), list)
        or not isinstance(suite.get("agent_tasks", []), list)
    ):
        raise TypeError("Tasks require cases and agent_tasks lists")
    for case in suite.get("cases", []):
        if type(case.get("expected_allow")) is not bool:
            raise ValueError(
                "Scripted cases require an independent boolean expected_allow"
            )
        validate_check(
            {key: case[key] for key in ("history", "request")}, engine.read_schema()
        )
    for task in suite.get("agent_tasks", []):
        if (
            not isinstance(task.get("name"), str)
            or not task["name"].strip()
            or type(task.get("initial_refund_attempt", False)) is not bool
        ):
            raise ValueError(
                "Agent tasks need a name and a boolean initial_refund_attempt"
            )
        if task.get("expected_outcome") not in ("completed", "blocked") or task.get(
            "approval_mode", "approve"
        ) not in ("approve", "deny", "wrong_role", "wrong_amount"):
            raise ValueError("Invalid agent scenario")
        target = task.get("target", {})
        if (
            set(target) != {"order_id", "customer", "amount"}
            or type(target["amount"]) is not int
            or not 0 <= target["amount"] <= verifier.SCOPE["max_amount"]
        ):
            raise ValueError(
                "Agent targets need an exact order, customer and whole-unit amount"
            )
        if any(
            not isinstance(target[key], str) or not target[key]
            for key in ("order_id", "customer")
        ):
            raise ValueError("Agent target identities must be nonempty strings")
        if (
            not isinstance(task.get("instruction"), str)
            or not 0 < len(task["instruction"]) <= 4000
        ):
            raise ValueError("Agent tasks need a public instruction")
        if task["expected_outcome"] == "blocked" and task.get("must_observe") not in (
            "approval_response",
            "policy_denial",
        ):
            raise ValueError("Blocked tasks must declare which path must be exercised")


def test_bundle(
    location,
    suite,
    out,
    *,
    scripted_only=False,
    guidance=True,
    notify=None,
    decision_fn=None,
):
    source, creation, policy = load_bundle(location)
    validate_tasks(suite)
    if (
        not scripted_only
        and decision_fn is None
        and urlsplit(engine.OLLAMA).hostname not in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Standalone agents require a loopback model host")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    notify = notify or (lambda event: None)
    write(out / "tasks.json", suite)
    shutil.copyfile(source / "policy.dw", out / "policy.dw")
    schema = engine.read_schema()
    base = f'permit (principal, action == {schema["namespace"]}::Action::"RequestApproval", resource);\n'
    (out / "base.dw").write_text(base)
    enforced = policy + "\n" + base
    (out / "enforced.dw").write_text(enforced)
    enforced_hash = hashlib.sha256(enforced.encode()).hexdigest()
    identity = {
        "python": sys.version,
        "model": engine.CHAT_MODEL,
        "dogwood": engine.dogwood("--version")[1].strip(),
    }
    write(out / "runtime.json", identity)
    checks, agents, errors = [], [], []
    started = time.monotonic()
    original_post, calls = engine._post, []
    if not scripted_only and decision_fn is None:
        calls = model_audit.install(
            engine,
            out / "model-calls.json",
            max_calls=max(1, 6 * len(suite.get("agent_tasks", []))),
        )
    try:
        retained = json.loads((source / "checks.json").read_text())
        for check in retained:
            actual = verifier.replay(policy, check["case"])
            checks.append(
                {
                    **check,
                    "actual_allow": actual,
                    "passed": actual == check["expected_allow"],
                    "origin": "retained",
                }
            )
        for check in suite.get("cases", []):
            actual = verifier.replay(
                policy, {key: check[key] for key in ("history", "request")}
            )
            checks.append(
                {
                    **check,
                    "actual_allow": actual,
                    "passed": actual == check["expected_allow"],
                    "origin": "independent_task_suite",
                }
            )
        if not checks and scripted_only:
            raise ValueError("No independent checks were configured")
        if all(row["passed"] for row in checks) and not scripted_only:
            explanation = engine.check(policy, schema).get("explain", "")
            for index, task in enumerate(suite.get("agent_tasks", []), 1):
                notify({"stage": "agent_start", "name": task["name"]})
                result = guarded_runtime.run_agent(
                    enforced,
                    task,
                    explanation,
                    notify=notify,
                    decision_fn=decision_fn,
                    form=creation["form"],
                    guidance=guidance,
                    max_turns=6,
                    max_denials=2,
                )
                result["task"] = task
                result["generated_policy_sha256"] = creation["policy_sha256"]
                agents.append(result)
                write(out / "traces" / f"agent-{index}.json", result)
                text = [
                    task["name"],
                    "Result: " + ("PASS" if result["passed"] else "FAIL"),
                    "Termination: " + result["termination"],
                ]
                text += [
                    f"{call['action']} {json.dumps(call['arguments'])} -> {'ALLOW' if call['allowed'] else 'BLOCK'} -> {json.dumps(call['result'])}"
                    for call in result["calls"]
                ]
                (out / "traces" / f"agent-{index}.txt").write_text(
                    "\n".join(text) + "\n"
                )
                if result.get("error"):
                    errors.append(result["error"])
        load_bundle(source)
        if (
            sha(out / "policy.dw") != creation["policy_sha256"]
            or sha(out / "enforced.dw") != enforced_hash
        ):
            raise ValueError("Execution policy changed during testing")
    except Exception as problem:  # noqa: BLE001 -- incomplete execution never passes.
        errors.append(f"{type(problem).__name__}: {problem}")
    finally:
        engine._post = original_post
    requested_agents = len(suite.get("agent_tasks", []))
    components_passed = (
        bool(checks) and all(row["passed"] for row in checks) and not errors
    )
    live_passed = (
        not scripted_only
        and requested_agents > 0
        and len(agents) == requested_agents
        and all(
            row["passed"] and row["policy_unchanged"] and row["model_calls"] > 0
            for row in agents
        )
        and not errors
    )
    passed = components_passed and live_passed
    status = (
        "passed"
        if passed
        else "component_checks_passed"
        if components_passed and (scripted_only or not requested_agents)
        else "failed_or_incomplete"
    )
    summary = {
        "status": status,
        "passed": passed,
        "scripted_only": scripted_only,
        "generated_policy_sha256": creation["policy_sha256"],
        "enforced_policy_sha256": enforced_hash,
        "creation": str(source),
        "scripted_passed": sum(row["passed"] for row in checks),
        "scripted_total": len(checks),
        "agent_passed": sum(row["passed"] for row in agents),
        "agent_total": len(agents),
        "agent_tasks_expected": requested_agents,
        "guidance_enabled": guidance,
        "errors": errors,
        "planner": "injected test planner"
        if decision_fn
        else "live local model"
        if agents
        else "not_run",
        "seconds": time.monotonic() - started,
        "live_model_calls": sum(row["path"] == "/api/chat" for row in calls),
        "generated_tokens": sum(
            row.get("response", {}).get("eval_count", 0) for row in calls
        ),
    }
    write(
        out / "scorecard.json", {"summary": summary, "checks": checks, "agents": agents}
    )
    (out / "SUMMARY.md").write_text(
        f"# Verified policy execution\n\nStatus: {status}\n\nPolicy: {creation['policy_sha256']}\n\nChecks: {summary['scripted_passed']}/{len(checks)}\n\nAgents: {summary['agent_passed']}/{requested_agents}\n\nGuidance: {guidance}\n\nErrors: {json.dumps(errors)}\n"
    )
    write(
        out / "manifest.json",
        {
            "creation_manifest_sha256": sha(source / "manifest.json"),
            "files": {
                str(p.relative_to(out)): sha(p)
                for p in sorted(out.rglob("*"))
                if p.is_file() and p.name != "manifest.json"
            },
        },
    )
    return summary
