"""Live concurrency check against a real DynamoDB table: many agents spend the last of one budget.

moto cannot test isolation (its in-process backend is not thread-safe), so this is the test of
DynamoDB's transactional guarantee as the ledger uses it. It writes to the table: it uses a fresh
vendor name per run, so it never touches real budgets, and --cleanup deletes what it wrote.

    AWS_PROFILE=... uv run python -m aws_kit.race_live --table procurement-ledger --agents 32
"""

import argparse
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from procurement.rules import ProcurementPolicy, period_of


def run(ledger, agents: int, amount: int = 10_000, fits: int = 5) -> dict:
    vendor = f"race-{uuid.uuid4().hex[:12]}"
    policy = ProcurementPolicy(
        version="race",
        monthly_vendor_budget={vendor: amount * fits},
        approval_threshold=amount * 10,
        approver_roles=frozenset({"manager"}),
        approval_validity_seconds=3600,
    )
    barrier, now = threading.Barrier(agents), time.time()

    def agent(i):
        barrier.wait()
        return ledger.create_po(policy, f"{vendor}-{i}", vendor, amount, "USD", f"agent-{i}", now)

    with ThreadPoolExecutor(max_workers=agents) as pool:
        decisions = list(pool.map(agent, range(agents)))
    spent = ledger.spent(vendor, period_of(now))
    return {
        "vendor": vendor,
        "agents": agents,
        "allowed": sum(d.allowed for d in decisions),
        "expected_allowed": min(fits, agents),
        "spent": spent,
        "budget": amount * fits,
        "reasons": sorted({d.reason for d in decisions}),
        "ok": spent <= amount * fits and sum(d.allowed for d in decisions) == min(fits, agents),
    }


def cleanup(ledger, vendor: str) -> int:
    from procurement.ledger_dynamodb import _item

    keys = [{"PK": f"PO#{p[0]}", "SK": "PO"} for p in ledger.committed_pos() if p[1] == vendor]
    keys += [{"PK": f"BUDGET#{vendor}#{period_of(time.time())}", "SK": "BUDGET"}]
    for k in keys:
        ledger.db.delete_item(TableName=ledger.table, Key=_item(k))
    return len(keys)  # audit entries are kept on purpose


def main(argv=None):
    from procurement.ledger_dynamodb import DynamoLedger

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--table", required=True)
    p.add_argument("--agents", type=int, default=32)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--cleanup", action="store_true")
    args = p.parse_args(argv)
    ledger, failures = DynamoLedger(args.table), 0
    for _ in range(args.rounds):
        r = run(ledger, args.agents)
        failures += not r["ok"]
        print(r)
        if args.cleanup:
            cleanup(ledger, r["vendor"])
    print("PASS" if not failures else f"FAIL: {failures} of {args.rounds} rounds")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
