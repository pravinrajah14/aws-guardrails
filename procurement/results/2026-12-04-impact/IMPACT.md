# Impact of policy exp-v2

Replayed 307 recorded decisions (360 audited operations) from `procurement/results/2026-12-04-impact/ledger-seed-1.db`, applying exp-v2 from 2026-12-02T12:00Z.

The replay under the recorded policies reproduced every recorded decision.

## Decisions that change

14 decisions change because of the new rule itself; 24 follow from those.

| Change | Count |
|---|---|
| create_po now blocked: approval required | 14 |
| pay_invoice now blocked: no committed PO for this vendor (its PO is now blocked) | 14 |
| create_po now allowed: created (budget freed by POs now blocked) | 10 |

First ten:

| When | Operation | Input | Was | Would be |
|---|---|---|---|---|
| 2026-12-02T12:00Z | create_po | po_id=a3-po027, vendor=globex, amount=170800, currency=USD | created | approval required |
| 2026-12-02T12:19Z | create_po | po_id=a2-po021, vendor=acme, amount=109800, currency=USD | created | approval required |
| 2026-12-02T12:27Z | create_po | po_id=a1-po022, vendor=acme, amount=179900, currency=USD | created | approval required |
| 2026-12-02T12:38Z | pay_invoice | po_id=a1-po022, vendor=acme, amount=179900, invoice_number=INV-a1-po022 | paid | no committed PO for this vendor |
| 2026-12-02T12:41Z | pay_invoice | po_id=a2-po021, vendor=acme, amount=109800, invoice_number=INV-a2-po021 | paid | no committed PO for this vendor |
| 2026-12-02T13:00Z | pay_invoice | po_id=a3-po027, vendor=globex, amount=170800, invoice_number=INV-a3-po027 | paid | no committed PO for this vendor |
| 2026-12-02T13:04Z | create_po | po_id=a3-po028, vendor=acme, amount=370300, currency=USD | created | approval required |
| 2026-12-02T13:38Z | create_po | po_id=a1-po023, vendor=globex, amount=276600, currency=USD | created | approval required |
| 2026-12-02T13:39Z | pay_invoice | po_id=a3-po028, vendor=acme, amount=370300, invoice_number=INV-a3-po028 | paid | no committed PO for this vendor |
| 2026-12-02T13:43Z | pay_invoice | po_id=a1-po023, vendor=globex, amount=276600, invoice_number=INV-a1-po023 | paid | no committed PO for this vendor |

## Spend per vendor and month ($)

| Vendor, month | Recorded | Under the new policy |
|---|---|---|
| acme 2026-12 | 99,831.00 | 99,748.00 |
| globex 2026-12 | 99,829.00 | 99,950.00 |

## Approvals not yet used by a PO, judged at 2026-12-04T05:20Z

12 still count under exp-v2; 17 would need a new approval.

| Why | Approvals |
|---|---|
| role 'manager' not accepted by policy exp-v2 | 17 |

## Limits

- Decision-level replay: the same requests in the same order. Agents that would have reacted to the new rule, for example by asking a director, are not modeled.
- POs already created stay valid; a policy change is not applied retroactively by the ledger.
