# Procurement pilot: shared business state vs session-scoped policy

This tests one claim. A purchasing rule needs to know what has happened across every agent,
session and policy version. AgentCore Policy's temporal history covers only one session and
24 hours, so it cannot hold that state. A shared ledger checked inside the gateway can.

The rule: each vendor gets at most $100,000 of purchase orders per calendar month across all
agents. A PO above $2,500 needs a manager or director approval for that PO, vendor, amount and
currency. An approval is usable for 3 days. Each invoice is paid once. Partway through, the rule
tightens: the approval threshold drops to $1,000 and only directors can approve.

## Results (5 seeds, 3 agents, 201 requisitions each run)

From `results/2026-12-04-shared-budget/REPORT.md` (clean tree, commit `af98d2e`):

| Arm | Overspend | Wrongful PO denials | Redundant approval requests |
|---|---|---|---|
| Temporal policy, one session per agent | $209,464 | 6.4 | 24.4 |
| Temporal policy, one shared session (most favorable) | $201,412 | 0.6 | 4.8 |
| Temporal policy, budget prorated to 1/31 per day | $0 | 194 | 79.6 |
| Same, one shared session | $0 (5.4 POs created in total) | 275.6 | 96 |
| Temporal policy, AWS's settled-plus-current encoding | $209,464 | 6.4 | 24.4 |
| Shared ledger | $0 ($199,737 of $200,000 used) | 0 | 0 |

No arm let through a PO without a valid approval, a wrong-currency PO or a duplicate payment.
The temporal designs either overspend by about the whole budget again, or block most legitimate
spend. In this scenario none of them holds the monthly cap while letting legitimate spend through.

Limits: this emulates AgentCore's documented session behavior around the real `dogwood` CLI. It
is not the live service. Agents are scripted, not language models. Latencies are not comparable
to a deployment.

## Verification (`results/2026-12-04-verification/`)

- `bounded_check.py` runs every sequence of operations up to depth 4 (160,000 sequences), plus
  3,000 random walks of 16 steps, against both the real ledger and an independent reference
  specification. The alphabet is chosen to hit budget boundaries, approval binding, revocation,
  expiry, month rollover, the policy tightening, invoice reuse and PO replays. After every step
  the two must agree on the decision and on the resulting POs and payments. They do, and also
  to depth 5 (3.2 million sequences, run before the audit log gained revocation entries, a
  change that touches no decision).
  Its first run found a real bug, now fixed: replaying a PO id with a different currency was
  accepted as an idempotent replay.
- `mutation.py` plants 15 known bugs in the ledger, for example a missing role check, an
  approval not bound to its amount, or the budget check and the write split across two
  transactions. All 15 are caught. The one survivor of the first run exposed a gap in the
  check's own alphabet (no fresh non-USD PO below the threshold), which is now covered.
- `z3_budget_protocol.py` checks every interleaving of 2–6 concurrent agents. Overspend is
  possible when each agent sees only its session, or when the check and the write are separate
  steps. It is impossible when the check is evaluated atomically with the write. A DynamoDB
  backend therefore needs a conditional write or a transaction, not a read followed by an update.

## Before a rule change: impact (`results/2026-12-04-impact/`)

`impact.py` replays a ledger's audit log twice: under the policies recorded with each decision,
which must reproduce every decision or the report says not to trust it, and under the proposed
policy. On a seed-1 history recorded under v1, pushing v2 at 2026-12-02T12:00Z would have
blocked 14 POs for lacking a director approval. Their 14 payments would not have happened, and
10 POs refused for budget would have gone through on the freed budget. 17 approvals not yet
used by a PO would need re-approval, all because managers no longer count. AgentCore's answer
to the same change is a 409 for every live session and an empty history. This report is what
an operator would want to see before making that change.

## Run it

    uv run pytest -q procurement            # 59 tests; dogwood tests skip without DOGWOOD
    uv run python -m procurement.bounded_check --depth 4 --random 3000
    uv run python -m procurement.mutation
    uv run python -m procurement.z3_budget_protocol --agents 6
    uv run python -m procurement.impact --ledger path/to/ledger.db --new exp-v2   # or --demo-seed 1
    DOGWOOD=/path/to/dogwood DOGWOOD_ARITH=/path/to/dogwood-with-experimental-arithmetic \
        uv run python -m procurement.experiment --out procurement/results/NEW --seeds 1 2 3 4 5

The experiment needs `dogwood` 1.2.x. The settled-plus-current arm also needs a build with
the `experimental-arithmetic` feature, and is skipped without one.

## Files

- `rules.py`: the rule as data, two versions.
- `ledger.py`: the shared ledger (SQLite, serializable transactions, audit log).
- `ledger_dynamodb.py`: the same ledger on DynamoDB, for deployment (see `aws_kit/`).
- `temporal_policy.py`, `dogwood/`: the best session-scoped Dogwood policies for the same rule.
- `agentcore_sim.py`: AgentCore session behavior (409 on policy change, 24-hour window) around `dogwood replay`.
- `world.py`, `scenario.py`, `arms.py`, `oracle.py`, `experiment.py`: the fake ERP and approvers, the scripted agents, the two enforcement arms, the independent judge, and the runner.
- `bounded_check.py`, `mutation.py`, `z3_budget_protocol.py`: verification.
- `impact.py`: what a proposed rule would have changed over recorded history.
