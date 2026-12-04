"""The shared ledger on DynamoDB, for a deployment behind an AgentCore Gateway interceptor.

Same decisions as ``ledger.Ledger`` for POs, approvals and payments. Every limit is enforced by a
condition evaluated atomically with the write inside one ``TransactWriteItems`` call, the
protocol ``z3_budget_protocol`` shows is the only one of the three that cannot overspend:

- budget: ``ADD used :amount`` on the vendor-month item, conditional on ``used <= budget - amount``;
- one PO per id: ``attribute_not_exists`` on the PO item;
- approval still unrevoked: a ``ConditionCheck`` on the approval item in the same transaction;
- one payment per invoice: ``attribute_not_exists`` on the invoice item;
- payments within the PO: ``ADD paid :amount`` on the PO item, conditional on vendor and
  ``paid <= po_amount - amount``.

Reads before the transaction only pick the reason to report; they never decide alone.
Not ported yet: reservations (``reserve``/``release``) and ``classify_pending_approvals``.

Single table, string keys ``PK`` and ``SK``:

    BUDGET#<vendor>#<YYYY-MM>   BUDGET              used
    PO#<po_id>                  PO                  vendor, amount, currency, period, agent, created_at, paid
    PO#<po_id>                  APPROVAL#<id>       vendor, amount, currency, role, approver_id, granted_at, ...
    INVOICE#<vendor>#<number>   PAYMENT             amount, po_id, paid_at
    AUDIT#<YYYY-MM-DD>          <ts>#<uuid>         op, allowed, reason, policy_version, payload, detail
"""

import datetime as dt
import json
import uuid
from decimal import Decimal

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from procurement.ledger import Decision, Ledger
from procurement.rules import ProcurementPolicy, period_of

_ser, _de = TypeSerializer(), TypeDeserializer()


def _item(d: dict) -> dict:
    return {k: _ser.serialize(v) for k, v in d.items() if v is not None}


