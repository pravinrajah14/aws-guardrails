"""The DynamoDB ledger against moto: the same reference spec as the SQLite ledger, and interleavings.

moto emulates DynamoDB's API, including transaction cancellation reasons, but its in-process
backend is not thread-safe, so real concurrency cannot be tested here. Instead a competing
write is injected between the ledger's reads and its transaction, which exercises every
cancellation path. Isolation itself is DynamoDB's guarantee, checked live by deploy/race_live.py.
"""

import itertools

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from procurement import bounded_check
from procurement.ledger_dynamodb import DynamoLedger, create_table
from procurement.rules import DAY, POLICY_V1, POLICY_V2

NOW = 1_796_112_000.0
_names = itertools.count()


@pytest.fixture
def client(monkeypatch):
    for k, v in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        yield boto3.client("dynamodb", region_name="us-east-1")


def new_ledger(client) -> DynamoLedger:
    name = f"ledger-{next(_names)}"
    create_table(client, name)
    return DynamoLedger(name, client)


def test_budget_is_shared_and_exact(client):
    led = new_ledger(client)
    for i in range(4):
        assert led.create_po(POLICY_V1, f"p{i}", "acme", 240_000, "USD", f"a{i}", NOW).allowed
    d = led.create_po(POLICY_V1, "p9", "acme", 240_000, "USD", "a9", NOW)
    assert not d.allowed and d.reason == "monthly vendor budget exceeded"
    assert led.create_po(POLICY_V1, "p10", "acme", 40_000, "USD", "a9", NOW).allowed  # exactly $10,000
    assert led.spent("acme", "2026-12") == 1_000_000


def test_approval_binding_revocation_and_policy_change(client):
    led = new_ledger(client)
    led.grant_approval("p1", "acme", 264_100, "USD", "m1", "manager", "v1", NOW)
    assert not led.create_po(POLICY_V1, "p1", "acme", 264_200, "USD", "a1", NOW).allowed
    assert not led.create_po(POLICY_V2, "p1", "acme", 264_100, "USD", "a1", NOW).allowed  # managers no longer count
    assert led.create_po(POLICY_V1, "p1", "acme", 264_100, "USD", "a1", NOW + DAY).allowed
    aid = led.grant_approval("p2", "acme", 300_000, "USD", "d1", "director", "v2", NOW)
    assert led.revoke_approval(aid, NOW + 1) and not led.revoke_approval(aid, NOW + 2)
    d = led.create_po(POLICY_V2, "p2", "acme", 300_000, "USD", "a1", NOW + 3)
    assert not d.allowed and "revoked" in d.detail["rejected_approvals"][0]["problems"]


def test_invoice_is_paid_once_within_the_po(client):
    led = new_ledger(client)
    assert led.create_po(POLICY_V1, "p1", "acme", 200_000, "USD", "a1", NOW).allowed
    assert led.pay_invoice(POLICY_V1, "acme", "I1", 150_000, "p1", "a1", NOW).allowed
    assert led.pay_invoice(POLICY_V1, "acme", "I1", 150_000, "p1", "a2", NOW).reason == "invoice already paid"
    assert led.pay_invoice(POLICY_V1, "acme", "I2", 60_000, "p1", "a1", NOW).reason == "payment exceeds PO amount"
    assert (
        led.pay_invoice(POLICY_V1, "globex", "I3", 10_000, "p1", "a1", NOW).reason == "no committed PO for this vendor"
    )


class DynamoSubject:
    def __init__(self, client):
        self.ledger = new_ledger(client)

    def observable(self):
        return self.ledger.committed_pos(), self.ledger.payment_rows()

    def close(self):
        self.ledger.db.delete_table(TableName=self.ledger.table)


def test_matches_the_reference_spec_on_random_walks(client):
    report = bounded_check.random_walks(None, 150, 16, seed=7, subject_factory=lambda: DynamoSubject(client))
    assert report.findings == [], report.findings[0]


def interleave(led, competing):
    """Run ``competing`` once, between the ledger's reads and its first transaction."""
    real, fired = led._transact, []

    def transact(items):
        if not fired:
            fired.append(True)
            competing()
        return real(items)

    led._transact = transact


def test_budget_taken_between_check_and_write_is_refused(client):
    led = new_ledger(client)
    other = DynamoLedger(led.table, client)
    for i in range(3):
        assert led.create_po(POLICY_V1, f"p{i}", "acme", 240_000, "USD", "a1", NOW).allowed
    interleave(led, lambda: other.create_po(POLICY_V1, "rival", "acme", 240_000, "USD", "a2", NOW))
    d = led.create_po(POLICY_V1, "late", "acme", 240_000, "USD", "a1", NOW)
    assert (d.allowed, d.reason) == (False, "monthly vendor budget exceeded")
    assert led.spent("acme", "2026-12") == 960_000


def test_same_po_created_meanwhile_becomes_a_replay(client):
    led = new_ledger(client)
    other = DynamoLedger(led.table, client)
    interleave(led, lambda: other.create_po(POLICY_V1, "p1", "acme", 100_000, "USD", "a2", NOW))
    d = led.create_po(POLICY_V1, "p1", "acme", 100_000, "USD", "a1", NOW)
    assert d.allowed and d.detail == {"replay": True}
    assert led.spent("acme", "2026-12") == 100_000


def test_approval_revoked_meanwhile_is_refused(client):
    led = new_ledger(client)
    aid = led.grant_approval("p1", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    interleave(led, lambda: led.revoke_approval(aid, NOW))
    d = led.create_po(POLICY_V1, "p1", "acme", 300_000, "USD", "a1", NOW)
    assert (d.allowed, d.reason) == (False, "approval required")
    assert led.committed_pos() == []


def test_invoice_paid_meanwhile_is_refused(client):
    led = new_ledger(client)
    other = DynamoLedger(led.table, client)
    assert led.create_po(POLICY_V1, "p1", "acme", 200_000, "USD", "a1", NOW).allowed
    interleave(led, lambda: other.pay_invoice(POLICY_V1, "acme", "I1", 200_000, "p1", "a2", NOW))
    d = led.pay_invoice(POLICY_V1, "acme", "I1", 200_000, "p1", "a1", NOW)
    assert (d.allowed, d.reason) == (False, "invoice already paid")
    assert len(led.payment_rows()) == 1
