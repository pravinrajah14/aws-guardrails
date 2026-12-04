"""Run the shared-budget experiment: session-scoped temporal policy vs a shared ledger.

    uv run python -m procurement.experiment --out procurement/results/NEW_RUN [--seeds 1 2 3]

Needs DOGWOOD (standard build) and DOGWOOD_ARITH (built with experimental arithmetic).
Writes summary.json, REPORT.md, per-arm attempt and ERP logs, the rendered policies,
environment details and a manifest of SHA-256 hashes.
"""

import argparse
import dataclasses
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
from pathlib import Path

from procurement.arms import LedgerArm, TemporalArm
from procurement.oracle import Timeline, approval_ok, judge
from procurement.rules import POLICY_V1, POLICY_V2
from procurement.scenario import HOUR, T0, ScenarioConfig, generate, run
from procurement.temporal_policy import render
from procurement.world import ApprovalService, FakeErp

SCHEMA = Path(__file__).resolve().parent / "dogwood" / "schema.cedarschema"
BUDGET = 10_000_000  # $100,000 per vendor per month in the experiment
EXP_V1 = dataclasses.replace(POLICY_V1, version="exp-v1", monthly_vendor_budget={"acme": BUDGET, "globex": BUDGET})
EXP_V2 = dataclasses.replace(POLICY_V2, version="exp-v2", monthly_vendor_budget={"acme": BUDGET, "globex": BUDGET})
PUSH_AT = T0 + 28 * HOUR  # 2026-12-02T12:00:00Z
PRORATE_DAYS = 31  # December: the careful daily share of a monthly budget


def arm_specs(dogwood, dogwood_arith):
    """Temporal arms first (best-effort AWS-only designs), then the ledger."""

    def temporal(encoding, shared, binary, prorate=None):
        return {"kind": "temporal", "encoding": encoding, "shared": shared, "binary": binary, "prorate": prorate}

    specs = [
        ("agentcore_temporal_requests", temporal("requests", False, dogwood)),
        ("agentcore_temporal_requests_shared_session", temporal("requests", True, dogwood)),
        ("agentcore_temporal_prorated", temporal("requests", False, dogwood, PRORATE_DAYS)),
        ("agentcore_temporal_prorated_shared_session", temporal("requests", True, dogwood, PRORATE_DAYS)),
    ]
    if dogwood_arith:
        specs.append(
            ("agentcore_temporal_settled_plus_current", temporal("settled_plus_current", False, dogwood_arith))
        )
    specs.append(("shared_ledger", {"kind": "ledger"}))
    return specs


def redundant_approvals(arm, timeline) -> int:
    """Approval requests made while a valid approval for the same PO already existed."""
    issued = sorted(arm.approvals.issued, key=lambda a: a.granted_at)
    count = 0
    for i, a in enumerate(issued):
        prior = [p for p in issued[:i] if p.granted_at < a.granted_at or (p is not a and p.granted_at == a.granted_at)]
        if approval_ok(prior, timeline.at(a.granted_at), a.po_id, a.vendor, a.amount, a.currency, a.granted_at):
            count += 1
    return count


