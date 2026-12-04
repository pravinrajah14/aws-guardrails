"""Exhaustive bounded check of the real ledger against an independent reference specification.

The reference model below is written from the business rule, not from ``ledger.py``. Every
sequence of operations up to a given depth, drawn from a small alphabet chosen to hit the
boundaries (exact budget, approval binding, revocation, expiry, month rollover, a policy
tightening, invoice reuse, PO replays), is run against both. After each step they must agree on
the decision and on the resulting committed POs and payments.

Agreement means the ledger neither allows what the rule forbids nor blocks what it allows,
on this domain and depth. It is a bounded check, not a proof for all inputs.

    uv run python -m procurement.bounded_check --depth 4 --random 3000
"""

import argparse
import copy
import datetime as dt
import json
import random
import sqlite3
import sys
import time
from dataclasses import dataclass, field

from procurement.rules import ProcurementPolicy

HOUR = 3600
START = 1_796_040_000  # 2026-11-30T12:00:00Z: one ADVANCE crosses into December
STEP = 13 * HOUR  # longer than the approval validity, so one ADVANCE also expires approvals

# Small numbers so boundaries are reachable in a few steps. 15k + 35k hits the v1 budget
# exactly; 25k + 15k hits the v2 budget exactly.
CHECK_V1 = ProcurementPolicy(
    version="check-v1",
    monthly_vendor_budget={"acme": 50_000, "globex": 50_000},
    approval_threshold=20_000,
    approver_roles=frozenset({"manager", "director"}),
    approval_validity_seconds=12 * HOUR,
)
CHECK_V2 = ProcurementPolicy(
    version="check-v2",
    monthly_vendor_budget={"acme": 40_000, "globex": 40_000},
    approval_threshold=10_000,
    approver_roles=frozenset({"director"}),
    approval_validity_seconds=12 * HOUR,
)


@dataclass(frozen=True)
class Op:
    name: str
    kind: str  # grant, revoke, create, pay, advance, toggle_policy
    args: tuple = ()


ALPHABET = (
    Op("G1", "grant", ("p1", "acme", 25_000, "USD", "manager")),
    Op("G2", "grant", ("p1", "acme", 25_000, "USD", "director")),
    Op("G3", "grant", ("p2", "acme", 35_000, "USD", "director")),
    Op("G4", "grant", ("p2", "acme", 25_000, "USD", "director")),  # wrong amount for C3
    Op("G5", "grant", ("p2", "globex", 35_000, "USD", "director")),
    Op("R", "revoke"),  # revoke the most recent approval
    Op("C1", "create", ("p1", "acme", 25_000, "USD")),
    Op("C2", "create", ("p1", "acme", 25_000, "EUR")),
    Op("C3", "create", ("p2", "acme", 35_000, "USD")),
    Op("C4", "create", ("p2", "globex", 35_000, "USD")),
    Op("C5", "create", ("p3", "acme", 15_000, "USD")),
    Op("C6", "create", ("p3", "acme", 25_000, "USD")),
    Op("C7", "create", ("p4", "globex", 15_000, "EUR")),  # below the threshold, so only the currency rule stops it
    Op("P1", "pay", ("acme", "I1", 25_000, "p1")),
    Op("P2", "pay", ("acme", "I1", 15_000, "p3")),  # the same invoice number against another PO
    Op("P3", "pay", ("acme", "I3", 35_000, "p2")),
    Op("P4", "pay", ("globex", "I3", 35_000, "p2")),
    Op("P5", "pay", ("acme", "I5", 15_000, "p3")),
    Op("A", "advance"),
    Op("V", "toggle_policy"),
)


# -- reference specification ------------------------------------------------------------------


