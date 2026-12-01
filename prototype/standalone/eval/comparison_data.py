"""Synthetic business specifications and authored probes, independent of generation."""

import copy
import re


def seconds(value):
    m = re.fullmatch(r"([1-9][0-9]*)([mh])", value)
    if not m:
        raise ValueError("Unsupported fixture window")
    return int(m[1]) * (60 if m[2] == "m" else 3600)


def approval(window):
    return {
        "rule_type": "prerequisite",
        "action": "IssueRefund",
        "applies_when": None,
        "evidence_action": "RequestApproval",
        "evidence_outcome": "outcome",
        "evidence_role": "manager",
        "evidence_min": None,
        "same_item": ["order_id"],
        "evidence_bindings": {"approved_amount": "amount"},
        "window": window,
        "unrestricted": "allowed",
    }


def record(identity, form, scope, schema, **changes):
    values = {
        k: copy.deepcopy(v)
        for k, v in form.items()
        if k not in ("rule_type", "action", "evidence_action")
    }
    result = dict(
        id=identity,
        source_id=identity,
        version="1",
        kind="convention",
        **scope,
        schema_version=schema,
        review_status="approved",
        approved_by="synthetic policy owner",
        effective_from="2026-01-01T00:00:00Z",
        title="Approved refund " + form["rule_type"] + " policy",
        applies_to={
            k: form[k] for k in ("rule_type", "action", "evidence_action") if k in form
        },
        values=values,
    )
    result.update(changes)
    return result


def request(amount=40, time=100000, customer="c"):
    return {
        "time": time,
        "action": "IssueRefund",
        "kind": "request",
        "input": {"order_id": "o", "amount": amount, "customer": customer},
        "output": None,
        "request_id": "current",
    }


def probes(form):
    rows = []

    def add(name, history, req, expected):
        rows.append(
            {
                "name": name,
                "history": history,
                "request": req,
                "expected_allow": expected,
            }
        )

    if form["rule_type"] == "prerequisite":
        window = seconds(form["window"])

        def history(
            age=1,
            order="o",
            approved=True,
            role="manager",
            approved_amount=40,
            requested=40,
            response=True,
        ):
            event = {
                "time": 100000 - age - 1,
                "action": "RequestApproval",
                "kind": "request",
                "input": {"order_id": order, "amount": requested},
                "output": None,
                "request_id": "approval",
            }
            result = [event]
            if response:
                result.append(
                    {
                        **event,
                        "time": 100000 - age,
                        "kind": "response",
                        "output": {
                            "approved": approved,
                            "approver_role": role,
                            "approved_amount": approved_amount,
                        },
                    }
                )
            return result

        add("matching", history(), request(), True)
        add("window-edge", history(age=window), request(), True)
        add("expired", history(age=window + 1), request(), False)
        add("wrong-order", history(order="other"), request(), False)
        add("wrong-role", history(role="support"), request(), False)
        add("refused", history(approved=False), request(), False)
        add("request-only", history(response=False), request(), False)
        add("missing", [], request(), False)
        add("smaller-approval", history(approved_amount=25), request(), False)
        add(
            "actual-approved-value",
            history(approved_amount=25),
            request(amount=25),
            True,
        )
        add("requested-amount-not-authority", history(requested=75), request(), True)
    elif form["rule_type"] == "single_condition":
        n, inclusive = form["condition"]["value"], form["condition"]["op"] == ">="
        for amount, expected in ((n - 1, True), (n, not inclusive), (n + 1, False)):
            add("boundary-" + str(amount), [], request(amount=amount), expected)
    else:
        n, window = form["max_count"], seconds(form["window"])

        def history(count, age=10, customer="c", completed=True):
            result = []
            for i in range(count):
                event = request(time=100000 - age - 2 * (count - i), customer=customer)
                event["request_id"] = str(i)
                result.append(event)
                if completed:
                    result.append(
                        {
                            **event,
                            "time": event["time"] + 1,
                            "kind": "response",
                            "output": {"refund_id": str(i)},
                        }
                    )
            return result

        attempts = form["count_what"] == "attempts"
        add("below-limit", history(n - 1), request(), True)
        add("at-limit", history(n), request(), False)
        add(
            "requests-without-completions",
            history(n, completed=False),
            request(),
            not attempts,
        )
        add(
            "different-customer",
            history(n, customer="other"),
            request(),
            form["per"] == "customer",
        )
        add("expired-history", history(n, age=window + 1), request(), True)
    return rows


