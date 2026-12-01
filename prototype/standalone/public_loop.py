"""Standalone public-requirement verification and source-backed bounded revision."""

import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
SOURCES = (
    "engine.py",
    "contract.py",
    "evidence.py",
    "heads.py",
    "authoring.py",
    "workflow.py",
    "verifier.py",
    "public_requirements.py",
    "public_loop.py",
    "guarded_runtime.py",
    "bundle_runtime.py",
    "model_audit.py",
    "local_http.py",
    "typed_intent.py",
    "literal_slots.py",
)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def run(request, out, candidate=None, max_repairs=2, *, confirmation=None):
    import engine
    import verifier
    from public_requirements import FIELDS, assemble

    if type(max_repairs) is not int or not 0 <= max_repairs <= 2:
        raise ValueError("Use a repair budget from zero to two")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    request = copy.deepcopy(request)
    write(out / "request.json", request)
    result = {
        "status": "needs_review",
        "repairs": 0,
        "steps": [],
        "assurance": "Known public requirements within declared solver bounds; not proof of arbitrary natural-language intent.",
    }

    def finish(status, issues=()):
        if status != "verified":
            (out / "policy.dw").unlink(missing_ok=True)
            (out / ".policy.pending").unlink(missing_ok=True)
            result.pop("form", None)
            result.pop("policy_sha256", None)
        result.update(status=status, issues=list(issues))
        write(out / "result.json", result)
        manifest = {
            str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(out.rglob("*"))
            if p.is_file() and p.name not in ("manifest.json", ".policy.pending")
        }
        if status == "verified":
            manifest["policy.dw"] = result["policy_sha256"]
        write(out / "manifest.json", manifest)
        if status == "verified":
            os.replace(out / ".policy.pending", out / "policy.dw")
        return result

    try:
        if candidate is None and urlsplit(engine.OLLAMA).hostname not in (
            "localhost",
            "127.0.0.1",
            "::1",
        ):
            return finish(
                "needs_review", ["Standalone drafting requires a loopback model host"]
            )
        for name in SOURCES:
            (out / "implementation").mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, out / "implementation" / name)
        shutil.copytree(ROOT / "context", out / "implementation/context")
        schema = engine.read_schema()
        requirements = assemble(request, schema)
        if confirmation is not None:
            import typed_intent

            requirements = typed_intent.confirmed_requirements(
                request, confirmation["proposal"], confirmation["receipt"]
            )
            write(out / "proposal.json", confirmation["proposal"])
            write(out / "confirmation.json", confirmation["receipt"])
            result["assurance"] = requirements["assurance"]
            result["authority_mode"] = requirements["authority_mode"]
        write(out / "requirements.json", requirements)
        result["requirements_sha256"] = digest(requirements)
        result["solver_scope"] = verifier.SCOPE
        if requirements["status"] != "ready":
            if candidate is None and requirements.get("failure_kind") == "grammar_miss":
                import typed_intent

                proposal = typed_intent.propose(request, out / "proposal")
                result["proposal"] = {
                    **proposal["review"],
                    "proposal_sha256": proposal["proposal_sha256"],
                }
                result["assurance"] = proposal["assurance"]
                return finish(
                    proposal["review"]["status"], proposal["review"]["issues"]
                )
            return finish(
                "needs_clarification"
                if requirements["status"] == "needs_clarification"
                else "needs_review",
                requirements["issues"],
            )
        target = requirements["form"]
        checks = copy.deepcopy(requirements["checks"])
        target_policy = verifier.compile_form(target)
        for check in checks:
            if verifier.replay(target_policy, check["case"]) != check["expected_allow"]:
                return finish(
                    "needs_clarification",
                    ["Approved check contradicts public requirements: " + check["id"]],
                )
        if candidate is None:
            workspace = out / "draft-workspace"
            workspace.mkdir()
            for name in SOURCES:
                shutil.copyfile(out / "implementation" / name, workspace / name)
            shutil.copytree(out / "implementation/context", workspace / "context")
            write(workspace / "context/records.json", request["sources"])
            command = [
                sys.executable,
                str(out / "implementation/public_loop.py"),
                "_draft",
                "--workspace",
                str(workspace.resolve()),
                "--request",
                str((out / "request.json").resolve()),
                "--out",
                str((out / "draft.json").resolve()),
            ]
            process = subprocess.run(
                command, capture_output=True, text=True, timeout=180, check=False
            )
            (out / "draft.stdout.txt").write_text(process.stdout)
            (out / "draft.stderr.txt").write_text(process.stderr)
            if process.returncode:
                return finish("needs_review", ["Authoring worker failed"])
            draft = json.loads((out / "draft.json").read_text())
            if draft["status"] != "draft_ready" and not draft.get("form"):
                return finish(
                    "needs_clarification"
                    if draft["status"] == "needs_clarification"
                    else "needs_review",
                    draft.get("issues", [])
                    + [draft.get("not_drafted", "Authoring unresolved")],
                )
            form, policy = draft["form"], draft["policy"]
        else:
            candidate = copy.deepcopy(candidate)
            write(out / "supplied-candidate.json", candidate)
            form = candidate.get("form", candidate)
            policy = candidate.get("policy") if "form" in candidate else None
        if not isinstance(form, dict) or not form:
            return finish(
                "needs_review",
                ["A nonempty structured draft is required; abstention is not a policy"],
            )
        if set(form) - FIELDS[target["rule_type"]]:
            return finish(
                "needs_review",
                ["Unsupported candidate fields cannot be silently removed"],
            )
        for attempt in range(max_repairs + 1):
            iteration = out / f"attempt-{attempt}"
            iteration.mkdir()
            write(iteration / "form.json", form)
            try:
                verifier.validate_form(form)
            except (ValueError, TypeError, KeyError, AttributeError) as problem:
                verified = {"status": "invalid_form", "reason": str(problem)}
            else:
                canonical = verifier.compile_form(form)
                if (
                    policy is None
                    or isinstance(policy, str)
                    and policy.strip() == canonical.strip()
                ):
                    policy = canonical
                (iteration / "policy.dw").write_text(policy)
                if confirmation is not None:
                    conformance = verifier.sample_consistency(form, policy)
                    verified = {
                        "status": "confirmed_interpretation_checked"
                        if form == target
                        and policy == canonical
                        and conformance["status"] == "sampled_consistent"
                        else "needs_review",
                        "conformance": conformance,
                        "assurance": requirements["assurance"],
                    }
                else:
                    verified = verifier.verify(
                        form,
                        target,
                        policy,
                        "public requirements " + result["requirements_sha256"],
                    )
            mismatches = [
                key for key in target if key not in form or form[key] != target[key]
            ]
            if verified["status"] == "checks_passed_in_scope" and mismatches:
                verified = {
                    **verified,
                    "bounded_status": verified["status"],
                    "status": "requirements_mismatch",
                    "fields": mismatches,
                }
            replay = (
                [
                    {**check, "actual_allow": verifier.replay(policy, check["case"])}
                    for check in checks
                ]
                if verified["status"] not in ("invalid_form", "invalid_policy")
                else []
            )
            write(iteration / "verification.json", verified)
            write(iteration / "checks.json", replay)
            result["steps"].append(
                {
                    "attempt": attempt,
                    "verification_status": verified["status"],
                    "checks": len(replay),
                }
            )
            if verified["status"] in (
                "checks_passed_in_scope",
                "confirmed_interpretation_checked",
            ) and all(c["actual_allow"] == c["expected_allow"] for c in replay):
                write(out / "intent.json", form)
                write(out / "checks.json", checks)
                (out / ".policy.pending").write_text(policy)
                result["policy_sha256"] = hashlib.sha256(policy.encode()).hexdigest()
                result["form"] = copy.deepcopy(form)
                return finish("verified")
            if verified["status"] not in (
                "disagreement",
                "invalid_policy",
                "policy_form_mismatch",
                "requirements_mismatch",
                "invalid_form",
            ):
                return finish(
                    "needs_review", ["Verification or retained checks did not pass"]
                )
            if attempt == max_repairs:
                return finish(
                    "repair_budget_exhausted",
                    ["No verified policy within the repair budget"],
                )
            if verified["status"] == "disagreement":
                if not verified.get("runtime_confirmed"):
                    return finish(
                        "needs_review", ["Counterexample was not interpreter-confirmed"]
                    )
                checks.append(
                    {
                        "id": f"counterexample-{attempt}",
                        "case": verified["case"],
                        "expected_allow": verified["right_allow"],
                        "source_id": "public-requirements",
                        "source_sha256": result["requirements_sha256"],
                    }
                )
            changes = []
            for key, expected in target.items():
                if key not in form or form[key] != expected:
                    provenance = requirements["provenance"].get(key)
                    if not provenance:
                        return finish(
                            "needs_review", ["No public authority for patch: " + key]
                        )
                    changes.append(
                        {
                            "field": key,
                            "before": form.get(key),
                            "after": expected,
                            "provenance": provenance,
                        }
                    )
            if (
                not changes
                and verified["status"] != "policy_form_mismatch"
                and verified["status"] != "invalid_policy"
                and verified["status"] != "invalid_form"
            ):
                return finish("needs_review", ["No justified repair available"])
            write(
                iteration / "patch.json",
                {
                    "fields": changes,
                    "recompile": verified["status"]
                    in ("policy_form_mismatch", "invalid_policy"),
                },
            )
            for change in changes:
                form[change["field"]] = copy.deepcopy(change["after"])
            policy = None
            result["repairs"] += 1
    except Exception as error:  # noqa: BLE001 -- terminal errors remain visible and never release a policy.
        return finish("needs_review", [f"{type(error).__name__}: {error}"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("author", "_draft"))
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args(argv)
    if args.out is None:
        args.out = (
            ROOT
            / "policy-runs"
            / (
                "verified-"
                + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                + "-"
                + uuid.uuid4().hex[:8]
            )
        )
    request = json.loads(args.request.read_text())
    if args.command == "_draft":
        sys.path.insert(0, str(args.workspace.resolve()))
        import authoring
        import engine
        import evidence
        import model_audit

        model_audit.install(engine, args.workspace / "model-calls.json")
        original = evidence.select
        when = datetime.fromisoformat(request["as_of"].replace("Z", "+00:00"))
        evidence.select = lambda records, scope, schema_version, now=None: original(
            records, scope, schema_version, now=when
        )
        write(
            args.out,
            authoring.AuthoringService(args.workspace / "audit").start(
                request["sentence"], request["scope"]
            ),
        )
        return 0
    result = run(
        request,
        args.out,
        json.loads(args.candidate.read_text()) if args.candidate else None,
    )
    print(json.dumps(result, indent=2))
    print("Bundle: " + str(args.out.resolve()))
    return 0 if result["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