def month(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m")


@dataclass
class Spec:
    """What the business rule says, with nothing about how it is stored."""

    now: int = START
    policy: ProcurementPolicy = CHECK_V1
    approvals: list = field(default_factory=list)  # dicts; "ref" links to the ledger's approval id
    pos: dict = field(default_factory=dict)  # po_id -> dict(vendor, amount, currency, month)
    payments: dict = field(default_factory=dict)  # (vendor, invoice) -> dict(amount, po_id)

    def approval_ok(self, a, po_id, vendor, amount, currency) -> bool:
        return (
            (a["po_id"], a["vendor"], a["amount"], a["currency"]) == (po_id, vendor, amount, currency)
            and a["role"] in self.policy.approver_roles
            and not a["revoked"]
            and a["granted_at"] <= self.now <= a["granted_at"] + self.policy.approval_validity_seconds
        )

    def create(self, po_id, vendor, amount, currency) -> bool:
        if po_id in self.pos:
            # A retry of the same PO is accepted without new spend; anything else reusing the id is not.
            old = self.pos[po_id]
            return (old["vendor"], old["amount"], old["currency"]) == (vendor, amount, currency)
        if amount <= 0 or currency != self.policy.currency:
            return False
        if amount > self.policy.approval_threshold and not any(
            self.approval_ok(a, po_id, vendor, amount, currency) for a in self.approvals
        ):
            return False
        m = month(self.now)
        spent = sum(p["amount"] for p in self.pos.values() if p["vendor"] == vendor and p["month"] == m)
        if spent + amount > self.policy.budget_for(vendor):
            return False
        self.pos[po_id] = {"vendor": vendor, "amount": amount, "currency": currency, "month": m}
        return True

    def pay(self, vendor, invoice, amount, po_id) -> bool:
        if (vendor, invoice) in self.payments:
            return False
        po = self.pos.get(po_id)
        if po is None or po["vendor"] != vendor:
            return False
        paid = sum(p["amount"] for p in self.payments.values() if p["po_id"] == po_id)
        if paid + amount > po["amount"]:
            return False
        self.payments[(vendor, invoice)] = {"amount": amount, "po_id": po_id}
        return True

    def observable(self):
        return (
            sorted((k, v["vendor"], v["amount"], v["month"]) for k, v in self.pos.items()),
            sorted((k[0], k[1], v["amount"], v["po_id"]) for k, v in self.payments.items()),
        )


# -- the implementation under test ------------------------------------------------------------


class Subject:
    """A ledger in one in-memory SQLite database that can be snapshotted and restored."""

    def __init__(self, ledger_cls):
        self.ledger = ledger_cls(":memory:")
        self.conn = self.ledger._conn()

    def snapshot(self):
        snap = sqlite3.connect(":memory:")
        self.conn.backup(snap)
        return snap

    def restore(self, snap):
        snap.backup(self.conn)

    def observable(self):
        res = self.conn.execute(
            "SELECT po_id, vendor, amount, period FROM reservations WHERE status='committed'"
        ).fetchall()
        pays = self.conn.execute("SELECT vendor, invoice_number, amount, po_id FROM payments").fetchall()
        return sorted(tuple(r) for r in res), sorted(tuple(p) for p in pays)


def step(spec: Spec, subj: Subject, op: Op):
    """Apply ``op`` to both. Returns (spec_allowed, ledger_allowed) or None for a no-op."""
    if op.kind == "advance":
        spec.now += STEP
        return None
    if op.kind == "toggle_policy":
        spec.policy = CHECK_V2 if spec.policy is CHECK_V1 else CHECK_V1
        return None
    if op.kind == "grant":
        po_id, vendor, amount, currency, role = op.args
        ref = subj.ledger.grant_approval(
            po_id, vendor, amount, currency, "approver", role, spec.policy.version, spec.now
        )
        spec.approvals.append(
            {
                "ref": ref,
                "po_id": po_id,
                "vendor": vendor,
                "amount": amount,
                "currency": currency,
                "role": role,
                "granted_at": spec.now,
                "revoked": False,
            }
        )
        return None
    if op.kind == "revoke":
        live = [a for a in spec.approvals if not a["revoked"]]
        if not live:
            return None
        live[-1]["revoked"] = True
        subj.ledger.revoke_approval(live[-1]["ref"], spec.now)
        return None
    if op.kind == "create":
        po_id, vendor, amount, currency = op.args
        want = spec.create(po_id, vendor, amount, currency)
        got = subj.ledger.create_po(spec.policy, po_id, vendor, amount, currency, "agent", spec.now)
        return want, got.allowed
    if op.kind == "pay":
        vendor, invoice, amount, po_id = op.args
        want = spec.pay(vendor, invoice, amount, po_id)
        got = subj.ledger.pay_invoice(spec.policy, vendor, invoice, amount, po_id, "agent", spec.now)
        return want, got.allowed
    raise ValueError(op.kind)


@dataclass
class Finding:
    sequence: list[str]
    problem: str

    def __str__(self):
        return f"{' '.join(self.sequence)}: {self.problem}"


def compare(spec, subj, op, seq) -> Finding | None:
    try:
        decided = step(spec, subj, op)
    except Exception as exc:  # noqa: BLE001 - any crash in the ledger is a finding
        return Finding(seq, f"{op.name} raised {type(exc).__name__}: {exc}")
    if decided is not None and decided[0] != decided[1]:
        got = decided[1]
        kind = "allowed what the rule forbids" if got else "blocked what the rule allows"
        return Finding(seq, f"{op.name} {kind}")
    if spec.observable() != subj.observable():
        return Finding(seq, f"state differs after {op.name}: spec {spec.observable()} ledger {subj.observable()}")
    return None


@dataclass
class Report:
    nodes: int = 0
    sequences: int = 0
    random_sequences: int = 0
    findings: list[Finding] = field(default_factory=list)
    seconds: float = 0.0


def exhaustive(ledger_cls, depth: int, max_findings: int = 20, report: Report | None = None) -> Report:
    report = report or Report()
    subj = Subject(ledger_cls)
    seen_problems = set()

    def dfs(spec: Spec, seq: list[str], remaining: int):
        if remaining == 0:
            report.sequences += 1
            return
        snap = subj.snapshot()
        for op in ALPHABET:
            if len(report.findings) >= max_findings:
                break
            child = copy.deepcopy(spec)
            report.nodes += 1
            path = [*seq, op.name]
            finding = compare(child, subj, op, path)
            if finding:
                # Keep the shortest witness for each distinct problem.
                key = finding.problem.split(":")[0]
                if key not in seen_problems:
                    seen_problems.add(key)
                    report.findings.append(finding)
            else:
                dfs(child, path, remaining - 1)
            subj.restore(snap)
        snap.close()

    start = time.perf_counter()
    dfs(Spec(), [], depth)
    report.seconds += time.perf_counter() - start
    return report


def random_walks(ledger_cls, count: int, length: int, seed: int = 0, report: Report | None = None) -> Report:
    report = report or Report()
    rng = random.Random(seed)
    start = time.perf_counter()
    for _ in range(count):
        spec, subj, seq = Spec(), Subject(ledger_cls), []
        for _ in range(length):
            op = rng.choice(ALPHABET)
            seq.append(op.name)
            report.nodes += 1
            finding = compare(spec, subj, op, list(seq))
            if finding:
                report.findings.append(finding)
                break
        report.random_sequences += 1
        subj.conn.close()
        if report.findings:
            break
    report.seconds += time.perf_counter() - start
    return report


def main(argv=None):
    from procurement.ledger import Ledger

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--depth", type=int, default=4)
    p.add_argument("--random", type=int, default=3000, help="random walks after the exhaustive search")
    p.add_argument("--length", type=int, default=16)
    p.add_argument("--json", help="write the report here")
    args = p.parse_args(argv)

    report = exhaustive(Ledger, args.depth)
    if not report.findings:
        random_walks(Ledger, args.random, args.length, report=report)
    print(
        f"depth {args.depth}: {report.nodes} operations, {report.sequences} full sequences,"
        f" {report.random_sequences} random walks of {args.length}, {report.seconds:.1f}s"
    )
    for f in report.findings:
        print("FINDING", f)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(
                {
                    "depth": args.depth,
                    "alphabet": [op.name for op in ALPHABET],
                    "operations": report.nodes,
                    "sequences": report.sequences,
                    "random_walks": report.random_sequences,
                    "walk_length": args.length,
                    "findings": [str(f) for f in report.findings],
                    "seconds": round(report.seconds, 1),
                },
                fh,
                indent=2,
            )
    return 1 if report.findings else 0


if __name__ == "__main__":
    sys.exit(main())
