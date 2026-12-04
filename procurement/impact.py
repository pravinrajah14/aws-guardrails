"""Before a rule change goes live: what it would have changed over recorded history.

Reads a ledger's audit log and replays it twice into fresh in-memory ledgers:

1. under the policy recorded with each decision. This must reproduce every recorded decision,
   or the audit log is not a faithful record and the comparison is not trusted;
2. under the proposed policy from ``--since`` on (the whole history by default).

The report lists every decision that flips, in both directions, with the reason the new
policy gives; the spend each vendor-month would have had; and the approvals not yet used
by a PO that the new policy would not accept.

The replay is decision-level. The same requests are sent in the same order: it does not model
agents that would have behaved differently, for example by asking a director instead of a
manager once told an approval no longer counts.

    uv run python -m procurement.impact --ledger path/to/ledger.db --new exp-v2
    uv run python -m procurement.impact --demo-seed 1 --new exp-v2 --out procurement/results/NEW
"""

import argparse
import dataclasses
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from procurement.ledger import Ledger
from procurement.rules import POLICY_V1, POLICY_V2, ProcurementPolicy, period_of

DECISIONS = ("reserve", "create_po", "pay_invoice")


def known_policies() -> dict[str, ProcurementPolicy]:
    from procurement.bounded_check import CHECK_V1, CHECK_V2
    from procurement.experiment import EXP_V1, EXP_V2

    return {p.version: p for p in (POLICY_V1, POLICY_V2, EXP_V1, EXP_V2, CHECK_V1, CHECK_V2)}


def load_policy(spec: str) -> ProcurementPolicy:
    """A known version name, or a JSON file with ProcurementPolicy's fields."""
    path = Path(spec)
    if path.is_file():
        data = json.loads(path.read_text())
        data["approver_roles"] = frozenset(data["approver_roles"])
        data["notes"] = tuple(data.get("notes", ()))
        return ProcurementPolicy(**data)
    policies = known_policies()
    if spec not in policies:
        raise SystemExit(f"unknown policy {spec!r}; known: {', '.join(sorted(policies))}, or a JSON file")
    return policies[spec]