def _plain(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def _row(item: dict) -> dict:
    return {k: _plain(_de.deserialize(v)) for k, v in item.items()}


def _num(x) -> Decimal:
    return Decimal(str(x))


def create_table(client, name: str) -> None:
    client.create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    client.get_waiter("table_exists").wait(TableName=name)


class DynamoLedger:
    def __init__(self, table: str, client=None):
        if client is None:
            import boto3

            client = boto3.client("dynamodb")
        self.table, self.db = table, client

    # -- plumbing --------------------------------------------------------------------------

    def _get(self, pk: str, sk: str) -> dict | None:
        r = self.db.get_item(TableName=self.table, Key=_item({"PK": pk, "SK": sk}), ConsistentRead=True)
        return _row(r["Item"]) if "Item" in r else None

    def _audit_item(self, now, op, d: Decision, policy, payload) -> dict:
        day = dt.datetime.fromtimestamp(now, tz=dt.UTC).strftime("%Y-%m-%d")
        return _item(
            {
                "PK": f"AUDIT#{day}",
                "SK": f"{now:017.3f}#{uuid.uuid4()}",
                "op": op,
                "allowed": d.allowed,
                "reason": d.reason,
                "policy_version": policy.version if policy else None,
                "payload": json.dumps(payload, sort_keys=True),
                "detail": json.dumps(d.detail, sort_keys=True, default=str),
                "ts": _num(now),
            }
        )

    def _deny(self, now, op, d: Decision, policy, payload) -> Decision:
        self.db.put_item(TableName=self.table, Item=self._audit_item(now, op, d, policy, payload))
        return d

    def _transact(self, items: list[dict]) -> list[str] | None:
        """Run the transaction. Returns None on success, or each item's cancellation code."""
        try:
            self.db.transact_write_items(TransactItems=items)
            return None
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = e.response.get("CancellationReasons") or []
            return [r.get("Code", "None") for r in reasons] or ["Unknown"]

    # -- approvals -------------------------------------------------------------------------

    def grant_approval(self, po_id, vendor, amount, currency, approver_id, role, policy_version, now) -> str:
        aid = f"{po_id}|{uuid.uuid4()}"
        payload = {
            "approval_id": aid,
            "po_id": po_id,
            "vendor": vendor,
            "amount": amount,
            "currency": currency,
            "approver_id": approver_id,
            "role": role,
            "policy_version": policy_version,
        }
        approval = {
            "PK": f"PO#{po_id}",
            "SK": f"APPROVAL#{aid}",
            "id": aid,
            "po_id": po_id,
            "vendor": vendor,
            "amount": amount,
            "currency": currency,
            "approver_id": approver_id,
            "role": role,
            "granted_at": _num(now),
            "policy_version": policy_version,
        }
        self.db.transact_write_items(
            TransactItems=[
                {"Put": {"TableName": self.table, "Item": _item(approval)}},
                {
                    "Put": {
                        "TableName": self.table,
                        "Item": self._audit_item(now, "grant_approval", Decision(True, "granted"), None, payload),
                    }
                },
            ]
        )
        return aid

    def revoke_approval(self, approval_id: str, now: float) -> bool:
        po_id = approval_id.split("|", 1)[0]
        d = Decision(True, "revoked")
        try:
            self.db.update_item(
                TableName=self.table,
                Key=_item({"PK": f"PO#{po_id}", "SK": f"APPROVAL#{approval_id}"}),
                UpdateExpression="SET revoked_at = :now",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(revoked_at)",
                ExpressionAttributeValues=_item({":now": _num(now)}),
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            d = Decision(False, "not an active approval")
        self._deny(now, "revoke_approval", d, None, {"approval_id": approval_id})  # audit either way
        return d.allowed

    def _approvals(self, po_id: str) -> list[dict]:
        r = self.db.query(
            TableName=self.table,
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues=_item({":pk": f"PO#{po_id}", ":sk": "APPROVAL#"}),
            ConsistentRead=True,
        )
        rows = [_row(i) for i in r["Items"]]
        for row in rows:
            row.setdefault("revoked_at", None)
        return sorted(rows, key=lambda a: a["granted_at"], reverse=True)

    # -- purchase orders and payments ------------------------------------------------------

    def create_po(self, policy: ProcurementPolicy, po_id, vendor, amount, currency, agent, now, attempts=3):
        payload = {
            "po_id": po_id,
            "vendor": vendor,
            "amount": amount,
            "currency": currency,
            "agent": agent,
            "reservation_id": None,
        }
        for _ in range(attempts):
            existing = self._get(f"PO#{po_id}", "PO")
            if existing:
                same = (existing["vendor"], existing["amount"], existing["currency"]) == (vendor, amount, currency)
                d = Decision(
                    same,
                    "idempotent replay" if same else "PO id reused with different parameters",
                    detail={"replay": True},
                )
                return self._deny(now, "create_po", d, policy, payload)
            if amount <= 0:
                return self._deny(now, "create_po", Decision(False, "amount must be positive"), policy, payload)
            if currency != policy.currency:
                return self._deny(
                    now, "create_po", Decision(False, f"currency must be {policy.currency}"), policy, payload
                )
            approval = None
            if policy.needs_approval(amount):
                rejected = []
                for row in self._approvals(po_id):
                    problems = Ledger.approval_problems(row, policy, po_id, vendor, amount, currency, now)
                    if not problems:
                        approval = row
                        break
                    rejected.append({"approval_id": row["id"], "problems": problems})
                if approval is None:
                    d = Decision(
                        False,
                        "approval required",
                        detail={"rejected_approvals": rejected, "threshold": policy.approval_threshold},
                    )
                    return self._deny(now, "create_po", d, policy, payload)
            period, budget = period_of(now), policy.budget_for(vendor)
            if amount > budget:
                d = Decision(False, "monthly vendor budget exceeded", detail={"budget": budget})
                return self._deny(now, "create_po", d, policy, payload)
            ok = Decision(
                True, "created", detail={"approval_id": approval["id"] if approval else None, "budget": budget}
            )
            items = [
                {
                    "Put": {
                        "TableName": self.table,
                        "Item": _item(
                            {
                                "PK": f"PO#{po_id}",
                                "SK": "PO",
                                "po_id": po_id,
                                "vendor": vendor,
                                "amount": amount,
                                "currency": currency,
                                "period": period,
                                "agent": agent,
                                "created_at": _num(now),
                                "paid": 0,
                            }
                        ),
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
                {
                    "Update": {
                        "TableName": self.table,
                        "Key": _item({"PK": f"BUDGET#{vendor}#{period}", "SK": "BUDGET"}),
                        "UpdateExpression": "ADD used :amount",
                        "ConditionExpression": "attribute_not_exists(used) OR used <= :limit",
                        "ExpressionAttributeValues": _item({":amount": amount, ":limit": budget - amount}),
                    }
                },
                {"Put": {"TableName": self.table, "Item": self._audit_item(now, "create_po", ok, policy, payload)}},
            ]
            if approval:
                items.append(
                    {
                        "ConditionCheck": {
                            "TableName": self.table,
                            "Key": _item({"PK": f"PO#{po_id}", "SK": f"APPROVAL#{approval['id']}"}),
                            "ConditionExpression": "attribute_not_exists(revoked_at)",
                        }
                    }
                )
            codes = self._transact(items)
            if codes is None:
                return ok
            if codes[0] == "ConditionalCheckFailed":
                continue  # created concurrently: loop to report it as a replay or a conflict
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                used = (self._get(f"BUDGET#{vendor}#{period}", "BUDGET") or {}).get("used", 0)
                d = Decision(False, "monthly vendor budget exceeded", detail={"used": used, "budget": budget})
                return self._deny(now, "create_po", d, policy, payload)
            if len(codes) > 3 and codes[3] == "ConditionalCheckFailed":
                continue  # the approval was revoked meanwhile: decide again
            if "TransactionConflict" in codes:
                continue
            raise RuntimeError(f"create_po transaction cancelled: {codes}")
        return self._deny(now, "create_po", Decision(False, "contention; retry"), policy, payload)

    def pay_invoice(self, policy, vendor, invoice_number, amount, po_id, agent, now, attempts=3) -> Decision:
        payload = {"vendor": vendor, "invoice_number": invoice_number, "amount": amount, "po_id": po_id, "agent": agent}
        for _ in range(attempts):
            dup = self._get(f"INVOICE#{vendor}#{invoice_number}", "PAYMENT")
            if dup:
                d = Decision(False, "invoice already paid", detail={"payment_id": dup["payment_id"]})
                return self._deny(now, "pay_invoice", d, policy, payload)
            po = self._get(f"PO#{po_id}", "PO")
            if not po or po["vendor"] != vendor:
                return self._deny(
                    now, "pay_invoice", Decision(False, "no committed PO for this vendor"), policy, payload
                )
            if po["paid"] + amount > po["amount"]:
                d = Decision(False, "payment exceeds PO amount", detail={"paid": po["paid"], "po_amount": po["amount"]})
                return self._deny(now, "pay_invoice", d, policy, payload)
            pid = str(uuid.uuid4())
            ok = Decision(True, "paid", detail={"payment_id": pid})
            codes = self._transact(
                [
                    {
                        "Put": {
                            "TableName": self.table,
                            "Item": _item(
                                {
                                    "PK": f"INVOICE#{vendor}#{invoice_number}",
                                    "SK": "PAYMENT",
                                    "payment_id": pid,
                                    "vendor": vendor,
                                    "invoice_number": invoice_number,
                                    "amount": amount,
                                    "po_id": po_id,
                                    "paid_at": _num(now),
                                }
                            ),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.table,
                            "Key": _item({"PK": f"PO#{po_id}", "SK": "PO"}),
                            "UpdateExpression": "ADD paid :amount",
                            "ConditionExpression": "vendor = :vendor AND paid <= :limit",
                            "ExpressionAttributeValues": _item(
                                {":amount": amount, ":vendor": vendor, ":limit": po["amount"] - amount}
                            ),
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.table,
                            "Item": self._audit_item(now, "pay_invoice", ok, policy, payload),
                        }
                    },
                ]
            )
            if codes is None:
                return ok
            continue  # a concurrent payment changed something: the next pass reports why
        return self._deny(now, "pay_invoice", Decision(False, "contention; retry"), policy, payload)

    # -- reading ---------------------------------------------------------------------------

    def spent(self, vendor: str, period: str) -> int:
        return (self._get(f"BUDGET#{vendor}#{period}", "BUDGET") or {}).get("used", 0)

    def _scan(self, sk: str) -> list[dict]:
        items, kwargs = [], {}
        while True:
            r = self.db.scan(
                TableName=self.table,
                FilterExpression="SK = :sk",
                ExpressionAttributeValues=_item({":sk": sk}),
                ConsistentRead=True,
                **kwargs,
            )
            items += [_row(i) for i in r["Items"]]
            if "LastEvaluatedKey" not in r:
                return items
            kwargs = {"ExclusiveStartKey": r["LastEvaluatedKey"]}

    def committed_pos(self) -> list[tuple]:
        return sorted((p["po_id"], p["vendor"], p["amount"], p["period"]) for p in self._scan("PO"))

    def payment_rows(self) -> list[tuple]:
        return sorted((p["vendor"], p["invoice_number"], p["amount"], p["po_id"]) for p in self._scan("PAYMENT"))