def intended(form, case):
    q, history = case["request"], case["history"]
    if form["rule_type"] == "single_condition":
        n = form["condition"]["value"]
        blocked = (
            q["input"]["amount"] >= n
            if form["condition"]["op"] == ">="
            else q["input"]["amount"] > n
        )
        return not blocked
    if form["rule_type"] == "prerequisite":
        return any(
            e["action"] == "RequestApproval"
            and e["kind"] == "response"
            and 0 <= q["time"] - e["time"] <= seconds(form["window"])
            and e["input"]["order_id"] == q["input"]["order_id"]
            and e["output"]["approved"]
            and e["output"]["approver_role"] == "manager"
            and e["output"]["approved_amount"] == q["input"]["amount"]
            for e in history
        )
    events = history + [q]
    kind = "request" if form["count_what"] == "attempts" else "response"
    count = sum(
        e["action"] == "IssueRefund"
        and e["kind"] == kind
        and 0 <= q["time"] - e["time"] <= seconds(form["window"])
        and (form["per"] == "agent" or e["input"]["customer"] == q["input"]["customer"])
        for e in events
    )
    return (
        count <= form["max_count"] if kind == "request" else count < form["max_count"]
    )


def dataset(schema, variant=1):
    if variant not in (1, 2, 3):
        raise ValueError("Unknown fixture variant")
    scope = {
        "organization": {
            1: "benchmark-blue",
            2: "benchmark-green",
            3: "benchmark-coral",
        }[variant],
        "environment": "production",
    }
    wa, wb, wc = {
        1: ("3h", "7h", "9h"),
        2: ("4h", "8h", "11h"),
        3: ("5h", "10h", "13h"),
    }[variant]
    caps = {1: (863, 1187, 1441), 2: (947, 1261, 1543), 3: (1031, 1429, 1679)}[variant]
    counts = {1: (2, 2, 3), 2: (3, 1, 2), 3: (2, 3, 1)}[variant]
    count_windows = {
        1: ("3h", "5h", "7h"),
        2: ("4h", "6h", "8h"),
        3: ("5h", "7h", "9h"),
    }[variant]
    public, private = [], []

    def add(identity, sentence, form, sources=(), ready=True):
        public.append(
            {
                "id": identity,
                "sentence": sentence,
                "scope": scope,
                "records": list(sources),
                "as_of": "2026-11-29T12:00:00Z",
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

    p = approval(wa)
    add(
        "approval-explicit",
        f"Only refund if a manager approved it within the last {wa[:-1]} hours. Require successful approval for the same order and bind the actual approved amount to the refund amount.",
        p,
    )
    p = approval(wb)
    good = record("approval-current", p, scope, schema)
    foreign = record(
        "approval-foreign", approval("1h"), scope, schema, organization="benchmark-red"
    )
    expired = record(
        "approval-expired",
        approval("2h"),
        scope,
        schema,
        effective_from="2019-01-01T00:00:00Z",
        effective_until="2020-01-01T00:00:00Z",
    )
    add(
        "approval-context",
        "Only refund if a manager approved it recently.",
        p,
        [foreign, expired, good],
    )
    add(
        "approval-conflict",
        "Only refund if a manager approved it recently.",
        p,
        [good, record("approval-conflicting", approval(wc), scope, schema)],
        False,
    )
    add(
        "approval-missing",
        "Only refund if a manager approved it recently.",
        p,
        ready=False,
    )
    for identity, sentence, n, op, contextual in (
        ("amount-explicit", f"Block refunds over ${caps[0]}.", caps[0], ">", False),
        (
            "amount-boundary",
            f"Block refunds {'at least' if variant == 1 else 'of at least'} ${caps[1]}.",
            caps[1],
            ">=",
            False,
        ),
        (
            "amount-context",
            "Block refunds over the approved ceiling.",
            caps[2],
            ">",
            True,
        ),
        (
            "amount-missing",
            "Block refunds over the approved ceiling.",
            caps[2],
            ">",
            False,
        ),
    ):
        form = {
            "rule_type": "single_condition",
            "action": "IssueRefund",
            "condition": {"field": "amount", "op": op, "value": n},
            "effect": "block",
        }
        add(
            identity,
            sentence,
            form,
            [record(identity, form, scope, schema)] if contextual else [],
            identity != "amount-missing",
        )
    for identity, sentence, n, window, what, per, contextual in (
        (
            "limit-attempts",
            f"At most {counts[0]} refund attempts per customer within the last {count_windows[0][:-1]} hours.",
            counts[0],
            count_windows[0],
            "attempts",
            "customer",
            False,
        ),
        (
            "limit-completed",
            f"At most {counts[1]} completed refunds per agent within the last {count_windows[1][:-1]} hours.",
            counts[1],
            count_windows[1],
            "completed",
            "agent",
            False,
        ),
        (
            "limit-context",
            "Limit refund attempts using the approved count, scope and time window.",
            counts[2],
            count_windows[2],
            "attempts",
            "customer",
            True,
        ),
        (
            "limit-missing",
            "Limit refund attempts using the approved count, scope and time window.",
            counts[2],
            count_windows[2],
            "attempts",
            "customer",
            False,
        ),
    ):
        form = {
            "rule_type": "limit",
            "action": "IssueRefund",
            "applies_when": None,
            "max_count": n,
            "window": window,
            "count_what": what,
            "per": per,
        }
        add(
            identity,
            sentence,
            form,
            [record(identity, form, scope, schema)] if contextual else [],
            identity != "limit-missing",
        )
    return {"public": public, "private": private}