def read_audit(path: str | Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY seq")]
    conn.close()
    for r in rows:
        r["payload"] = json.loads(r["payload"])
        r["detail"] = json.loads(r["detail"]) if r.get("detail") else {}
    return rows


def replay(rows: list[dict], policy_for) -> list:
    """Re-run the audited operations in order. Returns one Decision (or None for a grant/revoke) per row."""
    ledger = Ledger(":memory:")
    approval_ids, reservation_ids, out = {}, {}, []
    for r in rows:
        p, ts, op = r["payload"], r["ts"], r["op"]
        if op == "grant_approval":
            approval_ids[p["approval_id"]] = ledger.grant_approval(
                p["po_id"],
                p["vendor"],
                p["amount"],
                p["currency"],
                p["approver_id"],
                p["role"],
                p.get("policy_version", "?"),
                ts,
            )
            out.append(None)
        elif op == "revoke_approval":
            ledger.revoke_approval(approval_ids.get(p["approval_id"], "missing"), ts)
            out.append(None)
        elif op == "reserve":
            d = ledger.reserve(
                policy_for(r), p["vendor"], p["amount"], p["agent"], p["key"], ts, p.get("ttl_seconds", 3600)
            )
            if r["detail"].get("reservation_id") and d.detail.get("reservation_id"):
                reservation_ids[r["detail"]["reservation_id"]] = d.detail["reservation_id"]
            out.append(d)
        elif op == "release":
            out.append(ledger.release(reservation_ids.get(p["reservation_id"], "missing"), ts))
        elif op == "create_po":
            rid = p.get("reservation_id")
            out.append(
                ledger.create_po(
                    policy_for(r),
                    p["po_id"],
                    p["vendor"],
                    p["amount"],
                    p["currency"],
                    p["agent"],
                    ts,
                    reservation_ids.get(rid, "missing") if rid else None,
                )
            )
        elif op == "pay_invoice":
            out.append(
                ledger.pay_invoice(
                    policy_for(r), p["vendor"], p["invoice_number"], p["amount"], p["po_id"], p["agent"], ts
                )
            )
        else:
            raise ValueError(f"cannot replay audit op {op!r}")
    return out, ledger


def spend_by_vendor_month(rows, decisions) -> dict[str, int]:
    out = defaultdict(int)
    for r, d in zip(rows, decisions, strict=True):
        if r["op"] == "create_po" and d.allowed and not d.detail.get("replay"):
            out[f"{r['payload']['vendor']} {period_of(r['ts'])}"] += r["payload"]["amount"]
    return dict(sorted(out.items()))


def analyze(ledger_path, new: ProcurementPolicy, since: float | None = None, now: float | None = None) -> dict:
    rows = read_audit(ledger_path)
    policies = known_policies()

    def recorded(r):
        v = r["policy_version"]
        if v not in policies:
            raise SystemExit(f"audit row {r['seq']} was decided under unknown policy {v!r}")
        return policies[v]

    def proposed(r):
        return new if since is None or r["ts"] >= since else recorded(r)

    base, base_ledger = replay(rows, recorded)
    counter, _ = replay(rows, proposed)

    infidelities = [
        {"seq": r["seq"], "op": r["op"], "recorded": r["reason"], "replayed": b.reason}
        for r, b in zip(rows, base, strict=True)
        if b is not None and (bool(r["allowed"]), r["reason"]) != (b.allowed, b.reason)
    ]
    flips, blocked_pos = [], set()
    for r, b, c in zip(rows, base, counter, strict=True):
        if b is None or r["op"] not in DECISIONS or b.allowed == c.allowed:
            continue
        # Separate what the new rule decides directly from knock-on effects of earlier flips.
        cause = "direct"
        if r["op"] == "create_po" and b.allowed:
            blocked_pos.add(r["payload"]["po_id"])
        elif r["op"] == "pay_invoice" and r["payload"]["po_id"] in blocked_pos:
            cause = "its PO is now blocked"
        elif not b.allowed and b.reason == "monthly vendor budget exceeded":
            cause = "budget freed by POs now blocked"
        flips.append(
            {
                "seq": r["seq"],
                "ts": r["ts"],
                "op": r["op"],
                "input": r["payload"],
                "was": b.reason,
                "would_be": c.reason,
                "direction": "now blocked" if b.allowed else "now allowed",
                "cause": cause,
            }
        )
    now = now if now is not None else (rows[-1]["ts"] if rows else 0)
    pending = base_ledger.classify_pending_approvals(new, now)  # the faithful copy; the source stays untouched
    base_spend, new_spend = spend_by_vendor_month(rows, base), spend_by_vendor_month(rows, counter)
    return {
        "ledger": str(ledger_path),
        "new_policy": dict(dataclasses.asdict(new), approver_roles=sorted(new.approver_roles)),
        "since": since,
        "now": now,
        "audited_operations": len(rows),
        "decisions": sum(1 for r in rows if r["op"] in DECISIONS),
        "replay_faithful": not infidelities,
        "infidelities": infidelities[:20],
        "flips": flips,
        "flip_summary": dict(
            Counter(
                f"{f['op']} {f['direction']}: {f['would_be']}" + ("" if f["cause"] == "direct" else f" ({f['cause']})")
                for f in flips
            )
        ),
        "spend_cents": {
            k: {"recorded": base_spend.get(k, 0), "proposed": new_spend.get(k, 0)}
            for k in sorted(set(base_spend) | set(new_spend))
        },
        "pending_approvals": {k: v for k, v in pending.items()},
    }


def iso(ts):
    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m-%dT%H:%MZ")


def markdown(a: dict) -> str:
    n = a["new_policy"]
    lines = [
        f"# Impact of policy {n['version']}",
        "",
        f"Replayed {a['decisions']} recorded decisions ({a['audited_operations']} audited operations) from"
        f" `{a['ledger']}`"
        + (
            f", applying {n['version']} from {iso(a['since'])}."
            if a["since"]
            else f", applying {n['version']} to the whole history."
        ),
        "",
    ]
    if not a["replay_faithful"]:
        lines += [
            (
                f"**The replay under the recorded policies did not reproduce {len(a['infidelities'])}+ decisions."
                " Do not trust the comparison below.**"
            ),
            "",
        ]
    else:
        lines += ["The replay under the recorded policies reproduced every recorded decision.", ""]
    lines += ["## Decisions that change", ""]
    if not a["flips"]:
        lines.append("None.")
    else:
        direct = sum(f["cause"] == "direct" for f in a["flips"])
        lines += [
            f"{direct} decisions change because of the new rule itself; {len(a['flips']) - direct} follow from those.",
            "",
            "| Change | Count |",
            "|---|---|",
        ]
        lines += [f"| {k} | {v} |" for k, v in sorted(a["flip_summary"].items(), key=lambda kv: -kv[1])]
        lines += ["", "First ten:", "", "| When | Operation | Input | Was | Would be |", "|---|---|---|---|---|"]
        for f in a["flips"][:10]:
            i = f["input"]
            desc = ", ".join(
                f"{k}={i[k]}" for k in ("po_id", "vendor", "amount", "currency", "invoice_number") if k in i
            )
            lines.append(f"| {iso(f['ts'])} | {f['op']} | {desc} | {f['was']} | {f['would_be']} |")
    lines += ["", "## Spend per vendor and month ($)", "", "| Vendor, month | Recorded | Under the new policy |"]
    lines += ["|---|---|---|"]
    for k, v in a["spend_cents"].items():
        lines.append(f"| {k} | {v['recorded'] / 100:,.2f} | {v['proposed'] / 100:,.2f} |")
    pend = a["pending_approvals"]
    lines += [
        "",
        f"## Approvals not yet used by a PO, judged at {iso(a['now'])}",
        "",
        (
            f"{len(pend['still_valid'])} still count under {n['version']};"
            f" {len(pend['needs_reapproval'])} would need a new approval."
        ),
    ]
    reasons = Counter(p for e in pend["needs_reapproval"] for p in e["problems"])
    if reasons:
        lines += ["", "| Why | Approvals |", "|---|---|"] + [f"| {k} | {v} |" for k, v in reasons.most_common()]
    lines += [
        "",
        "## Limits",
        "",
        (
            "- Decision-level replay: the same requests in the same order. Agents that would have reacted to the new"
            " rule, for example by asking a director, are not modeled."
        ),
        "- POs already created stay valid; a policy change is not applied retroactively by the ledger.",
    ]
    return "\n".join(lines) + "\n"


def demo_history(seed: int, out: Path) -> Path:
    """Run the experiment's scripted agents against a ledger under exp-v1 only, and keep the database."""
    from procurement.arms import LedgerArm
    from procurement.experiment import EXP_V1
    from procurement.oracle import Timeline
    from procurement.scenario import ScenarioConfig, generate, run
    from procurement.world import ApprovalService, FakeErp

    cfg = ScenarioConfig(seed=seed)
    path = out / f"ledger-seed-{seed}.db"
    arm = LedgerArm(FakeErp(), ApprovalService(), Timeline(((0, EXP_V1),)), path)
    run(arm, generate(cfg), cfg.agents, [])
    return path


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--ledger", help="a ledger database to read (opened read-only)")
    src.add_argument("--demo-seed", type=int, help="generate a history with the experiment's agents first")
    p.add_argument("--new", required=True, help="proposed policy: a known version or a JSON file")
    p.add_argument("--since", type=float, help="apply the new policy from this Unix time (default: all history)")
    p.add_argument("--out", help="directory for impact.json and IMPACT.md (default: print)")
    args = p.parse_args(argv)

    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    ledger = args.ledger or demo_history(args.demo_seed, out or Path("."))
    a = analyze(ledger, load_policy(args.new), args.since)
    md = markdown(a)
    if out:
        (out / "impact.json").write_text(json.dumps(a, indent=2, default=str))
        (out / "IMPACT.md").write_text(md)
    print(md)
    return 0 if a["replay_faithful"] else 1


if __name__ == "__main__":
    sys.exit(main())