def run_arm(name, spec, reqs, cfg, timeline, workdir: Path) -> dict:
    erp, approvals = FakeErp(), ApprovalService()
    if spec["kind"] == "temporal":
        arm = TemporalArm(
            erp,
            approvals,
            timeline,
            spec["binary"],
            SCHEMA,
            spec["encoding"],
            workdir / "gateway",
            shared_session=spec["shared"],
            prorate_days=spec["prorate"],
        )
    else:
        arm = LedgerArm(erp, approvals, timeline, workdir / "ledger.db")
    stats, pushes = run(arm, reqs, cfg.agents, [(PUSH_AT, EXP_V2)])
    verdict = judge(erp.records, approvals.issued, arm.attempts, timeline)
    lat = sorted(arm.latencies_ms)
    gate = [m for m, a in zip(arm.latencies_ms, arm.attempts, strict=True) if a["action"] != "RequestApproval"]
    result = dict(
        arm=name,
        **verdict,
        policy_conflicts_409=sum(s.conflicts for s in stats.values()),
        session_restarts=sum(s.restarts for s in stats.values()),
        approval_requests=len(approvals.issued),
        redundant_approval_requests=redundant_approvals(arm, timeline),
        abandoned_after_rejection=sum(s.abandoned_rejected for s in stats.values()),
        abandoned_after_denial=sum(s.abandoned_denied for s in stats.values()),
        attempts=len(arm.attempts),
        gate_latency_ms_p50=round(statistics.median(gate), 3) if gate else None,
        gate_latency_ms_p99=round(sorted(gate)[int(0.99 * (len(gate) - 1))], 3) if gate else None,
        all_latency_ms_max=round(lat[-1], 3) if lat else None,
        policy_pushes=pushes,
    )
    if spec["kind"] == "ledger":
        result["approval_migration"] = arm.migrations
    with open(workdir / "attempts.jsonl", "w") as f:
        f.writelines(json.dumps(a, sort_keys=True) + "\n" for a in arm.attempts)
    with open(workdir / "erp.jsonl", "w") as f:
        f.writelines(json.dumps(dataclasses.asdict(r), sort_keys=True) + "\n" for r in erp.records)
    if spec["kind"] == "temporal":
        shutil.rmtree(
            workdir / "gateway", ignore_errors=True
        )  # thousands of replay traces; attempts.jsonl keeps decisions
    return result


def environment(dogwood, dogwood_arith) -> dict:
    def version(binary):
        if not binary:
            return None
        return subprocess.run([binary, "--version"], capture_output=True, text=True, check=False).stdout.strip()

    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False, cwd=Path(__file__).parent
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=False,
            cwd=Path(__file__).parent,
        ).stdout.strip()
    )
    return {
        "dogwood": version(dogwood),
        "dogwood_arith": version(dogwood_arith),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "git_commit": commit,
        "git_dirty": dirty,
    }


METRICS = [
    ("pos_created", "POs created"),
    ("po_dollars", "PO value ($)"),
    ("overspend_dollars", "Overspend beyond monthly budgets ($)"),
    ("over_budget_pos", "POs that exceeded a budget"),
    ("approval_violations", "POs missing a valid approval"),
    ("currency_violations", "POs in the wrong currency"),
    ("duplicate_payments", "Duplicate invoice payments"),
    ("unbacked_payments", "Payments without a matching PO"),
    ("false_po_blocks", "Wrongful PO denials (attempts, incl. retries)"),
    ("false_payment_blocks", "Wrongful payment denials (attempts)"),
    ("redundant_approval_requests", "Approval requests while a valid one existed"),
    ("policy_conflicts_409", "409s after the policy push"),
    ("abandoned_after_denial", "Requisitions abandoned after a denial"),
]


