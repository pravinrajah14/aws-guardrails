"""Which budget-enforcement protocols can overspend, over every interleaving of n concurrent agents.

Each agent wants to commit ``a_i > 0`` against a shared budget ``B``. z3 chooses the amounts, the
starting balance and the order of every agent's read and write, and looks for a final balance
above the budget. Three protocols:

- ``session_view``: each agent checks only what its own session has seen (AgentCore's temporal
  history is per session). The check passes on the agent's own spend alone.
- ``check_then_write``: read the shared balance, decide, then add in a separate step (two
  transactions, or a DynamoDB GetItem followed by an unconditional UpdateItem ADD).
- ``conditional_write``: the check is part of the write and evaluated atomically against the
  current balance (one SQLite ``BEGIN IMMEDIATE`` transaction, or an UpdateItem ADD with a
  ConditionExpression on the balance).

``unsat`` for an n means no interleaving of n agents overspends under that protocol. This proves
the protocol, not the code: the ledger code is covered by ``bounded_check`` and ``mutation``.

    uv run python -m procurement.z3_budget_protocol --agents 6
"""

import argparse
import json
import sys

import z3

PROTOCOLS = ("session_view", "check_then_write", "conditional_write")


def model(protocol: str, n: int):
    s = z3.Solver()
    budget, start = z3.Int("budget"), z3.Int("start")
    amount = [z3.Int(f"a{i}") for i in range(n)]
    read_at = [z3.Int(f"read{i}") for i in range(n)]
    write_at = [z3.Int(f"write{i}") for i in range(n)]
    ok = [z3.Bool(f"ok{i}") for i in range(n)]

    s.add(budget > 0, start >= 0, start <= budget)
    for i in range(n):
        s.add(amount[i] > 0, read_at[i] < write_at[i])
    s.add(z3.Distinct(*read_at, *write_at))

    def balance_before(t):
        return start + z3.Sum([z3.If(z3.And(write_at[j] < t, ok[j]), amount[j], 0) for j in range(n)])

    for i in range(n):
        if protocol == "session_view":
            # A fresh session sees none of the shared history; it checks its own request alone.
            s.add(ok[i] == (amount[i] <= budget))
        elif protocol == "check_then_write":
            s.add(ok[i] == (balance_before(read_at[i]) + amount[i] <= budget))
        elif protocol == "conditional_write":
            s.add(ok[i] == (balance_before(write_at[i]) + amount[i] <= budget))
        else:
            raise ValueError(protocol)

    final = start + z3.Sum([z3.If(ok[i], amount[i], 0) for i in range(n)])
    s.add(final > budget)
    return s, {
        "budget": budget,
        "start": start,
        "amount": amount,
        "read_at": read_at,
        "write_at": write_at,
        "ok": ok,
        "final": final,
    }


def check(protocol: str, n: int) -> dict:
    s, v = model(protocol, n)
    result = s.check()
    out = {"protocol": protocol, "agents": n, "overspend_possible": result == z3.sat, "z3": str(result)}
    if result == z3.sat:
        m = s.model()
        val = lambda e: m.eval(e, model_completion=True).as_long()
        events = sorted(
            [(val(v["read_at"][i]), f"agent {i} reads") for i in range(n)]
            + [
                (
                    val(v["write_at"][i]),
                    (
                        f"agent {i} {'commits' if z3.is_true(m.eval(v['ok'][i], model_completion=True)) else 'is refused'}"
                        f" {val(v['amount'][i])}"
                    ),
                )
                for i in range(n)
            ]
        )
        out["counterexample"] = {
            "budget": val(v["budget"]),
            "starting_balance": val(v["start"]),
            "final_balance": val(v["final"]),
            "schedule": [e for _, e in events],
        }
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--agents", type=int, default=6, help="check every n from 2 up to this")
    p.add_argument("--json")
    args = p.parse_args(argv)
    results = []
    for protocol in PROTOCOLS:
        for n in range(2, args.agents + 1):
            r = check(protocol, n)
            results.append(r)
            line = f"{protocol:18} n={n}: {'OVERSPEND POSSIBLE' if r['overspend_possible'] else 'no overspend (unsat)'}"
            if n == 2 and r["overspend_possible"]:
                c = r["counterexample"]
                line += f"  e.g. budget {c['budget']}, start {c['starting_balance']}: {'; '.join(c['schedule'])}"
                line += f" -> {c['final_balance']}"
            print(line)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(results, fh, indent=2)
    safe = all(not r["overspend_possible"] for r in results if r["protocol"] == "conditional_write")
    return 0 if safe else 1


if __name__ == "__main__":
    sys.exit(main())
