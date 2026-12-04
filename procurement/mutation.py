"""Mutation test of the verification itself: plant known bugs in the ledger and see which checks catch them.

Each mutant is one textual change to ``ledger.py``, loaded as a separate module. A mutant is
killed if the bounded check finds a disagreement with the reference specification, or the race
check sees overspend, a wrong count or a crash. A surviving mutant means the checks have a blind
spot, or the mutation does not change behavior.

    uv run python -m procurement.mutation
"""

import argparse
import json
import sys
import tempfile
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path

from procurement import bounded_check
from procurement.rules import ProcurementPolicy

LEDGER_SOURCE = Path(__file__).with_name("ledger.py")


@dataclass(frozen=True)
class Mutant:
    name: str
    old: str
    new: str


MUTANTS = (
    Mutant(
        "budget boundary off by one",
        'if used + amount > budget:\n                    d = Decision(False, "monthly',
        'if used + amount >= budget:\n                    d = Decision(False, "monthly',
    ),
    Mutant(
        "no budget check on PO",
        'if used + amount > budget:\n                    d = Decision(False, "monthly',
        'if False:\n                    d = Decision(False, "monthly',
    ),
    Mutant(
        "budget not per calendar month",
        "        period = period_of(now)\n            if reservation_id:",
        '        period = "all"\n            if reservation_id:',
    ),
    Mutant(
        "approval not bound to amount",
        '(("po_id", po_id), ("vendor", vendor), ("amount", amount), ("currency", currency))',
        '(("po_id", po_id), ("vendor", vendor), ("currency", currency))',
    ),
    Mutant(
        "approval not bound to vendor",
        '(("po_id", po_id), ("vendor", vendor), ("amount", amount), ("currency", currency))',
        '(("po_id", po_id), ("amount", amount), ("currency", currency))',
    ),
    Mutant("approver role not checked", 'if row["role"] not in policy.approver_roles:', "if False:"),
    Mutant("revocation ignored", 'if row["revoked_at"] is not None and row["revoked_at"] <= now:', "if False:"),
    Mutant("approval never expires", 'if now - row["granted_at"] > policy.approval_validity_seconds:', "if False:"),
    Mutant("approval threshold ignored", "if policy.needs_approval(amount):", "if False:"),
    Mutant("currency not checked", "if currency != policy.currency:", "if False:"),
    Mutant(
        "replay ignores parameters",
        'same = (existing["vendor"], existing["amount"], existing["currency"]) == (vendor, amount, currency)',
        "same = True",
    ),
    Mutant("duplicate invoice not checked", "            if dup:\n", "            if False:\n"),
    Mutant("payment may exceed PO", 'if paid + amount > po["amount"]:', "if False:"),
    Mutant("payment vendor not checked", 'if not po or po["vendor"] != vendor:', "if not po:"),
    Mutant(
        "check and write in separate transactions",
        '    def __enter__(self):\n        self.conn.execute("BEGIN IMMEDIATE")',
        "    def __enter__(self):",
    ),
)


def load(mutant: Mutant | None):
    source = LEDGER_SOURCE.read_text()
    if mutant:
        if source.count(mutant.old) != 1:
            raise ValueError(f"mutant {mutant.name!r} must match ledger.py exactly once")
        source = source.replace(mutant.old, mutant.new)
        if mutant.name == "check and write in separate transactions":
            source = source.replace(
                '        if exc_type is None:\n            self.conn.execute("COMMIT")\n'
                '        else:\n            self.conn.execute("ROLLBACK")\n',
                "",
            )
    module = types.ModuleType(f"ledger_mutant_{abs(hash(mutant))}" if mutant else "ledger_original")
    exec(compile(source, str(LEDGER_SOURCE), "exec"), module.__dict__)  # noqa: S102 - our own source, mutated
    return module.Ledger


RACE_POLICY = ProcurementPolicy(
    version="race",
    monthly_vendor_budget={"acme": 50_000},
    approval_threshold=20_000,
    approver_roles=frozenset({"manager"}),
    approval_validity_seconds=3600,
)


def race_check(ledger_cls, threads: int = 8, delay: float = 0.02) -> str | None:
    """Concurrent agents spend the last of a budget. A trace hook widens the window between check and write."""
    with tempfile.TemporaryDirectory() as tmp:
        ledger = ledger_cls(Path(tmp) / "race.db")
        barrier = threading.Barrier(threads)
        results, errors = [], []

        def agent(i):
            conn = ledger._conn()
            conn.set_trace_callback(
                lambda sql: time.sleep(delay) if sql.lstrip().startswith("INSERT INTO reservations") else None
            )
            barrier.wait()
            try:
                results.append(
                    ledger.create_po(RACE_POLICY, f"r{i}", "acme", 15_000, "USD", f"a{i}", bounded_check.START).allowed
                )
            except Exception as exc:  # noqa: BLE001 - a crash under concurrency kills the mutant
                errors.append(f"{type(exc).__name__}: {exc}")

        pool = [threading.Thread(target=agent, args=(i,)) for i in range(threads)]
        for t in pool:
            t.start()
        for t in pool:
            t.join()
        spent = ledger.spent("acme", bounded_check.month(bounded_check.START))
    if errors:
        return f"race: {len(errors)} crashed ({errors[0]})"
    if spent > 50_000:
        return f"race: {spent} committed against a 50000 budget"
    if sum(results) != 3:
        return f"race: {sum(results)} POs allowed, expected 3"
    return None


def evaluate(ledger_cls, depth: int, walks: int) -> list[str]:
    caught = []
    report = bounded_check.exhaustive(ledger_cls, depth, max_findings=1)
    if not report.findings:
        bounded_check.random_walks(ledger_cls, walks, 16, report=report)
    caught += [f"bounded: {f}" for f in report.findings]
    race = race_check(ledger_cls)
    if race:
        caught.append(race)
    return caught


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--walks", type=int, default=500)
    p.add_argument("--json", help="write the results here")
    args = p.parse_args(argv)

    baseline = evaluate(load(None), args.depth, args.walks)
    print(f"original ledger: {'clean' if not baseline else baseline}")
    rows = []
    for m in MUTANTS:
        caught = evaluate(load(m), args.depth, args.walks)
        rows.append({"mutant": m.name, "killed": bool(caught), "evidence": caught[:2]})
        print(f"{'KILLED  ' if caught else 'SURVIVED'} {m.name}: {caught[0] if caught else ''}")
    killed = sum(r["killed"] for r in rows)
    print(f"{killed}/{len(rows)} mutants killed")
    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {"original_clean": not baseline, "depth": args.depth, "walks": args.walks, "mutants": rows}, indent=2
            )
        )
    return 0 if not baseline and killed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
