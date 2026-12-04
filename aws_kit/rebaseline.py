"""Re-baseline the pilot's authoring against AWS's own: score generated Dogwood policies on labeled cases.

The cases are the pilot's refund examples (``context_pilot/examples/*.json``): a rule in plain
words and labeled histories, each ending in a request that should be allowed or blocked. Every
arm (the pilot, AgentCore ``StartPolicyGeneration``, Greenlight) supplies one Dogwood policy per
generation per example, and each is replayed on every case with the real ``dogwood`` CLI.

    # 1. Requests for StartPolicyGeneration (3 generations per example), to send with the AWS CLI
    uv run python -m aws_kit.rebaseline prepare --engine ENGINE_ID --gateway-arn ARN --out kit/requests
    # 2. After the generations finish: download what AWS generated into an arm directory
    uv run python -m aws_kit.rebaseline collect --engine ENGINE_ID --ids kit/requests/started.json --out arms/agentcore
    # 3. Score every arm on every case
    uv run python -m aws_kit.rebaseline score --arm pilot=arms/pilot --arm agentcore=arms/agentcore --out results/x

An arm directory holds ``<example-id>/<generation>.dw`` and an optional ``arm.json``::

    {"schema": "path/to/schema.cedarschema",          # default: the pilot's schema
     "principal": "Drupe::User", "resource": "Drupe::Gateway",
     "actions": {"IssueRefund": "RefundTools___IssueRefund"}}   # tool names as the gateway exposes them

A missing generation, a policy that fails validation or a replay error counts against the arm
on every case of that example ("abstained"). False allows are the costly error and are reported
separately.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "context_pilot" / "examples"
PILOT_SCHEMA = ROOT / "context_pilot" / "context" / "schema.cedarschema"


def dogwood_bin() -> str:
    for c in (os.environ.get("DOGWOOD"), shutil.which("dogwood")):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise SystemExit("set DOGWOOD to a dogwood binary")


def load_examples(paths=None) -> list[dict]:
    files = [Path(p) for p in paths] if paths else sorted(EXAMPLES.glob("*.json"))
    return [json.loads(f.read_text()) for f in files]


# -- traces ---------------------------------------------------------------------------------


def _value(v) -> str:
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k}: {_value(x)}" for k, x in v.items()) + " }"
    return json.dumps(v)


def _iso(ts: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def namespace_of(schema: Path) -> str:
    m = re.search(r"^\s*namespace\s+(\w+)", schema.read_text(), re.MULTILINE)
    if not m:
        raise ValueError(f"no namespace in {schema}")
    return m.group(1)


def trace(case: dict, arm: dict) -> str:
    """Dogwood trace for one case. Request lines carry ``system.now``, which dogwood 1.2 requires."""
    ns = arm["namespace"]
    p = f'{arm.get("principal", ns + "::User")}::"demo-agent"'
    g = f'{arm.get("resource", ns + "::Gateway")}::"demo-store"'
    lines = []
    for e in [*case["history"], case["request"]]:
        action = arm.get("actions", {}).get(e["action"], e["action"])
        fields = [f"input: {_value(e['input'])}"]
        if e.get("output") is not None:
            fields.append(f"output: {_value(e['output'])}")
        fields += [f"callerPrincipal: {p}", f"callerResource: {g}", f'requestId: "{e["request_id"]}"']
        record = f'{ns}::Action::"{action}"::{e["kind"]}({", ".join(fields)})'
        head = f"@{e['time']} scope(principal: {p}, resource: {g})"
        if e["kind"] == "request":
            ctx = f'request_context(input: {_value(e["input"])}, system: {{ now: datetime("{_iso(e["time"])}") }})'
            lines.append(f"{head} {ctx} {record}")
        else:
            lines.append(f"{head} {record}")
    return "\n".join(lines) + "\n"


def decide(dogwood: str, policy: Path, schema: Path, case: dict, arm: dict) -> tuple[bool | None, str]:
    """(allowed, error). allowed is None when dogwood could not decide."""
    with tempfile.TemporaryDirectory() as d:
        t = Path(d) / "trace.log"
        t.write_text(trace(case, arm))
        r = subprocess.run(
            [dogwood, "replay", str(policy), "--policy-schema", str(schema), "--trace", str(t), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    if r.returncode:
        return None, (r.stdout + r.stderr).strip()[:400]
    verdicts = json.loads(r.stdout)["verdicts"]
    if not verdicts:
        return None, "no verdict"
    last = verdicts[-1]
    if last.get("errors"):
        return None, "; ".join(last["errors"])[:400]
    return last["verdict"] == "allow", ""


# -- scoring --------------------------------------------------------------------------------


def load_arm(name: str, directory: Path) -> dict:
    cfg = json.loads((directory / "arm.json").read_text()) if (directory / "arm.json").exists() else {}
    schema = Path(cfg.get("schema", PILOT_SCHEMA))
    if not schema.is_absolute():
        schema = (directory / schema).resolve() if (directory / schema).exists() else ROOT / schema
    cfg.update(name=name, dir=directory, schema=schema, namespace=cfg.get("namespace") or namespace_of(schema))
    return cfg


def score(arms: list[dict], examples: list[dict], dogwood: str, generations: int) -> dict:
    out = {"generations_expected": generations, "arms": {}}
    for arm in arms:
        rows, per_gen = [], []
        for ex in examples:
            files = sorted((arm["dir"] / ex["id"]).glob("*.dw")) if (arm["dir"] / ex["id"]).is_dir() else []
            for g in range(max(generations, len(files))):
                policy = files[g] if g < len(files) else None
                correct = 0
                for case in ex["cases"]:
                    if policy is None:
                        allowed, err = None, "no policy generated"
                    else:
                        allowed, err = decide(dogwood, policy, arm["schema"], case, arm)
                    if allowed is None:
                        outcome = "abstained"
                    elif allowed == case["expected_allow"]:
                        outcome, correct = "correct", correct + 1
                    else:
                        outcome = "false allow" if allowed else "false block"
                    rows.append(
                        {
                            "example": ex["id"],
                            "generation": g,
                            "policy": str(policy) if policy else None,
                            "case": case["name"],
                            "expected_allow": case["expected_allow"],
                            "outcome": outcome,
                            "error": err,
                        }
                    )
                per_gen.append({"example": ex["id"], "generation": g, "accuracy": correct / len(ex["cases"])})
        count = lambda o, rows=rows: sum(r["outcome"] == o for r in rows)
        by_example = {}
        for ex in examples:
            accs = [p["accuracy"] for p in per_gen if p["example"] == ex["id"]]
            by_example[ex["id"]] = {
                "cases": len(ex["cases"]),
                "generations": len(accs),
                "min_accuracy": min(accs) if accs else 0,
                "median_accuracy": median(accs) if accs else 0,
                "all_generations_perfect": bool(accs) and all(a == 1 for a in accs),
            }
        out["arms"][arm["name"]] = {
            "decisions": len(rows),
            "correct": count("correct"),
            "false_allows": count("false allow"),
            "false_blocks": count("false block"),
            "abstained": count("abstained"),
            "accuracy": count("correct") / len(rows) if rows else 0,
            "by_example": by_example,
            "rows": rows,
        }
    return out


def markdown(result: dict) -> str:
    arms = result["arms"]
    names = list(arms)
    lines = [
        "# Re-baseline: generated policies on the pilot's labeled refund cases",
        "",
        (
            f"Each arm should supply {result['generations_expected']} generations per example. A missing or broken"
            " generation is scored as abstaining on every case of its example."
        ),
        "",
        "| Metric | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for key, label in (
        ("decisions", "Decisions"),
        ("correct", "Correct"),
        ("false_allows", "False allows (costly)"),
        ("false_blocks", "False blocks"),
        ("abstained", "Abstained"),
    ):
        lines.append(f"| {label} | " + " | ".join(str(arms[n][key]) for n in names) + " |")
    lines.append("| Accuracy | " + " | ".join(f"{arms[n]['accuracy']:.1%}" for n in names) + " |")
    lines += ["", "## By example (worst generation / median)", "", "| Example | " + " | ".join(names) + " |"]
    lines.append("|---|" + "---|" * len(names))
    for ex in arms[names[0]]["by_example"]:
        cells = []
        for n in names:
            b = arms[n]["by_example"][ex]
            cells.append(f"{b['min_accuracy']:.0%} / {b['median_accuracy']:.0%} ({b['generations']} gen)")
        lines.append(f"| {ex} | " + " | ".join(cells) + " |")
    lines += ["", "## Errors made", ""]
    wrong = [(n, r) for n in names for r in arms[n]["rows"] if r["outcome"] != "correct"]
    if not wrong:
        lines.append("None.")
    else:
        lines += ["| Arm | Example | Generation | Case | Outcome | Error |", "|---|---|---|---|---|---|"]
        for n, r in wrong[:60]:
            err = r["error"].replace("|", "/").replace("\n", " ")[:120]
            lines.append(f"| {n} | {r['example']} | {r['generation']} | {r['case']} | {r['outcome']} | {err} |")
    return "\n".join(lines) + "\n"


# -- talking to AWS (needs credentials; not run in tests except with a stub) --------------------


def prepare(examples, engine: str, gateway_arn: str, generations: int, out: Path) -> list[Path]:
    """Write one StartPolicyGeneration request per example and generation, for --cli-input-json."""
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for ex in examples:
        for g in range(generations):
            name = re.sub(r"[^A-Za-z0-9_]", "_", f"rb_{ex['id']}_g{g}")[:48]
            body = {
                "policyEngineId": engine,
                "resource": {"arn": gateway_arn},
                "content": {"rawText": ex["description"]},
                "name": name,
            }
            p = out / f"{name}.json"
            p.write_text(json.dumps(body, indent=2) + "\n")
            paths.append(p)
    return paths


def collect(client, engine: str, started: dict[str, str], out: Path) -> dict:
    """Download generated policies. ``started`` maps request name -> policyGenerationId."""
    summary = {}
    for name, gen_id in started.items():
        m = re.fullmatch(r"rb_(.+)_g(\d+)", name)
        if not m:
            raise ValueError(f"unexpected generation name {name!r}")
        example, g = m.group(1).replace("_", "-"), int(m.group(2))
        status = client.get_policy_generation(policyEngineId=engine, policyGenerationId=gen_id)["status"]
        statements, token = [], None
        while status == "GENERATED":
            kwargs = {"policyEngineId": engine, "policyGenerationId": gen_id}
            if token:
                kwargs["nextToken"] = token
            r = client.list_policy_generation_assets(**kwargs)
            for asset in r.get("policyGenerationAssets", []):
                d = asset.get("definition", {})
                stmt = (d.get("cedar") or d.get("policy") or {}).get("statement")
                if stmt:
                    statements.append(stmt)
            token = r.get("nextToken")
            if not token:
                break
        summary[name] = {"status": status, "statements": len(statements)}
        if statements:
            target = out / example / f"g{g}.dw"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n\n".join(statements) + "\n")
    out.mkdir(parents=True, exist_ok=True)
    (out / "collect-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def reference_arm(out: Path, examples) -> None:
    """The examples' own reference forms compiled by the pilot: a calibration arm that should score 100%."""
    code = (
        "import json, sys, verifier\n"
        "for path, target in zip(sys.argv[1::2], sys.argv[2::2]):\n"
        "    d = json.load(open(path))\n"
        "    open(target, 'w').write(verifier.compile_form(d['reference_form']))\n"
    )
    args, out = [], out.resolve()  # the compiler runs in context_pilot/, so relative paths would break
    for ex in examples:
        target = out / ex["id"] / "g0.dw"
        target.parent.mkdir(parents=True, exist_ok=True)
        args += [str(EXAMPLES / f"{ex['id']}.json"), str(target)]
    env = dict(os.environ, DOGWOOD_CMD=dogwood_bin(), DOGWOOD=dogwood_bin())
    subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT / "context_pilot", env=env, check=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--arm", action="append", required=True, help="name=directory")
    s.add_argument("--examples", nargs="*")
    s.add_argument("--generations", type=int, default=3)
    s.add_argument("--out")
    r = sub.add_parser("reference", help="compile the examples' reference forms into an arm directory")
    r.add_argument("--out", required=True)
    pr = sub.add_parser("prepare")
    pr.add_argument("--engine", required=True)
    pr.add_argument("--gateway-arn", required=True)
    pr.add_argument("--generations", type=int, default=3)
    pr.add_argument("--out", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--engine", required=True)
    c.add_argument("--ids", required=True, help="JSON file mapping request name to policyGenerationId")
    c.add_argument("--out", required=True)
    args = p.parse_args(argv)

    if args.cmd == "reference":
        reference_arm(Path(args.out), load_examples())
        return 0
    if args.cmd == "prepare":
        for path in prepare(load_examples(), args.engine, args.gateway_arn, args.generations, Path(args.out)):
            print(path)
        return 0
    if args.cmd == "collect":
        import boto3

        summary = collect(
            boto3.client("bedrock-agentcore-control"),
            args.engine,
            json.loads(Path(args.ids).read_text()),
            Path(args.out),
        )
        print(json.dumps(summary, indent=2))
        return 0
    arms = [load_arm(*spec.split("=", 1)[:1], Path(spec.split("=", 1)[1])) for spec in args.arm]
    result = score(arms, load_examples(args.examples), dogwood_bin(), args.generations)
    md = markdown(result)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "score.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
        (out / "SCORE.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
