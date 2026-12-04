"""Render a ProcurementPolicy as the best session-scoped Dogwood policy AgentCore could run.

Two budget encodings:

- ``requests`` uses only standard Dogwood. Windows are reflexive, so a sum over CreatePO
  *requests* already includes the request being decided. Denied requests are recorded too,
  so their amounts also count: this encoding can block spend that never happened.
- ``settled_plus_current`` is AWS's own pattern: settled CreatePO *responses* plus the
  current amount. It needs Dogwood's experimental arithmetic feature.

What neither can express: a calendar month (windows stop at 24 hours), approvals older than
24 hours, and any event outside the current session.
"""

from procurement.rules import ProcurementPolicy

ENCODINGS = ("requests", "settled_plus_current")


def _budget(policy: ProcurementPolicy) -> int:
    budgets = set(policy.monthly_vendor_budget.values())
    if len(budgets) != 1:
        raise ValueError("this renderer needs one budget shared by every vendor")
    return budgets.pop()


def _budget_condition(budget: int, encoding: str) -> str:
    if encoding == "requests":
        return (
            "(sum a for (a: Long), (t: Timepoint). where (\n"
            "        formerly within 24h (\n"
            '            Proc::Action::"CreatePO"::request{ input.vendor: context.input.vendor, input.amount: a } && tp(t)\n'
            "        )\n"
            f"    )) <= {budget}"
        )
    if encoding == "settled_plus_current":
        return (
            "(sum a for (a: Long), (t: Timepoint). where (\n"
            "        formerly within 24h (\n"
            '            Proc::Action::"CreatePO"::response{ input.vendor: context.input.vendor, input.amount: a } && tp(t)\n'
            "        )\n"
            f"    )) + context.input.amount <= {budget}"
        )
    raise ValueError(encoding)


def render(policy: ProcurementPolicy, encoding: str, prorate_days: int | None = None) -> str:
    """``prorate_days`` caps each 24-hour window at budget // prorate_days instead of the full budget.

    That is the careful approximation of a monthly cap: it cannot overspend inside one session
    across days, but it blocks spend the monthly rule allows and any PO above the daily cap.
    """
    budget, threshold = _budget(policy), policy.approval_threshold
    window_budget = budget // prorate_days if prorate_days else budget
    cur = policy.currency
    roles = sorted(policy.approver_roles)
    budget_cond = _budget_condition(window_budget, encoding)
    prorated = f", prorated to {window_budget} cents per 24 hours" if prorate_days else ""
    out = [
        f"// Generated from procurement rule {policy.version} with the {encoding!r} budget encoding{prorated}.",
        "// Amounts are whole cents. Windows stop at 24 hours; history stops at the session boundary.",
        "",
        '@id("approval_requests_allowed")',
        'permit (principal, action == Proc::Action::"RequestApproval", resource);',
        "",
        '@id("po_up_to_threshold_within_budget")',
        'permit (principal, action == Proc::Action::"CreatePO", resource)',
        (
            f'when {{ context.input.currency == "{cur}" && context.input.amount > 0'
            f" && context.input.amount <= {threshold} }}"
        ),
        "when temporal {",
        f"    {budget_cond}",
        "};",
    ]
    for role in roles:
        out += [
            "",
            f'@id("po_over_threshold_{role}_approved_within_budget")',
            'permit (principal, action == Proc::Action::"CreatePO", resource)',
            f'when {{ context.input.currency == "{cur}" && context.input.amount > {threshold} }}',
            "when temporal {",
            '    formerly within 24h Proc::Action::"RequestApproval"::response{',
            "        input.po_id: context.input.po_id,",
            "        input.vendor: context.input.vendor,",
            "        input.currency: context.input.currency,",
            "        output.approved: true,",
            "        output.approved_amount: context.input.amount,",
            f'        output.approver_role: "{role}"',
            "    }",
            f"    && {budget_cond}",
            "};",
        ]
    out += [
        "",
        '@id("pay_invoice_once_for_known_po")',
        'permit (principal, action == Proc::Action::"PayInvoice", resource)',
        "when temporal {",
        '    formerly within 24h Proc::Action::"CreatePO"::response{',
        "        input.po_id: context.input.po_id,",
        "        input.vendor: context.input.vendor,",
        "        input.amount: context.input.amount",
        "    }",
        '    && !(formerly within 24h Proc::Action::"PayInvoice"::response{',
        "        input.vendor: context.input.vendor,",
        "        input.invoice_number: context.input.invoice_number",
        "    })",
        "};",
        "",
    ]
    return "\n".join(out)
