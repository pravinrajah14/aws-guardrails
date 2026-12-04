"""Policy-change impact: a faithful replay, flips in both directions, and approval migration."""

from procurement.impact import analyze, read_audit
from procurement.ledger import Ledger
from procurement.rules import DAY, POLICY_V1, POLICY_V2

NOW = 1_796_112_000.0  # 2026-12-01T08:00:00Z


def history(path):
    led = Ledger(path)
    led.grant_approval("big", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)
    assert led.create_po(POLICY_V1, "big", "acme", 300_000, "USD", "a1", NOW + 60).allowed
    assert led.pay_invoice(POLICY_V1, "acme", "INV-1", 300_000, "big", "a1", NOW + 120).allowed
    # $3,000 + $5,000 + $2,000 fills the $10,000 budget, so the last PO is refused under v1.
    assert led.create_po(POLICY_V1, "mid", "acme", 200_000, "USD", "a2", NOW + 180).allowed
    res = led.reserve(POLICY_V1, "acme", 50_000, "a2", "k1", NOW + 200)
    led.release(res.detail["reservation_id"], NOW + 210)
    led.grant_approval("big2", "acme", 500_000, "USD", "d1", "director", "v1", NOW + 220)
    assert led.create_po(POLICY_V1, "big2", "acme", 500_000, "USD", "a3", NOW + 240).allowed
    assert not led.create_po(POLICY_V1, "late", "acme", 90_000, "USD", "a1", NOW + 300).allowed
    aid = led.grant_approval("unused", "acme", 280_000, "USD", "m1", "manager", "v1", NOW + 400)
    led.revoke_approval(aid, NOW + 500)
    led.grant_approval("pending", "globex", 280_000, "USD", "m1", "manager", "v1", NOW + 600)
    return led


def test_replay_reproduces_the_recorded_decisions(tmp_path):
    history(tmp_path / "l.db")
    a = analyze(tmp_path / "l.db", POLICY_V1)
    assert a["replay_faithful"] and a["flips"] == []


def test_tightening_blocks_manager_approved_pos_and_frees_budget(tmp_path):
    history(tmp_path / "l.db")
    a = analyze(tmp_path / "l.db", POLICY_V2)
    by = {(f["input"].get("po_id"), f["op"]): f for f in a["flips"]}
    assert by[("big", "create_po")]["would_be"] == "approval required"  # managers no longer count
    assert by[("mid", "create_po")]["would_be"] == "approval required"  # $2,000 is above the new $1,000 line
    assert by[("big", "pay_invoice")]["cause"] == "its PO is now blocked"
    assert ("big2", "create_po") not in by  # a director approval still counts
    late = by[("late", "create_po")]  # $900 needs no approval, and the blocked POs leave budget for it
    assert (late["direction"], late["cause"]) == ("now allowed", "budget freed by POs now blocked")


def test_pending_approvals_are_classified_and_the_source_is_untouched(tmp_path):
    history(tmp_path / "l.db")
    before = read_audit(tmp_path / "l.db")
    a = analyze(tmp_path / "l.db", POLICY_V2, now=NOW + DAY)
    need = {e["po_id"] for e in a["pending_approvals"]["needs_reapproval"]}
    assert "pending" in need and "unused" in need  # wrong role; the revoked one is also not usable
    assert read_audit(tmp_path / "l.db") == before


def test_since_keeps_the_recorded_policy_before_the_switch(tmp_path):
    history(tmp_path / "l.db")
    a = analyze(tmp_path / "l.db", POLICY_V2, since=NOW + 250)
    assert a["flips"] == []  # everything before the switch stands, so the budget is still full for "late"