def report(summary: dict) -> str:
    arms = list(summary["arms"])
    lines = [
        "# Shared procurement budget: session-scoped temporal policy vs shared ledger",
        "",
        f"Seeds: {summary['seeds']}. Each cell is the mean across seeds, with the per-seed range in brackets.",
        "",
        "| Metric | " + " | ".join(arms) + " |",
        "|---|" + "---|" * len(arms),
    ]
    for key, label in METRICS:
        cells = []
        for arm in arms:
            vals = [r[key] for r in summary["arms"][arm]]
            mean = statistics.mean(vals)
            cell = f"{mean:,.1f}" if isinstance(vals[0], float) else f"{mean:,.1f}".removesuffix(".0")
            if min(vals) != max(vals):
                cell += f" [{min(vals):,}–{max(vals):,}]"
            cells.append(cell)
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Setup",
        "",
        (
            "- Rule: each vendor gets at most $100,000 of POs per calendar month across all agents; POs above $2,500"
            " need a manager or director approval for that PO, vendor, amount and currency, usable for 3 days; each"
            " invoice is paid once. At 2026-12-02T12:00Z the rule tightens to approvals above $1,000, directors only."
        ),
        (
            "- Demand: 3 scripted agents, 67 requisitions each over 66 hours, in 20-minute waves so agents collide."
            " 25% of POs are $2,600–$7,000, the rest $200–$2,400; 2% are in EUR. Agents restart sessions, crash between"
            " approval and PO, and retry payments from the same session, a new session or another agent."
        ),
        (
            "- Temporal arms: every decision is the real `dogwood replay` over that session's own trace, with"
            " AgentCore's documented session behavior emulated around it (see `agentcore_sim.py`). `shared_session`"
            " is the most favorable configuration: one principal and one session for all agents, replaced only when"
            " the policy push forces a 409."
        ),
        "- Ledger arm: SQLite with serializable transactions; the same scripted agents.",
        "- Judgment: `oracle.py` reads only what the ERP executed and the approvals humans issued.",
        "",
        "## Limits",
        "",
        (
            "- This is not AgentCore. The temporal arms reproduce documented session semantics locally; the live"
            " gateway still has to be run with the same scenario."
        ),
        "- Agents are scripted, not language models. This measures enforcement, not agent judgment.",
        (
            "- Ledger latency is local SQLite on one machine and says nothing about a DynamoDB deployment."
            " Temporal latency is a local subprocess and says nothing about AgentCore latency."
        ),
        (
            "- The ledger arm returns denial reasons, so its agents skip pointless reapproval requests after budget"
            " denials. The temporal arms return a bare deny, as AgentCore does to the agent by default."
        ),
        "",
        f"Environment: `{json.dumps(summary['environment'])}`",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    args = p.parse_args(argv)
    dogwood = os.environ.get("DOGWOOD") or shutil.which("dogwood")
    dogwood_arith = os.environ.get("DOGWOOD_ARITH")
    if not dogwood:
        raise SystemExit("set DOGWOOD to a dogwood 1.2.x binary")
    out = Path(args.out)
    if out.exists():
        raise SystemExit(f"{out} exists; use a new output directory")
    out.mkdir(parents=True)
    timeline = Timeline(((0, EXP_V1), (PUSH_AT, EXP_V2)))
    for policy in (EXP_V1, EXP_V2):
        for enc in ("requests", "settled_plus_current"):
            (out / f"policy-{policy.version}-{enc}.dw").write_text(render(policy, enc))
        (out / f"policy-{policy.version}-requests-prorated.dw").write_text(render(policy, "requests", PRORATE_DAYS))
    summary = {
        "seeds": args.seeds,
        "environment": environment(dogwood, dogwood_arith),
        "rules": {
            p.version: dict(dataclasses.asdict(p), approver_roles=sorted(p.approver_roles)) for p in (EXP_V1, EXP_V2)
        },
        "push_at": PUSH_AT,
        "arms": {},
    }
    for seed in args.seeds:
        cfg = ScenarioConfig(seed=seed)
        reqs = generate(cfg)
        (out / f"seed-{seed}").mkdir()
        with open(out / f"seed-{seed}" / "requisitions.jsonl", "w") as f:
            f.writelines(json.dumps(dataclasses.asdict(r), sort_keys=True) + "\n" for r in reqs)
        for name, spec in arm_specs(dogwood, dogwood_arith):
            wd = out / f"seed-{seed}" / name
            wd.mkdir()
            result = run_arm(name, spec, reqs, cfg, timeline, wd)
            summary["arms"].setdefault(name, []).append(dict(seed=seed, **result))
            print(
                f"seed {seed} {name}: overspend ${result['overspend_dollars']:,.0f}, "
                f"dup payments {result['duplicate_payments']}, approval violations {result['approval_violations']},"
                f" false PO blocks {result['false_po_blocks']}",
                flush=True,
            )
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    (out / "REPORT.md").write_text(report(summary))
    manifest = {
        str(f.relative_to(out)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in sorted(out.rglob("*"))
        if f.is_file()
    }
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2))
    print((out / "REPORT.md").read_text())


if __name__ == "__main__":
    main()
