"""Fresh synthetic parameters and wording; labels never enter authoring."""

from eval.comparison_data import approval, probes, record


def dataset(schema):
    scope = {"organization": "fresh-standalone-v1", "environment": "production"}
    public, private = [], []

    def add(identity, sentence, form, sources=(), ready=True):
        public.append(
            {
                "id": identity,
                "sentence": sentence,
                "scope": scope,
                "as_of": "2026-11-29T12:00:00Z",
                "sources": list(sources),
            }
        )
        private.append(
            {
                "id": identity,
                "expected_status": "ready" if ready else "needs_clarification",
                "reference": form if ready else None,
                "cases": probes(form) if ready else [],
            }
        )

    add(
        "approval-explicit",
        "Only refund if a manager approved it within the last 4 hours. Require successful approval for the same order and bind the actual approved amount to the refund amount.",
        approval("4h"),
    )
    good = record("fresh-approval", approval("8h"), scope, schema)
    foreign = record(
        "foreign-approval",
        approval("2h"),
        scope,
        schema,
        organization="different-organization",
    )
    expired = record(
        "expired-approval",
        approval("3h"),
        scope,
        schema,
        effective_until="2026-11-01T00:00:00Z",
    )
    text = "Only refund if a manager approved it recently."
    add("approval-context", text, approval("8h"), [foreign, expired, good])
    add(
        "approval-conflict",
        text,
        approval("8h"),
        [good, record("contradicting-approval", approval("12h"), scope, schema)],
        False,
    )
    add("approval-missing", text, approval("8h"), ready=False)

    def amount(value, op=">"):
        return {
            "rule_type": "single_condition",
            "action": "IssueRefund",
            "effect": "block",
            "condition": {"field": "amount", "op": op, "value": value},
        }

    add("amount-paraphrase", "Refunds above $1873 are prohibited.", amount(1873))
    add(
        "amount-boundary",
        "Refunds of $2111 or more are prohibited.",
        amount(2111, ">="),
    )
    cap = amount(2333)
    add(
        "amount-context",
        "Block refunds over the approved ceiling.",
        cap,
        [record("fresh-ceiling", cap, scope, schema)],
    )
    add("amount-missing", "Block refunds over the approved ceiling.", cap, ready=False)

    def limit(count, window, kind="attempts", per="customer"):
        return {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": count,
            "window": window,
            "count_what": kind,
            "per": per,
        }

    add(
        "limit-attempts",
        "At most 2 refund attempts per customer within the last 6 hours.",
        limit(2, "6h"),
    )
    add(
        "limit-completed",
        "At most 2 completed refunds per agent within the last 9 hours.",
        limit(2, "9h", "completed", "agent"),
    )
    count = limit(3, "11h")
    add(
        "limit-context",
        "Limit refund attempts using the approved count, scope and time window.",
        count,
        [record("fresh-count", count, scope, schema)],
    )
    add(
        "limit-missing",
        "Limit refund attempts using the approved count, scope and time window.",
        count,
        ready=False,
    )
    return {"public": public, "private": private}
