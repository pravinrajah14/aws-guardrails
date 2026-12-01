"""Paired replay of sealed retrieval drafts, with evaluation answers withheld."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from public_loop import SOURCES, write


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def grade(form, policy, expected):
    import verifier

    if not policy or expected["expected_status"] != "ready":
        return {"correct_release": False, "probes": []}
    rows = [
        {
            "name": case["name"],
            "expected_allow": case["expected_allow"],
            "actual_allow": verifier.replay(policy, case),
        }
        for case in expected["cases"]
    ]
    comparison = verifier.verify(
        form,
        expected["reference"],
        policy,
        "sealed evaluation only; never a product input",
    )
    return {
        "correct_release": bool(rows)
        and all(r["actual_allow"] == r["expected_allow"] for r in rows)
        and comparison["status"] == "checks_passed_in_scope",
        "probes": rows,
        "comparison": comparison,
    }


def run(packet, results, out):
    import verifier

    out.mkdir(parents=True, exist_ok=False)
    packet_manifest = json.loads((packet / "manifest.json").read_text())
    for name, digest in packet_manifest.items():
        path = (packet / name).resolve()
        if not path.is_relative_to(packet.resolve()) or sha(path) != digest:
            raise ValueError("Frozen packet changed: " + name)
    public = json.loads((packet / "public.json").read_text())
    for name in SOURCES:
        target = out / "source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    shutil.copytree(ROOT / "context", out / "source/context")
    shutil.copyfile(Path(__file__), out / "source/acceptance_driver.py")
    shutil.copyfile(packet / "private/answers.json", out / "evaluation-only.json")
    protocol = {
        "design": "Paired postprocessor replay on every sealed v3 retrieval output, not new model generations.",
        "cases": len(public),
        "baseline": "Existing lexical retrieval + Qwen2.5 7B structured drafting + shared compiler and Dogwood validation.",
        "treatment": "Identical frozen draft, independently assembled public requirements, up to two source-backed field patches, bounded solver and real interpreter checks.",
        "budget": "No additional model calls in either replay arm. Baseline cannot repair a valid-but-wrong policy from syntax diagnostics; no semantic retry comparator was measured.",
        "abstentions": "Preserved in both arms; the treatment does not replace missing drafts with public targets.",
        "scope": "All 12 synthetic v3 cases retained, including unsupported language and four unresolved controls; related development families, not a holdout study.",
        "no_claims": "No AWS, BGE reranker, modern RAG repair, real users, statistical significance, or general superiority measurement.",
        "evaluation": "Private expected answers loaded only after every product submission is sealed; never supplied to public_loop.",
    }
    write(out / "protocol.json", protocol)
    for case in public:
        folder = out / "cases" / case["id"]
        folder.mkdir(parents=True)
        request = {k: case[k] for k in ("sentence", "scope", "as_of")}
        request["sources"] = case["records"]
        write(folder / "request.json", request)
        draft_path = (
            results
            / "jobs"
            / (case["id"] + "--retrieval")
            / "authoring/submission.json"
        )
        draft = json.loads(draft_path.read_text())
        write(folder / "baseline.json", draft)
        for name in ("prompt.json", "model-calls.json", "response.txt"):
            source = draft_path.parent / name
            if source.is_file():
                (folder / "baseline-artifacts").mkdir(exist_ok=True)
                shutil.copyfile(source, folder / "baseline-artifacts" / name)
        write(
            folder / "candidate.json",
            {"form": draft["form"], "policy": draft["policy"]}
            if draft["status"] == "ready"
            else {},
        )
    frozen = {
        str(p.relative_to(out)): sha(p) for p in sorted(out.rglob("*")) if p.is_file()
    }
    write(out / "input-manifest.json", frozen)
    execution = []
    for case in public:
        folder = out / "cases" / case["id"]
        start = time.monotonic()
        process = subprocess.run(
            [
                sys.executable,
                str((out / "source/public_loop.py").resolve()),
                "author",
                "--request",
                str((folder / "request.json").resolve()),
                "--candidate",
                str((folder / "candidate.json").resolve()),
                "--out",
                str((folder / "verified").resolve()),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env={**os.environ, "PYTHONOPTIMIZE": "0"},
        )
        (folder / "stdout.txt").write_text(process.stdout)
        (folder / "stderr.txt").write_text(process.stderr)
        execution.append(
            {
                "id": case["id"],
                "seconds": time.monotonic() - start,
                "exit_code": process.returncode,
            }
        )
        result = json.loads((folder / "verified/result.json").read_text())
        print(case["id"] + ": " + result["status"], flush=True)
    for name, digest in frozen.items():
        if sha(out / name) != digest:
            raise ValueError("Input changed during replay: " + name)
    write(
        out / "sealed-outputs.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted((out / "cases").rglob("*"))
            if p.is_file()
        },
    )
    expected = {
        r["id"]: r for r in json.loads((out / "evaluation-only.json").read_text())
    }
    rows = []
    for case in public:
        folder = out / "cases" / case["id"]
        reference = expected[case["id"]]
        baseline = json.loads((folder / "baseline.json").read_text())
        checked = json.loads((folder / "verified/result.json").read_text())
        for arm in ("validation_only", "public_requirements_loop"):
            released = (
                baseline["status"] == "ready"
                if arm == "validation_only"
                else checked["status"] == "verified"
            )
            form = (
                baseline.get("form")
                if arm == "validation_only"
                else checked.get("form")
            )
            policy = (
                baseline.get("policy")
                if arm == "validation_only"
                else (folder / "verified/policy.dw").read_text()
                if released
                else None
            )
            if released:
                verifier.validate_form(form)
                import engine

                if not engine.check(policy, engine.read_schema())["valid"]:
                    raise ValueError("A released policy failed real Dogwood validation")
            scored = grade(form, policy if released else None, reference)
            rows.append(
                {
                    "id": case["id"],
                    "arm": arm,
                    "status": baseline["status"]
                    if arm == "validation_only"
                    else checked["status"],
                    "resolvable": reference["expected_status"] == "ready",
                    "released": released,
                    "unresolved_released": released
                    and reference["expected_status"] != "ready",
                    "repairs": 0 if arm == "validation_only" else checked["repairs"],
                    **scored,
                }
            )
    summary = {"protocol": protocol, "execution": execution, "arms": {}}
    for arm in ("validation_only", "public_requirements_loop"):
        arm_rows = [r for r in rows if r["arm"] == arm]
        probes = [p for row in arm_rows for p in row["probes"]]
        summary["arms"][arm] = {
            "cases": len(arm_rows),
            "resolvable": sum(r["resolvable"] for r in arm_rows),
            "correct_releases": sum(r["correct_release"] for r in arm_rows),
            "incorrect_releases": sum(
                r["released"] and not r["correct_release"] for r in arm_rows
            ),
            "unresolved_releases": sum(r["unresolved_released"] for r in arm_rows),
            "not_released": sum(not r["released"] for r in arm_rows),
            "repairs": sum(r["repairs"] for r in arm_rows),
            "executed_probes": len(probes),
            "wrong_probe_decisions": sum(
                p["actual_allow"] != p["expected_allow"] for p in probes
            ),
        }
    write(out / "scorecards.json", rows)
    write(out / "summary.json", summary)
    report = [
        "# Paired public-requirement verification replay",
        "",
        protocol["design"],
        "",
        protocol["scope"],
        "",
        "| Measure | Validation only | Public requirements loop |",
        "|---|---:|---:|",
    ]
    a, b = summary["arms"].values()
    for key in (
        "correct_releases",
        "incorrect_releases",
        "unresolved_releases",
        "not_released",
        "repairs",
        "executed_probes",
        "wrong_probe_decisions",
    ):
        report.append(f"| {key.replace('_', ' ')} | {a[key]} | {b[key]} |")
    report += [
        "",
        "There are eight resolvable cases and four unresolved controls. Probe denominators differ because withheld policies are not scored as successful denials.",
        "",
        protocol["budget"],
        "",
        protocol["no_claims"],
        "",
        "Unsupported wording remains withheld. These results isolate a postprocessing layer and do not measure a new end-to-end authoring or runtime-agent product.",
        "",
        "## Every case",
        "",
        "| Case | Validation only | Public loop |",
        "|---|---|---|",
    ]
    for case in public:
        pair = [r for r in rows if r["id"] == case["id"]]
        cells = [
            r["status"]
            + (
                "; correct"
                if r["correct_release"]
                else "; incorrect release"
                if r["released"]
                else "; withheld"
            )
            for r in pair
        ]
        report.append(f"| {case['id']} | {cells[0]} | {cells[1]} |")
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--packet", type=Path, default=ROOT / "eval/local-comparison/v3/packet"
    )
    parser.add_argument(
        "--results", type=Path, default=ROOT / "eval/local-comparison/v3/results"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.packet, args.results, args.out), indent=2))
