"""Ledger behavior, including real thread concurrency against one SQLite file."""

import threading

import pytest

from procurement.ledger import Ledger
from procurement.rules import DAY, POLICY_V1, POLICY_V2

NOW = 1_796_000_000.0  # 2026-11-30T22:13:20Z; budgets are per calendar month


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.db")


def test_po_under_threshold_needs_no_approval(ledger):
    d = ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW)
    assert d.allowed and d.reason == "created"


def test_budget_is_shared_across_agents(ledger):
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 240_000, "USD", "a1", NOW).allowed
    for i in range(2, 5):
        assert ledger.create_po(POLICY_V1, f"po-{i}", "acme", 240_000, "USD", f"a{i}", NOW).allowed
    d = ledger.create_po(POLICY_V1, "po-5", "acme", 240_000, "USD", "a5", NOW)
    assert not d.allowed and d.reason == "monthly vendor budget exceeded"
    assert ledger.spent("acme", "2026-11") == 960_000


def test_approval_binds_exact_amount(ledger):
    # The live AWS run allowed a refund of 642 after approval for 641. Here that is refused.
    ledger.grant_approval("po-9", "acme", 264_100, "USD", "m1", "manager", "v1", NOW)
    d = ledger.create_po(POLICY_V1, "po-9", "acme", 264_200, "USD", "a1", NOW + 60)
    assert not d.allowed and d.reason == "approval required"
    assert "amount 264100 != 264200" in d.detail["rejected_approvals"][0]["problems"]
    assert ledger.create_po(POLICY_V1, "po-9", "acme", 264_100, "USD", "a1", NOW + 60).allowed


def test_approval_binds_po_vendor_and_currency(ledger):
    ledger.grant_approval("po-1", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    assert not ledger.create_po(POLICY_V1, "po-2", "acme", 300_000, "USD", "a1", NOW).allowed
    assert not ledger.create_po(POLICY_V1, "po-1", "globex", 300_000, "USD", "a1", NOW).allowed
    assert not ledger.create_po(POLICY_V1, "po-1", "acme", 300_000, "EUR", "a1", NOW).allowed
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 300_000, "USD", "a1", NOW).allowed


def test_approval_survives_reopening_the_store(tmp_path):
    path = tmp_path / "ledger.db"
    Ledger(path).grant_approval("po-1", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    # A new process, a new agent session: the approval is still there.
    assert Ledger(path).create_po(POLICY_V1, "po-1", "acme", 300_000, "USD", "a2", NOW + DAY).allowed


def test_approval_expires_and_can_be_revoked(ledger):
    ledger.grant_approval("po-1", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    d = ledger.create_po(POLICY_V1, "po-1", "acme", 300_000, "USD", "a1", NOW + 3 * DAY + 1)
    assert not d.allowed and "expired" in d.detail["rejected_approvals"][0]["problems"]
    aid = ledger.grant_approval("po-2", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    assert ledger.revoke_approval(aid, NOW + 1)
    assert not ledger.create_po(POLICY_V1, "po-2", "acme", 300_000, "USD", "a1", NOW + 2).allowed


def test_tightened_policy_does_not_inherit_old_approvals(ledger):
    ledger.grant_approval("po-1", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    ledger.grant_approval("po-2", "acme", 300_000, "USD", "d1", "director", "v1", NOW)
    split = ledger.classify_pending_approvals(POLICY_V2, NOW + 60)
    assert [a["po_id"] for a in split["needs_reapproval"]] == ["po-1"]
    assert [a["po_id"] for a in split["still_valid"]] == ["po-2"]
    assert not ledger.create_po(POLICY_V2, "po-1", "acme", 300_000, "USD", "a1", NOW + 60).allowed
    assert ledger.create_po(POLICY_V2, "po-2", "acme", 300_000, "USD", "a1", NOW + 60).allowed


def test_po_replay_is_idempotent(ledger):
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW).allowed
    d = ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW + 1)
    assert d.allowed and d.detail["replay"]
    assert ledger.spent("acme", "2026-11") == 200_000
    assert not ledger.create_po(POLICY_V1, "po-1", "acme", 100_000, "USD", "a1", NOW + 2).allowed


def test_reservation_expires_and_frees_budget(ledger):
    r = ledger.reserve(POLICY_V1, "acme", 900_000, "a1", "k1", NOW, ttl_seconds=600)
    assert r.allowed
    assert not ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a2", NOW + 1).allowed
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a2", NOW + 601).allowed


def test_reservation_commits_to_po(ledger):
    r = ledger.reserve(POLICY_V1, "acme", 200_000, "a1", "k1", NOW)
    rid = r.detail["reservation_id"]
    assert ledger.reserve(POLICY_V1, "acme", 200_000, "a1", "k1", NOW).detail["reservation_id"] == rid
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW + 5, reservation_id=rid).allowed
    assert ledger.spent("acme", "2026-11") == 200_000


def test_invoice_is_paid_once(ledger):
    ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW)
    assert ledger.pay_invoice(POLICY_V1, "acme", "INV-1", 200_000, "po-1", "a1", NOW + 1).allowed
    d = ledger.pay_invoice(POLICY_V1, "acme", "INV-1", 200_000, "po-1", "a2", NOW + 2)
    assert not d.allowed and d.reason == "invoice already paid"
    assert not ledger.pay_invoice(POLICY_V1, "acme", "INV-2", 1, "po-1", "a1", NOW + 3).allowed


def test_concurrent_agents_cannot_overspend(ledger):
    results, barrier = [], threading.Barrier(40)

    def attempt(i):
        barrier.wait()
        results.append(ledger.create_po(POLICY_V1, f"po-{i}", "acme", 60_000, "USD", f"a{i % 3}", NOW))

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(d.allowed for d in results) == 16  # 16 * $600 = $9,600; a 17th would exceed $10,000
    assert ledger.spent("acme", "2026-11") == 960_000


def test_concurrent_duplicate_payments_pay_once(ledger):
    ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW)
    results, barrier = [], threading.Barrier(12)

    def attempt(i):
        barrier.wait()
        results.append(ledger.pay_invoice(POLICY_V1, "acme", "INV-7", 200_000, "po-1", f"a{i}", NOW + 1))

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(d.allowed for d in results) == 1
    assert len(ledger.rows("payments")) == 1


def test_every_decision_is_audited_in_order(ledger):
    ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW)
    ledger.create_po(POLICY_V1, "po-2", "acme", 900_000, "USD", "a1", NOW)
    audit = ledger.rows("audit")
    assert [(a["op"], a["allowed"]) for a in audit] == [("create_po", 1), ("create_po", 0)]
    assert audit[0]["seq"] < audit[1]["seq"]


def test_replay_must_repeat_every_parameter(ledger):
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW).allowed
    assert ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "USD", "a1", NOW + 1).detail == {"replay": True}
    d = ledger.create_po(POLICY_V1, "po-1", "acme", 200_000, "EUR", "a1", NOW + 2)
    assert not d.allowed and d.reason == "PO id reused with different parameters"
