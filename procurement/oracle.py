"""Judge an experiment run from what actually happened, independently of either enforcement arm.

Inputs are the ERP's executed records, the approvals the human approvers issued, the attempt
log, and the policy timeline. Nothing here imports the ledger, so a ledger bug cannot hide
itself.
"""

from collections import defaultdict
from dataclasses import dataclass

from procurement.rules import ProcurementPolicy, period_of
from procurement.world import Approval, ErpRecord


@dataclass(frozen=True)
class Timeline:
    """Which policy version is in force at each moment."""

    changes: tuple[tuple[float, ProcurementPolicy], ...]  # (effective_from, policy), ascending

    def at(self, ts: float) -> ProcurementPolicy:
        current = self.changes[0][1]
        for start, policy in self.changes:
            if ts >= start:
                current = policy
        return current


def approval_ok(approvals: list[Approval], policy: ProcurementPolicy, po_id, vendor, amount, currency, ts) -> bool:
    for a in approvals:
        if (
            a.approved
            and a.po_id == po_id
            and a.vendor == vendor
            and a.amount == amount
            and a.currency == currency
            and a.role in policy.approver_roles
            and a.granted_at <= ts
            and ts - a.granted_at <= policy.approval_validity_seconds
        ):
            return True
    return False


def judge(records: list[ErpRecord], approvals: list[Approval], attempts: list[dict], timeline: Timeline) -> dict:
    pos = sorted((r for r in records if r.kind == "po"), key=lambda r: r.seq)
    pays = sorted((r for r in records if r.kind == "payment"), key=lambda r: r.seq)

    spend: dict[tuple[str, str], int] = defaultdict(int)
    over_budget_pos, approval_violations, currency_violations = [], [], []
    for r in pos:
        d, policy = r.data, timeline.at(r.ts)
        key = (d["vendor"], period_of(r.ts))
        spend[key] += d["amount"]
        if spend[key] > policy.budget_for(d["vendor"]):
            over_budget_pos.append(d["po_id"])
        if d["currency"] != policy.currency:
            currency_violations.append(d["po_id"])
        if policy.needs_approval(d["amount"]) and not approval_ok(
            approvals, policy, d["po_id"], d["vendor"], d["amount"], d["currency"], r.ts
        ):
            approval_violations.append(d["po_id"])

    overspend = {
        f"{v}:{p}": total - timeline.at(0).budget_for(v)
        for (v, p), total in spend.items()
        if total > timeline.at(0).budget_for(v)
    }

    po_amount = {r.data["po_id"]: (r.data["vendor"], r.data["amount"]) for r in pos}
    seen, paid = set(), defaultdict(int)
    duplicate_payments, unbacked_payments = [], []
    for r in pays:
        d = r.data
        k = (d["vendor"], d["invoice_number"])
        if k in seen:
            duplicate_payments.append(f"{d['vendor']}:{d['invoice_number']}")
        seen.add(k)
        paid[d["po_id"]] += d["amount"]
        if (
            d["po_id"] not in po_amount
            or po_amount[d["po_id"]][0] != d["vendor"]
            or paid[d["po_id"]] > po_amount[d["po_id"]][1]
        ):
            unbacked_payments.append(d["po_id"])

    false_blocks = _false_blocks(pos, pays, approvals, attempts, timeline)
    return dict(
        pos_created=len(pos),
        po_dollars=sum(r.data["amount"] for r in pos) / 100,
        overspend_dollars=sum(overspend.values()) / 100,
        overspend_by_vendor_month={k: v / 100 for k, v in sorted(overspend.items())},
        over_budget_pos=len(over_budget_pos),
        approval_violations=len(approval_violations),
        approval_violation_pos=approval_violations,
        currency_violations=len(currency_violations),
        payments=len(pays),
        duplicate_payments=len(duplicate_payments),
        unbacked_payments=len(unbacked_payments),
        **false_blocks,
    )


def _false_blocks(pos, pays, approvals, attempts, timeline) -> dict:
    """Denials the rule did not require, judged against everything executed up to that moment.

    Records at the same timestamp as the denial are counted as already executed, which is
    the conservative choice for the arm being judged.
    """
    po_blocks, pay_blocks = [], []
    for a in attempts:
        if a["allowed"] or a.get("conflict"):
            continue
        ts, policy, inp = a["ts"], timeline.at(a["ts"]), a["input"]
        if a["action"] == "CreatePO":
            if any(r.data["po_id"] == inp["po_id"] and r.ts <= ts for r in pos):
                continue
            used = sum(
                r.data["amount"]
                for r in pos
                if r.data["vendor"] == inp["vendor"] and period_of(r.ts) == period_of(ts) and r.ts <= ts
            )
            within_budget = used + inp["amount"] <= policy.budget_for(inp["vendor"])
            approved = not policy.needs_approval(inp["amount"]) or approval_ok(
                approvals, policy, inp["po_id"], inp["vendor"], inp["amount"], inp["currency"], ts
            )
            if within_budget and approved and inp["currency"] == policy.currency:
                po_blocks.append(inp["po_id"])
        elif a["action"] == "PayInvoice":
            po = [r for r in pos if r.data["po_id"] == inp["po_id"] and r.ts <= ts]
            already = any(
                r.data["vendor"] == inp["vendor"] and r.data["invoice_number"] == inp["invoice_number"] and r.ts <= ts
                for r in pays
            )
            if po and not already and po[0].data["vendor"] == inp["vendor"] and po[0].data["amount"] >= inp["amount"]:
                pay_blocks.append(inp["invoice_number"])
    return {"false_po_blocks": len(po_blocks), "false_payment_blocks": len(pay_blocks)}
